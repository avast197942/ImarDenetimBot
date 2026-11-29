"""K01–K16 değerlendirme motoru.

İlkeler:
- Sınır değerleri yalnızca aktif kural dosyasından (kurallar.json / taslak) okunur; uydurma yoktur.
- Geometrik kurallar yalnızca kullanıcı katman eşlemesi ve birim teyidi ile çalışır; eksikse MANUEL KONTROL.
- Sonuç sınıfları yalnızca UYGUN / HATA / MANUEL KONTROL. Tolerans bandı içindeyse MANUEL KONTROL.
- Belirsiz geometri veya yorum gerektiren durumda sessizce UYGUN denmez; MANUEL KONTROL + not.
"""
from __future__ import annotations

import math
import re
from datetime import date
from typing import Any, Callable

from shapely.geometry import LineString, MultiPolygon, Point, Polygon
from shapely.ops import polygonize, unary_union

from . import config, rules_store

UYGUN, HATA, MANUEL = config.SONUC_UYGUN, config.SONUC_HATA, config.SONUC_MANUEL
_SAYI = re.compile(r"[-+]?\d+(?:[.,]\d+)?")


class KuralTanimEksik(Exception):
    pass


class Eksik(Exception):
    """Değerlendirme için gerekli veri yok -> MANUEL KONTROL."""

    def __init__(self, neden: str, olculen: str = "-", sinir: str = "-", katman: str = "-", handle: str = "-"):
        super().__init__(neden)
        self.neden, self.olculen, self.sinir, self.katman, self.handle = neden, olculen, sinir, katman, handle


# ----------------------------------------------------------------- yardımcılar
def sayi(deger: Any) -> float:
    if isinstance(deger, (int, float)):
        return float(deger)
    bul = _SAYI.findall(str(deger))
    if not bul:
        raise KuralTanimEksik(f"Sayısal değer okunamadı: {deger}")
    return float(bul[-1].replace(",", "."))


def sinir_al(kural: dict[str, Any], *yol: str) -> Any:
    d: Any = kural.get("sinir", {})
    for anahtar in yol:
        if not isinstance(d, dict) or anahtar not in d:
            raise KuralTanimEksik(f"Kural tanımında sınır bulunamadı: {'/'.join(yol)}")
        d = d[anahtar]
    return d


def tol(limit: float, metre: bool = True) -> float:
    return max(abs(limit) * config.TOL_ORAN, config.TOL_METRE if metre else 0.0)


def karsilastir(deger: float, limit: float, op: str, metre: bool = True, tam_sayi: bool = False) -> str:
    """op '>=' veya '<='. Tolerans bandı içi MANUEL KONTROL."""
    t = 0.0 if tam_sayi else tol(limit, metre)
    if op == ">=":
        if deger >= limit + t:
            return UYGUN
        if deger < limit - t:
            return HATA
        return MANUEL if t > 0 else UYGUN
    if op == "<=":
        if deger <= limit - t:
            return UYGUN
        if deger > limit + t:
            return HATA
        return MANUEL if t > 0 else UYGUN
    raise ValueError(op)


def en_kotu(sonuclar: list[str]) -> str:
    if HATA in sonuclar:
        return HATA
    if MANUEL in sonuclar or not sonuclar:
        return MANUEL
    return UYGUN


def f2(x: float) -> str:
    return f"{x:.2f}"


def _float(form: dict[str, Any], alan: str) -> float | None:
    v = form.get(alan)
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _nokta_dogru_mesafe(p: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    (x, y), (x1, y1), (x2, y2) = p, a, b
    L = math.hypot(x2 - x1, y2 - y1)
    if L == 0:
        return math.hypot(x - x1, y - y1)
    return abs((x2 - x1) * (y1 - y) - (x1 - x) * (y2 - y1)) / L


# ----------------------------------------------------------------- bağlam
class Baglam:
    def __init__(self, oturum: dict[str, Any]):
        self.form: dict[str, Any] = oturum.get("form") or {}
        self.dxf: dict[str, Any] = oturum.get("dxf") or {}
        self.esleme: dict[str, list[str]] = oturum.get("katman_esleme") or {}
        birim = oturum.get("birim")
        self.carpan: float | None = config.BIRIMLER.get(birim) if (oturum.get("birim_teyit") and birim) else None
        self.belirsiz: list[str] = []
        self._cache: dict[str, Any] = {}

    # --- ham öğeler
    def katmanlar(self, rol: str) -> list[str]:
        return [k for k in self.esleme.get(rol, []) if k]

    def eslendi_mi(self, rol: str) -> bool:
        return bool(self.katmanlar(rol))

    def ogeler(self, rol: str) -> list[dict[str, Any]]:
        out = []
        kat = self.dxf.get("katmanlar", {})
        for ad in self.katmanlar(rol):
            for o in kat.get(ad, {}).get("ogeler", []):
                out.append({**o, "katman": ad})
        return out

    def _olcekle(self, coords: list[list[float]]) -> list[tuple[float, float]]:
        c = self.carpan
        return [(x * c, y * c) for x, y in coords]

    def poligonlar(self, rol: str) -> list[tuple[Polygon, str, str]]:
        anahtar = f"poly:{rol}"
        if anahtar in self._cache:
            return self._cache[anahtar]
        if self.carpan is None:
            raise Eksik("Birim teyidi yapılmadığı için ölçüm yapılmadı.")
        out: list[tuple[Polygon, str, str]] = []
        cizgiler: list[tuple[LineString, str, str]] = []
        for o in self.ogeler(rol):
            if o["kind"] == "polygon":
                pts = self._olcekle(o["coords"])
                if len(pts) < 3:
                    continue
                pg = Polygon(pts)
                if not pg.is_valid:
                    duz = pg.buffer(0)
                    self.belirsiz.append(f"{rol}: handle {o['handle']} ({o['katman']}) geçersiz poligon; buffer(0) ile onarıldı.")
                    if isinstance(duz, MultiPolygon):
                        duz = max(duz.geoms, key=lambda g: g.area)
                    pg = duz
                if pg.is_empty or pg.area <= 0:
                    continue
                out.append((pg, o["handle"], o["katman"]))
            elif o["kind"] == "line":
                pts = self._olcekle(o["coords"])
                if len(pts) >= 2:
                    cizgiler.append((LineString(pts), o["handle"], o["katman"]))
        if not out and cizgiler:
            # Kapalı poligon yoksa çizgilerden poligon oluşturmayı dene
            uret = list(polygonize([c[0] for c in cizgiler]))
            if uret:
                h = ",".join(sorted({c[1] for c in cizgiler}))[:80]
                k = ",".join(sorted({c[2] for c in cizgiler}))
                self.belirsiz.append(f"{rol}: kapalı poligon yok; {len(cizgiler)} çizgiden {len(uret)} poligon türetildi (doğrulanmalı).")
                out = [(pg, f"türetilmiş:{h}", k) for pg in uret]
        self._cache[anahtar] = out
        return out

    def cizgi_geometri(self, rol: str):
        if self.carpan is None:
            raise Eksik("Birim teyidi yapılmadığı için ölçüm yapılmadı.")
        geos = []
        for o in self.ogeler(rol):
            if o["kind"] in ("polygon", "line"):
                pts = self._olcekle(o["coords"])
                if len(pts) >= 2:
                    geos.append(Polygon(pts).exterior if (o["kind"] == "polygon" and len(pts) >= 3) else LineString(pts))
        return unary_union(geos) if geos else None

    def ekleme_sayisi(self, rol: str) -> int:
        return sum(1 for o in self.ogeler(rol) if o["kind"] == "insert")

    # --- türetilmiş geometri
    def gerekli(self, *roller: str) -> None:
        eksik = [r for r in roller if not self.eslendi_mi(r)]
        if eksik:
            raise Eksik(f"Katman eşlemesi yapılmadı: {', '.join(eksik)}. Geometrik kural çalıştırılmadı.")
        if self.carpan is None:
            raise Eksik("Birim teyidi yapılmadığı için ölçüm yapılmadı.")

    def parsel(self) -> tuple[Polygon, str, str, bool]:
        """(poligon, handle, katman, belirsiz_mi)"""
        self.gerekli("parsel_siniri")
        pl = self.poligonlar("parsel_siniri")
        if not pl:
            raise Eksik("parsel_siniri katmanında kapalı poligon bulunamadı.", katman=",".join(self.katmanlar("parsel_siniri")))
        pg, h, k = max(pl, key=lambda t: t[0].area)
        return pg, h, k, len(pl) > 1

    def bina(self) -> tuple[Polygon | MultiPolygon, str, str]:
        self.gerekli("bina_oturumu")
        bl = self.poligonlar("bina_oturumu")
        if not bl:
            raise Eksik("bina_oturumu katmanında kapalı poligon bulunamadı.", katman=",".join(self.katmanlar("bina_oturumu")))
        geo = unary_union([b[0] for b in bl])
        return geo, ",".join(b[1] for b in bl)[:80], ",".join(sorted({b[2] for b in bl}))

    def yol(self):
        self.gerekli("yol_siniri")
        g = self.cizgi_geometri("yol_siniri")
        if g is None or g.is_empty:
            raise Eksik("yol_siniri katmanında geometri bulunamadı.", katman=",".join(self.katmanlar("yol_siniri")))
        return g

    def kenarlar(self) -> dict[str, Any]:
        """Parsel kenarlarını ön/arka/yan olarak sınıflar (yol_siniri gerekir)."""
        if "kenar" in self._cache:
            return self._cache["kenar"]
        pg, h, k, coklu = self.parsel()
        yol = self.yol()
        basit = pg.simplify(0.05, preserve_topology=True)
        pts = list(basit.exterior.coords)[:-1]
        kenarlar = [(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts))]
        mes = []
        for a, b in kenarlar:
            mes.append(max(Point(a).distance(yol), Point(b).distance(yol)))
        dmin = min(mes)
        on_idx = [i for i, d in enumerate(mes) if d <= dmin + 0.5]
        on = kenarlar[on_idx[0]] if len(on_idx) == 1 else kenarlar[min(range(len(mes)), key=lambda i: mes[i])]
        arka_i = max(
            (i for i in range(len(kenarlar)) if i not in on_idx),
            key=lambda i: _nokta_dogru_mesafe(
                ((kenarlar[i][0][0] + kenarlar[i][1][0]) / 2, (kenarlar[i][0][1] + kenarlar[i][1][1]) / 2), on[0], on[1]),
            default=None,
        )
        yan_idx = [i for i in range(len(kenarlar)) if i not in on_idx and i != arka_i]
        sonuc = {
            "parsel": pg, "handle": h, "katman": k, "coklu_parsel": coklu,
            "kenarlar": kenarlar, "on_idx": on_idx, "on": on, "arka_idx": arka_i,
            "yan_idx": yan_idx, "kose_parsel": len(on_idx) > 1, "yol": yol,
            "yol_parsel_mesafe": dmin,
        }
        if dmin > 1.0:
            self.belirsiz.append(f"Yol sınırı parsel kenarına {dmin:.2f} m uzaklıkta; ön cephe tespiti doğrulanmalı.")
        self._cache["kenar"] = sonuc
        return sonuc


# ----------------------------------------------------------------- kurallar
def _kat(b: Baglam) -> int:
    v = b.form.get("proje_kat_adedi")
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise Eksik("İmar durumu formunda proje kat adedi yok.") from None
    if n < 1:
        raise Eksik("Proje kat adedi geçersiz.")
    return n


def _taban_formul(ifade: str, nizam: str, yan: float | None) -> tuple[float, str]:
    taban = sayi(ifade)
    if "yan_bahce_toplami" in ifade:
        if yan is None:
            raise Eksik("Ayrık nizam için imar durumu yan bahçe mesafesi girilmedi.")
        return 2 * yan + taban, f"2×{f2(yan)}+{f2(taban)}"
    if "yan_bahce" in ifade:
        if yan is None:
            raise Eksik("Blok başı nizam için imar durumu yan bahçe mesafesi girilmedi.")
        return yan + taban, f"{f2(yan)}+{f2(taban)}"
    return taban, f2(taban)


def k01(b: Baglam, kural: dict[str, Any]) -> dict[str, Any]:
    pg, h, k, coklu = b.parsel()
    basit = pg.simplify(0.05, preserve_topology=True)
    pts = list(basit.exterior.coords)
    kenar = [LineString([pts[i], pts[i + 1]]).length for i in range(len(pts) - 1)]
    olc = min(kenar)
    nizam = b.form.get("nizam")
    if nizam not in ("ayrik", "bitisik", "blok_basi"):
        raise Eksik("Nizam (ayrık/bitişik/blok başı) seçilmedi.", f2(olc), katman=k, handle=h)
    kat = _kat(b)
    yan = _float(b.form, "yan_bahce_m")
    notlar = [f"Ölçüm: parsel poligonunun en kısa kenarı ({len(kenar)} kenar)."]
    if 5 <= kat <= 9:
        artis = sayi(sinir_al(kural, "5_9_kat"))
        lim4, ifade = _taban_formul(sinir_al(kural, "4_kata_kadar", nizam), nizam, yan)
        ref = lim4 + (kat - 4) * artis
        raise Eksik(
            f"5–9 kat için tablo '+{f2(artis)}m/kat' diyor; uygulama biçimi yoruma açık. Referans (4 kat üstü her kat için ekleme yorumu): {f2(ref)} m.",
            f2(olc), f">={f2(ref)} (yorum)", k, h)
    anahtar = "4_kata_kadar" if kat <= 4 else "10_kat_ust"
    lim, ifade = _taban_formul(sinir_al(kural, anahtar, nizam), nizam, yan)
    s = karsilastir(olc, lim, ">=")
    if coklu:
        s = MANUEL
        notlar.append("parsel_siniri katmanında birden fazla poligon var; en büyüğü kullanıldı.")
    if len(kenar) > 4:
        s = MANUEL
        notlar.append("Düzensiz parsel (4'ten fazla kenar); en kısa kenar ölçüsü elle doğrulanmalı.")
    return dict(olculen=f2(olc) + " m", sinir=f">={ifade} = {f2(lim)} m ({anahtar}, {nizam})", katman=k, handle=h, sonuc=s, not_="; ".join(notlar))


def k02(b: Baglam, kural: dict[str, Any]) -> dict[str, Any]:
    ke = b.kenarlar()
    if ke["kose_parsel"]:
        raise Eksik("Birden fazla yol cephesi (köşe parsel); ön/arka cephe tespiti belirsiz.", katman=ke["katman"], handle=ke["handle"])
    if ke["arka_idx"] is None:
        raise Eksik("Arka cephe tespit edilemedi.", katman=ke["katman"], handle=ke["handle"])
    a, c = ke["kenarlar"][ke["arka_idx"]]
    on = ke["on"]
    olc = (_nokta_dogru_mesafe(a, *on) + _nokta_dogru_mesafe(c, *on)) / 2
    kullanim = b.form.get("kullanim")
    on_bahce = _float(b.form, "on_bahce_m")
    kat = _kat(b)
    if kullanim == "konut":
        if on_bahce and on_bahce > 0:
            lim = on_bahce + sayi(sinir_al(kural, "konut_on_bahceli"))
            ifade = f"ön bahçe {f2(on_bahce)} + {f2(sayi(sinir_al(kural, 'konut_on_bahceli')))}"
        else:
            lim = sayi(sinir_al(kural, "konut_on_bahcesiz"))
            ifade = "konut, ön bahçesiz"
    elif kullanim == "ticaret" and kat == 1:
        lim = sayi(sinir_al(kural, "1_katli_ticaret"))
        ifade = "1 katlı ticaret"
    else:
        raise Eksik(f"'{kullanim}' kullanımı ve {kat} kat için tabloda parsel derinliği sınırı yok.", f2(olc) + " m", katman=ke["katman"], handle=ke["handle"])
    s = karsilastir(olc, lim, ">=")
    notlar = ["Ölçüm: arka cephe köşelerinden ön cephe hattına dik mesafelerin ortalaması."]
    if ke["coklu_parsel"]:
        s = MANUEL
        notlar.append("Birden fazla parsel poligonu; en büyüğü kullanıldı.")
    return dict(olculen=f2(olc) + " m", sinir=f">={f2(lim)} m ({ifade})", katman=ke["katman"], handle=ke["handle"], sonuc=s, not_="; ".join(notlar))


def _bantlar(kural: dict[str, Any]) -> list[tuple[float, float, int, str]]:
    out = []
    for anahtar, deger in kural.get("sinir", {}).items():
        if "paiy" in anahtar:
            continue
        m = re.fullmatch(r"(?:yol_)?(\d+)m_alt", anahtar)
        if m:
            out.append((0.0, float(m.group(1)), int(deger), anahtar))
            continue
        m = re.fullmatch(r"(\d+)_(\d+)m", anahtar)
        if m:
            out.append((float(m.group(1)), float(m.group(2)), int(deger), anahtar))
            continue
        m = re.fullmatch(r"(\d+)m_ust(?:_konya)?", anahtar)
        if m:
            out.append((float(m.group(1)), math.inf, int(deger), anahtar))
    if not out:
        raise KuralTanimEksik("K03 yol genişliği bantları okunamadı.")
    return sorted(out)


def k03(b: Baglam, kural: dict[str, Any]) -> dict[str, Any]:
    w = _float(b.form, "yol_genisligi_m")
    if w is None or w <= 0:
        raise Eksik("Yol genişliği girilmedi.")
    kat = _kat(b)
    bantlar = _bantlar(kural)
    sinirlar = sorted({x for lo, hi, _, _ in bantlar for x in (lo, hi) if 0 < x < math.inf})
    yakin = [s for s in sinirlar if abs(w - s) <= tol(s)]
    bant = next(((lo, hi, n, a) for lo, hi, n, a in bantlar if lo <= w < hi), None)
    if bant is None:
        raise Eksik(f"Yol genişliği {f2(w)} m için bant bulunamadı.")
    lim = bant[2]
    notlar = ["Ölçülen değer formdaki proje kat adedi beyanıdır (bodrum hariç); DXF kesitinden doğrulanmalı.",
              "İmar planında daha az kat öngörülmüşse plan esas alınır."]
    if yakin:
        return dict(olculen=f"{kat} kat", sinir=f"yol {f2(w)} m bant sınırında ({yakin[0]} m)", katman="form", handle="-", sonuc=MANUEL,
                    not_="Yol genişliği bant sınırına tolerans içinde yakın; bant seçimi elle yapılmalı. " + " ".join(notlar))
    s = karsilastir(kat, lim, "<=", metre=False, tam_sayi=True)
    if s == UYGUN:
        s = MANUEL
    return dict(olculen=f"{kat} kat", sinir=f"<={lim} kat (yol {f2(w)} m, {bant[3]})", katman="form", handle="-", sonuc=s, not_=" ".join(notlar))


def _parsel_alani(b: Baglam) -> tuple[float, str, str, list[str], bool]:
    pg, h, k, coklu = b.parsel()
    notlar = []
    belirsiz = coklu
    if coklu:
        notlar.append("Birden fazla parsel poligonu; en büyüğü kullanıldı.")
    beyan = _float(b.form, "parsel_alani_m2")
    if beyan and beyan > 0:
        fark = abs(pg.area - beyan) / beyan
        if fark > 0.02:
            belirsiz = True
            notlar.append(f"DXF parsel alanı ({f2(pg.area)} m²) form değerinden ({f2(beyan)} m²) %{fark*100:.1f} farklı.")
    return pg.area, h, k, notlar, belirsiz


def k04(b: Baglam, kural: dict[str, Any]) -> dict[str, Any]:
    pa, ph, pk, notlar, belirsiz = _parsel_alani(b)
    bina, bh, bk = b.bina()
    taks = bina.area / pa
    kullanim = b.form.get("kullanim")
    nizam = b.form.get("nizam")
    plan = _float(b.form, "taks")
    if plan is not None and plan > 0:
        lim, kaynak = plan, "imar durumu"
    elif nizam in ("ayrik", "blok_basi"):
        lim, kaynak = sayi(sinir_al(kural, "paiy_default")) / 100.0, "PAİY varsayılan (plan yok)"
    else:
        raise Eksik("İmar durumunda TAKS yok ve nizam ayrık/blok değil.", f"{taks:.3f}", katman=bk, handle=bh)
    ilave_ust = None
    if kullanim == "konut":
        ifade = str(sinir_al(kural, "166_konut"))
    elif kullanim == "ticaret":
        ifade = str(sinir_al(kural, "166_ticaret"))
    else:
        ifade = None
    if ifade:
        tavan = float(_SAYI.findall(ifade)[0].replace(",", ".")) / 100.0
        ilave = sayi(ifade)
        ilave_ust = min(lim + ilave, tavan) if lim < tavan else lim
    s = karsilastir(taks, lim, "<=", metre=False)
    if s == HATA:
        ust = ilave_ust if ilave_ust is not None else lim + 0.05
        if taks <= ust + tol(ust, False):
            s = MANUEL
            notlar.append("166 Md.2(1) +0.05 ilave bandında; ilave şartları elle kontrol edilmeli.")
    if belirsiz and s != HATA:
        s = MANUEL
    notlar.insert(0, f"Taban alanı {f2(bina.area)} m² / parsel alanı {f2(pa)} m².")
    return dict(olculen=f"{taks:.3f}", sinir=f"<={lim:.3f} ({kaynak})", katman=f"{pk} | {bk}", handle=f"{ph} | {bh}"[:80], sonuc=s, not_="; ".join(notlar))


def k05(b: Baglam, kural: dict[str, Any]) -> dict[str, Any]:
    sinir_al(kural, "imar_plani")
    emsal = _float(b.form, "emsal")
    if emsal is None or emsal <= 0:
        raise Eksik("İmar durumunda emsal (KAKS) girilmedi.")
    pa, ph, pk, notlar, belirsiz = _parsel_alani(b)
    beyan_mi = False
    if b.eslendi_mi("emsal_alani"):
        pl = b.poligonlar("emsal_alani")
        if not pl:
            raise Eksik("emsal_alani katmanında kapalı poligon yok.", katman=",".join(b.katmanlar("emsal_alani")))
        toplam = sum(p[0].area for p in pl)
        katman, handle = ",".join(sorted({p[2] for p in pl})), ",".join(p[1] for p in pl)[:80]
    else:
        toplam = _float(b.form, "toplam_emsal_alani_m2")
        if toplam is None:
            raise Eksik("emsal_alani katmanı eşlenmedi ve formda toplam emsal alanı yok.")
        beyan_mi, katman, handle = True, "form", "-"
        notlar.append("Toplam emsal alanı form beyanıdır; DXF'ten ölçülmedi.")
    kaks = toplam / pa
    s = karsilastir(kaks, emsal, "<=", metre=False)
    if (beyan_mi or belirsiz) and s == UYGUN:
        s = MANUEL
    notlar.insert(0, f"Toplam kat alanı {f2(toplam)} m² / parsel {f2(pa)} m². 166: emsal artırılmaz.")
    return dict(olculen=f"{kaks:.3f}", sinir=f"<={emsal:.3f} (imar planı)", katman=f"{pk} | {katman}", handle=f"{ph} | {handle}"[:80], sonuc=s, not_="; ".join(notlar))


def k06(b: Baglam, kural: dict[str, Any]) -> dict[str, Any]:
    bina, bh, bk = b.bina()
    yol = b.yol()
    olc = bina.distance(yol)
    lim_t = sayi(sinir_al(kural, "minimum"))
    form = _float(b.form, "on_bahce_m")
    lim = max(lim_t, form) if form else lim_t
    s = karsilastir(olc, lim, ">=")
    n = "Ölçüm: bina oturumu ile yol sınırı arasındaki en kısa mesafe."
    if form and form != lim_t:
        n += f" Tablo {f2(lim_t)} m, imar durumu {f2(form)} m; büyüğü esas alındı. Plan notu farklıysa elle değerlendirin."
    return dict(olculen=f2(olc) + " m", sinir=f">={f2(lim)} m", katman=bk, handle=bh, sonuc=s, not_=n)


def _bahce_limiti(b: Baglam, kural: dict[str, Any], form_alan: str) -> tuple[float, str]:
    lim_t = sayi(sinir_al(kural, "minimum"))
    form = _float(b.form, form_alan)
    taban = max(lim_t, form) if form else lim_t
    kat = _kat(b)
    ek = 0.0
    if kat > 4:
        ek = (kat - 4) * sayi(sinir_al(kural, "4_kat_ust"))
    ifade = f"{f2(taban)}" + (f" + ({kat}-4)×{f2(sayi(sinir_al(kural, '4_kat_ust')))}" if ek else "")
    return taban + ek, ifade


def k07(b: Baglam, kural: dict[str, Any]) -> dict[str, Any]:
    nizam = b.form.get("nizam")
    if nizam != "ayrik":
        raise Eksik(f"Nizam '{nizam}': yan bahçe yalnızca serbest cephede aranır; elle kontrol edilmeli.")
    ke = b.kenarlar()
    if ke["kose_parsel"]:
        raise Eksik("Köşe parsel: yan/arka cephe ayrımı belirsiz.", katman=ke["katman"], handle=ke["handle"])
    bina, bh, bk = b.bina()
    if not ke["yan_idx"]:
        raise Eksik("Yan cephe kenarı tespit edilemedi.", katman=ke["katman"], handle=ke["handle"])
    olcler = [bina.distance(LineString(ke["kenarlar"][i])) for i in ke["yan_idx"]]
    olc = min(olcler)
    lim, ifade = _bahce_limiti(b, kural, "yan_bahce_m")
    s = karsilastir(olc, lim, ">=")
    notlar = [f"Yan cephe mesafeleri: {', '.join(f2(x) for x in olcler)} m; en küçüğü esas alındı."]
    h = _float(b.form, "bina_yuksekligi_m")
    ozel = sinir_al(kural, "60_50m_yukseklik")
    if h is not None and h >= 50.0:
        s = MANUEL
        notlar.append(f"Bina yüksekliği {f2(h)} m: yüksek bina özel sınırı ('60_50m_yukseklik': {ozel}) uygulanma koşulu elle kontrol edilmeli.")
    if ke["coklu_parsel"]:
        s = MANUEL
        notlar.append("Birden fazla parsel poligonu.")
    return dict(olculen=f2(olc) + " m", sinir=f">={ifade} = {f2(lim)} m", katman=f"{ke['katman']} | {bk}", handle=bh, sonuc=s, not_="; ".join(notlar))


def k08(b: Baglam, kural: dict[str, Any]) -> dict[str, Any]:
    ke = b.kenarlar()
    if ke["kose_parsel"]:
        raise Eksik("Köşe parsel: arka cephe tespiti belirsiz.", katman=ke["katman"], handle=ke["handle"])
    if ke["arka_idx"] is None:
        raise Eksik("Arka cephe kenarı tespit edilemedi.", katman=ke["katman"], handle=ke["handle"])
    bina, bh, bk = b.bina()
    olc = bina.distance(LineString(ke["kenarlar"][ke["arka_idx"]]))
    lim, ifade = _bahce_limiti(b, kural, "arka_bahce_m")
    s = karsilastir(olc, lim, ">=")
    notlar = ["Ölçüm: bina oturumu ile arka parsel kenarı arasındaki en kısa mesafe."]
    if ke["coklu_parsel"]:
        s = MANUEL
        notlar.append("Birden fazla parsel poligonu.")
    return dict(olculen=f2(olc) + " m", sinir=f">={ifade} = {f2(lim)} m", katman=f"{ke['katman']} | {bk}", handle=bh, sonuc=s, not_="; ".join(notlar))


def k09(b: Baglam, kural: dict[str, Any]) -> dict[str, Any]:
    if b.form.get("nizam") == "bitisik":
        raise Eksik(f"Bitişik nizam: bitişik sınıra yaklaşma ({sinir_al(kural, 'bitisik_nizam')}) elle kontrol edilmeli.")
    b.gerekli("cikma")
    cikmalar = b.poligonlar("cikma")
    if not cikmalar:
        raise Eksik("cikma katmanında kapalı poligon bulunamadı; projede çıkma yoksa kural uygulanmaz.", katman=",".join(b.katmanlar("cikma")))
    ke = b.kenarlar()
    bina, _, _ = b.bina()
    on_lines = [LineString(ke["kenarlar"][i]) for i in ke["on_idx"]]
    diger = [LineString(e) for i, e in enumerate(ke["kenarlar"]) if i not in ke["on_idx"]]
    tasma_yol = sayi(sinir_al(kural, "yol_cephesi_tasma"))
    yaklas_yol = sayi(sinir_al(kural, "yol_cephesi_yaklasma_konya"))
    tasma_yan = sayi(sinir_al(kural, "yan_arka_tasma"))
    yaklas_yan = sayi(sinir_al(kural, "yan_arka_yaklasma"))
    satirlar, sonuclar = [], []
    for pg, h, k in cikmalar:
        tasma = max(Point(p).distance(bina) for p in pg.exterior.coords)
        d_on = min(pg.distance(l) for l in on_lines) if on_lines else math.inf
        d_dig = min(pg.distance(l) for l in diger) if diger else math.inf
        if d_on <= d_dig:
            s1, s2 = karsilastir(tasma, tasma_yol, "<="), karsilastir(d_on, yaklas_yol, ">=")
            satirlar.append(f"{h}: yol cephesi, taşma {f2(tasma)} (<={f2(tasma_yol)}), yaklaşma {f2(d_on)} (>={f2(yaklas_yol)})")
        else:
            s1, s2 = karsilastir(tasma, tasma_yan, "<="), karsilastir(d_dig, yaklas_yan, ">=")
            satirlar.append(f"{h}: yan/arka cephe, taşma {f2(tasma)} (<={f2(tasma_yan)}), yaklaşma {f2(d_dig)} (>={f2(yaklas_yan)})")
        sonuclar.append((en_kotu([s1, s2]), h, k))
    s = en_kotu([x[0] for x in sonuclar])
    kotu = next((x for x in sonuclar if x[0] == s), sonuclar[0])
    return dict(olculen=f"{len(cikmalar)} çıkma", sinir=f"yol: taşma<={f2(tasma_yol)}, yaklaşma>={f2(yaklas_yol)}; yan/arka: taşma<={f2(tasma_yan)}, yaklaşma>={f2(yaklas_yan)}",
                katman=kotu[2], handle=kotu[1], sonuc=s, not_="; ".join(satirlar))


def k10(b: Baglam, kural: dict[str, Any]) -> dict[str, Any]:
    zemin = _float(b.form, "zemin_kat_yuksekligi_m")
    normal = _float(b.form, "normal_kat_yuksekligi_m")
    bodrum = _float(b.form, "bodrum_kat_yuksekligi_m")
    if zemin is None and normal is None and bodrum is None:
        raise Eksik("Kat yükseklikleri formda girilmedi; kesitten elle kontrol edilmeli.")
    kullanim = b.form.get("kullanim")
    sonuclar, satir = [], []
    if zemin is not None:
        if b.form.get("asma_kat_var"):
            lim, ad = sayi(sinir_al(kural, "asma_katli_zemin_konya")), "asma katlı zemin (Konya)"
        elif kullanim == "ticaret":
            lim, ad = sayi(sinir_al(kural, "ticaret_zemin")), "ticaret zemin"
        elif kullanim == "konut":
            lim, ad = sayi(sinir_al(kural, "konut_zemin")), "konut zemin"
        else:
            lim, ad = None, "karma"
        if lim is None:
            sonuclar.append(MANUEL)
            satir.append(f"zemin {f2(zemin)} m: karma kullanımda sınır elle seçilmeli")
        else:
            sonuclar.append(karsilastir(zemin, lim, "<="))
            satir.append(f"zemin {f2(zemin)} m (<={f2(lim)} {ad})")
    if normal is not None:
        lim = sayi(sinir_al(kural, "diger"))
        alt = sayi(sinir_al(kural, "iskan_min"))
        s = karsilastir(normal, lim, "<=")
        if normal < alt - tol(alt):
            s = HATA
        sonuclar.append(s)
        satir.append(f"normal kat {f2(normal)} m (<={f2(lim)}; iskân asgari {f2(alt)})")
    if bodrum is not None:
        alt = sayi(sinir_al(kural, "bodrum_min"))
        sonuclar.append(HATA if bodrum < alt - tol(alt) else MANUEL)
        satir.append(f"bodrum {f2(bodrum)} m (asgari {f2(alt)})")
    s = en_kotu(sonuclar)
    if s == UYGUN:
        s = MANUEL
    return dict(olculen="; ".join(satir), sinir="K10 tablo değerleri", katman="form", handle="-", sonuc=s,
                not_="Değerler form beyanıdır (döşeme üst kotu - üst kat döşeme üst kotu); kesitten doğrulanmalı. Asgari değerler net iç yükseklik olabilir.")


def k11(b: Baglam, kural: dict[str, Any]) -> dict[str, Any]:
    cephe_lim = sayi(sinir_al(kural, "kademe_cephe_konya"))
    yuk_lim = sayi(sinir_al(kural, "kademe_yukseklik"))
    if not b.form.get("kademe_var"):
        raise Eksik("Kademelendirme beyan edilmedi; arazi eğimi varsa kesitten elle kontrol edilmeli.",
                    sinir=f"cephe>={f2(cephe_lim)}, yükseklik<={f2(yuk_lim)}")
    cephe = _float(b.form, "kademe_cephe_m")
    yuk = _float(b.form, "kademe_yuksekligi_m")
    if cephe is None and yuk is None:
        raise Eksik("Kademe ölçüleri girilmedi.", sinir=f"cephe>={f2(cephe_lim)}, yükseklik<={f2(yuk_lim)}")
    sonuclar, satir = [], []
    if cephe is not None:
        sonuclar.append(karsilastir(cephe, cephe_lim, ">="))
        satir.append(f"kademe cephe {f2(cephe)} m")
    if yuk is not None:
        sonuclar.append(karsilastir(yuk, yuk_lim, "<="))
        satir.append(f"kademe yükseklik {f2(yuk)} m")
    s = en_kotu(sonuclar)
    if s == UYGUN:
        s = MANUEL
    return dict(olculen="; ".join(satir), sinir=f"cephe>={f2(cephe_lim)} m (Konya), yükseklik<={f2(yuk_lim)} m", katman="form", handle="-", sonuc=s,
                not_="Form beyanı; kesit/görünüşten doğrulanmalı.")


def k12(b: Baglam, kural: dict[str, Any]) -> dict[str, Any]:
    ic_min = sayi(sinir_al(kural, "ic_yukseklik_min"))
    zemin_max = sayi(sinir_al(kural, "asma_katli_zemin_konya"))
    if not b.form.get("asma_kat_var"):
        raise Eksik("Asma kat beyan edilmedi; kural uygulanmaz (projede asma kat varsa elle kontrol edin).")
    sonuclar, satir = [], []
    if b.form.get("kullanim") == "konut":
        sonuclar.append(HATA)
        satir.append(f"konut kullanımında asma kat: {sinir_al(kural, 'zemin_ticari_degilse')}")
    ic = _float(b.form, "asma_kat_ic_yukseklik_m")
    if ic is not None:
        sonuclar.append(karsilastir(ic, ic_min, ">="))
        satir.append(f"iç yükseklik {f2(ic)} m (>={f2(ic_min)})")
    zemin = _float(b.form, "zemin_kat_yuksekligi_m")
    if zemin is not None:
        sonuclar.append(karsilastir(zemin, zemin_max, "<="))
        satir.append(f"asma katlı zemin {f2(zemin)} m (<={f2(zemin_max)})")
    s = en_kotu(sonuclar)
    if s == UYGUN:
        s = MANUEL
    return dict(olculen="; ".join(satir) or "-", sinir=f"iç>={f2(ic_min)}; zemin<={f2(zemin_max)}; yola yaklaşma {sinir_al(kural, 'yol_yaklasma')}",
                katman="form", handle="-", sonuc=s, not_="Yola yaklaşma koşulu ve asma kat alanı elle kontrol edilmeli.")


def k13(b: Baglam, kural: dict[str, Any]) -> dict[str, Any]:
    sinir_al(kural, "kuranglez_parsel")
    if not b.eslendi_mi("kuranglez"):
        raise Eksik("kuranglez katmanı eşlenmedi; bodrum döşeme/gömülülük koşulları elle kontrol edilmeli.")
    pg, ph, pk, coklu = b.parsel()
    bina, _, _ = b.bina()
    kl = b.poligonlar("kuranglez")
    if not kl:
        raise Eksik("kuranglez katmanında kapalı poligon yok.", katman=",".join(b.katmanlar("kuranglez")))
    satir, sonuclar = [], []
    for g, h, k in kl:
        disari = g.difference(pg).area
        uzak = g.distance(bina)
        s1 = HATA if disari > 0.01 else UYGUN
        s2 = HATA if uzak > config.TOL_METRE else UYGUN
        sonuclar.append((en_kotu([s1, s2]), h, k))
        satir.append(f"{h}: parsel dışı alan {f2(disari)} m², binaya mesafe {f2(uzak)} m")
    s = en_kotu([x[0] for x in sonuclar])
    if s == UYGUN:
        s = MANUEL
    kotu = next((x for x in sonuclar if x[0] == HATA), sonuclar[0])
    return dict(olculen="; ".join(satir), sinir="kuranglez parsel içinde ve binaya bitişik", katman=kotu[2], handle=kotu[1], sonuc=s,
                not_="Konut bodrum döşemesinin gömülülüğü ve ticari havalandırma şartı elle kontrol edilmeli.")


def _alanlar(b: Baglam, rol: str, form_alan: str) -> tuple[list[tuple[float, str, str]], bool]:
    if b.eslendi_mi(rol):
        pl = b.poligonlar(rol)
        if not pl:
            raise Eksik(f"{rol} katmanında kapalı poligon yok.", katman=",".join(b.katmanlar(rol)))
        return [(p[0].area, p[1], p[2]) for p in pl], False
    bb = b.form.get(form_alan) or []
    out = []
    for i, x in enumerate(bb):
        try:
            out.append((float(x.get("alan_m2")), f"form#{i+1}", str(x.get("tur", ""))))
        except (TypeError, ValueError, AttributeError):
            continue
    if not out:
        raise Eksik(f"{rol} katmanı eşlenmedi ve formda bağımsız bölüm alanı yok.")
    return out, True


def _oran(ifade: str) -> float:
    m = re.search(r"(\d+)\s*daire\s*/\s*(\d+)\s*otopark", ifade)
    if m:
        return float(m.group(2)) / float(m.group(1))
    m = re.search(r"(\d+)\s*otopark\s*/\s*daire", ifade)
    if m:
        return float(m.group(1))
    raise KuralTanimEksik(f"Otopark oranı okunamadı: {ifade}")


def k14(b: Baglam, kural: dict[str, Any]) -> dict[str, Any]:
    if b.form.get("kullanim") != "konut":
        raise Eksik("Otopark tablosu yalnızca konut için tanımlı; diğer kullanımlar elle kontrol edilmeli.")
    bantlar = []
    for anahtar, deger in kural.get("sinir", {}).items():
        m = re.fullmatch(r"konut_(\d+)m2_alt", anahtar)
        if m:
            bantlar.append((0.0, float(m.group(1)), _oran(deger)))
            continue
        m = re.fullmatch(r"konut_(\d+)_(\d+)m2", anahtar)
        if m:
            bantlar.append((float(m.group(1)), float(m.group(2)), _oran(deger)))
            continue
        m = re.fullmatch(r"konut_(\d+)m2_ust", anahtar)
        if m:
            bantlar.append((float(m.group(1)), math.inf, _oran(deger)))
    if not bantlar:
        raise KuralTanimEksik("K14 daire büyüklüğü bantları okunamadı.")
    misafir_anahtar = next((a for a in kural.get("sinir", {}) if re.fullmatch(r"\d+_daire_sit", a)), None)
    if misafir_anahtar is None:
        raise KuralTanimEksik("K14 misafir otoparkı eşiği okunamadı.")
    misafir = str(sinir_al(kural, misafir_anahtar))
    esik_daire = int(misafir_anahtar.split("_")[0])
    her = sayi(re.search(r"her\s*(\d+)", misafir).group(1)) if re.search(r"her\s*(\d+)", misafir) else 10.0
    alanlar, beyan = _alanlar(b, "bagimsiz_bolum", "bagimsiz_bolumler")
    gmin = gmax = 0.0
    for a, _, _ in alanlar:
        olasi = [o for lo, hi, o in bantlar if lo - tol(lo) <= a < hi + (tol(hi) if hi < math.inf else 0)]
        if not olasi:
            raise Eksik(f"{f2(a)} m² için bant bulunamadı.")
        gmin += min(olasi)
        gmax += max(olasi)
    n = len(alanlar)
    gerek_min = math.floor(gmin + 1e-9)
    gerek_max = math.ceil(gmax - 1e-9)
    notlar = [f"{n} daire; gereken otopark {gerek_min}–{gerek_max} (yuvarlama/bant sınırı belirsizliği)."]
    if n >= esik_daire:
        gerek_min += math.floor(n / her)
        gerek_max += math.ceil(n / her)
        notlar.append(f"{esik_daire}+ daire: misafir otoparkı eklendi.")
    b.gerekli("otopark")
    ekleme = b.ekleme_sayisi("otopark")
    if ekleme:
        olc = ekleme
        notlar.append("Sayım: otopark katmanındaki blok eklemeleri.")
    else:
        olc = len(b.poligonlar("otopark"))
        notlar.append("Sayım: otopark katmanındaki kapalı poligonlar.")
    if olc >= gerek_max:
        s = UYGUN
    elif olc < gerek_min:
        s = HATA
    else:
        s = MANUEL
    if beyan and s == UYGUN:
        s = MANUEL
        notlar.append("Daire alanları form beyanından alındı.")
    notlar.append("Bedel/başka parselde karşılanan otoparklar dikkate alınmadı.")
    return dict(olculen=f"{olc} otopark", sinir=f">={gerek_max} (asgari {gerek_min})", katman=",".join(b.katmanlar("otopark")), handle="-", sonuc=s, not_="; ".join(notlar))


def k15(b: Baglam, kural: dict[str, Any]) -> dict[str, Any]:
    konut = sayi(sinir_al(kural, "konut"))
    ofis = sayi(sinir_al(kural, "ofis_buro_dukkan"))
    alanlar, beyan = _alanlar(b, "bagimsiz_bolum", "bagimsiz_bolumler")
    kullanim = b.form.get("kullanim")
    kat = _kat(b)
    if kat == 1 and len(alanlar) <= 2:
        raise Eksik(f"İstisna olabilir: {sinir_al(kural, 'istisna')}.", f"{len(alanlar)} BB")
    satir, sonuclar = [], []
    for a, h, tur in alanlar:
        if beyan:
            lim = konut if tur == "konut" else ofis if tur in ("ofis", "buro", "dukkan", "ticaret") else None
        else:
            lim = konut if kullanim == "konut" else ofis if kullanim == "ticaret" else None
        if lim is None:
            sonuclar.append((MANUEL, h, tur))
            satir.append(f"{h}: {f2(a)} m² (tür belirsiz)")
            continue
        sonuclar.append((karsilastir(a, lim, ">=", metre=False), h, tur))
        satir.append(f"{h}: {f2(a)} m² (>={f2(lim)})")
    s = en_kotu([x[0] for x in sonuclar])
    if beyan and s == UYGUN:
        s = MANUEL
    kotu = next((x for x in sonuclar if x[0] == s), sonuclar[0])
    return dict(olculen=f"en küçük {f2(min(a for a, _, _ in alanlar))} m²", sinir=f"konut>={f2(konut)} m², ofis/büro/dükkan>={f2(ofis)} m²",
                katman=kotu[2] if not beyan else "form", handle=kotu[1], sonuc=s,
                not_=("Alanlar poligon alanıdır (brüt kabul); " if not beyan else "Form beyanı; ") + "; ".join(satir)[:600])


def k16(b: Baglam, kural: dict[str, Any]) -> dict[str, Any]:
    konum = b.form.get("kapici_dairesi") or "yok"
    if konum == "yok":
        raise Eksik("Kapıcı dairesi beyan edilmedi; gereklilik elle kontrol edilmeli.")
    b.gerekli("kapici_dairesi")
    pl = b.poligonlar("kapici_dairesi")
    if not pl:
        raise Eksik("kapici_dairesi katmanında kapalı poligon yok.", katman=",".join(b.katmanlar("kapici_dairesi")))
    pg, h, k = max(pl, key=lambda t: t[0].area)
    a = pg.area
    if konum == "bina_ici":
        alt = sayi(sinir_al(kural, "bina_ici_konya"))
        ust = sayi(sinir_al(kural, "bina_ici_max"))
        s = en_kotu([karsilastir(a, alt, ">=", metre=False), karsilastir(a, ust, "<=", metre=False)])
        sinir = f"{f2(alt)}–{f2(ust)} m² (bina içi, Konya)"
    else:
        ust = sayi(sinir_al(kural, "bina_disi"))
        s = karsilastir(a, ust, "<=", metre=False)
        if s == UYGUN:
            s = MANUEL
        sinir = f"<={f2(ust)} m², tek katlı (bina dışı)"
    n = "Ölçüm: kapıcı dairesi poligon alanı." + (" Birden fazla poligon; en büyüğü kullanıldı." if len(pl) > 1 else "")
    if len(pl) > 1 and s == UYGUN:
        s = MANUEL
    return dict(olculen=f2(a) + " m²", sinir=sinir, katman=k, handle=h, sonuc=s, not_=n)


KURAL_FONK: dict[str, Callable[[Baglam, dict[str, Any]], dict[str, Any]]] = {
    "K01": k01, "K02": k02, "K03": k03, "K04": k04, "K05": k05, "K06": k06, "K07": k07, "K08": k08,
    "K09": k09, "K10": k10, "K11": k11, "K12": k12, "K13": k13, "K14": k14, "K15": k15, "K16": k16,
}


# ----------------------------------------------------------------- yürütme
def yururluk_kontrol(form: dict[str, Any]) -> tuple[bool, str]:
    """(tüm kurallar MANUEL mi, gerekçe)"""
    if form.get("insaat_basladi"):
        return True, "İnşaat başlamış olarak beyan edildi; tüm kurallar MANUEL KONTROL."
    t = form.get("basvuru_tarihi")
    if t is None or (isinstance(t, str) and not t.strip()):
        return True, "Başvuru tarihi girilmedi; yürürlük belirlenemedi, tüm kurallar MANUEL KONTROL."
    try:
        d = date.fromisoformat(str(t))
    except (TypeError, ValueError):
        return True, "Başvuru tarihi okunamadı; yürürlük belirlenemedi, tüm kurallar MANUEL KONTROL."
    if d < date.fromisoformat(config.YURURLUK_TARIHI):
        return True, f"Başvuru tarihi {d.strftime('%d.%m.%Y')} yönetmelik yürürlüğünden (17.04.2026) önce; tüm kurallar MANUEL KONTROL."
    return False, ""


def denetle(oturum: dict[str, Any]) -> dict[str, Any]:
    aktif = rules_store.aktif_kurallar()
    icerik = aktif["icerik"]
    b = Baglam(oturum)
    yururluk_manuel, yururluk_neden = yururluk_kontrol(b.form)
    sonuclar = []
    for kural in icerik["kurallar"]:
        kod = kural["kod"]
        temel = {"kural": kod, "ad": kural.get("ad", ""), "kaynak": kural.get("kaynak", "")}
        fonk = KURAL_FONK.get(kod)
        try:
            if fonk is None:
                raise Eksik("Bu kural kodu için değerlendirme fonksiyonu yok.")
            r = fonk(b, kural)
            sonuc = {**temel, "olculen": r["olculen"], "sinir": r["sinir"], "katman": r["katman"], "handle": r["handle"],
                     "sonuc": r["sonuc"], "not": r["not_"]}
        except Eksik as e:
            sonuc = {**temel, "olculen": e.olculen, "sinir": e.sinir, "katman": e.katman, "handle": e.handle, "sonuc": MANUEL, "not": e.neden}
        except KuralTanimEksik as e:
            sonuc = {**temel, "olculen": "-", "sinir": "-", "katman": "-", "handle": "-", "sonuc": MANUEL, "not": str(e)}
        except Exception as e:  # noqa: BLE001 - tek kural hatası tüm denetimi durdurmamalı
            sonuc = {**temel, "olculen": "-", "sinir": "-", "katman": "-", "handle": "-", "sonuc": MANUEL,
                     "not": f"Hesaplama hatası ({type(e).__name__}); elle kontrol edilmeli."}
        ek_not = []
        if yururluk_manuel:
            ek_not.append(yururluk_neden)
        if not aktif["onayli"]:
            ek_not.append("kurallar.json kullanıcı onayı bekliyor (yalnızca taslak var).")
        else:
            if kural.get("durum") != "OTOMATIK" or kural.get("kullanici_onayi") is False:
                ek_not.append("Bu kural kullanıcı tarafından otomatik değerlendirmeye onaylanmadı.")
            guncel, eksik = rules_store.kural_mevzuat_guncel_mi(kural.get("kaynak", ""))
            if not guncel:
                ek_not.append(f"Mevzuat kaydı GÜNCEL değil: {', '.join(eksik)}.")
        if ek_not:
            if sonuc["sonuc"] != MANUEL:
                ek_not.append(f"(Hesaplanan ön sonuç: {sonuc['sonuc']})")
            sonuc["sonuc"] = MANUEL
            sonuc["not"] = (sonuc["not"] + " | " if sonuc["not"] else "") + " ".join(ek_not)
        assert sonuc["sonuc"] in config.SONUCLAR
        sonuclar.append(sonuc)

    otomatik = sum(1 for s in sonuclar if s["sonuc"] in (UYGUN, HATA))
    ozet = {k: sum(1 for s in sonuclar if s["sonuc"] == k) for k in config.SONUCLAR}
    belirsiz = [f"{o['type']} (handle {o['handle']}, katman {o['katman']}): {o['neden']}" for o in (b.dxf.get("okunamayan") or [])]
    belirsiz += list(dict.fromkeys(b.belirsiz))
    belirsiz += [f"DXF notu: {n}" for n in (b.dxf.get("notlar") or [])]
    hesap: dict[str, Any] = {"birim": oturum.get("birim"), "carpan_m": b.carpan}
    try:
        pg, _, _, _ = b.parsel()
        hesap["parsel_alani_dxf_m2"] = round(pg.area, 2)
    except Eksik:
        hesap["parsel_alani_dxf_m2"] = None
    try:
        bina, _, _ = b.bina()
        hesap["bina_taban_alani_m2"] = round(bina.area, 2)
    except Eksik:
        hesap["bina_taban_alani_m2"] = None
    if hesap.get("parsel_alani_dxf_m2") and hesap.get("bina_taban_alani_m2"):
        hesap["taks_olculen"] = round(hesap["bina_taban_alani_m2"] / hesap["parsel_alani_dxf_m2"], 3)
    return {
        "job_id": oturum["job_id"],
        "tarih": rules_store.simdi_tsi(),
        "kurallar_dosya": aktif["dosya"],
        "kurallar_onayli": aktif["onayli"],
        "kurallar_sha256": aktif["sha256"],
        "kurallar_versiyon": icerik.get("versiyon"),
        "yururluk": {"tum_manuel": yururluk_manuel, "neden": yururluk_neden},
        "kapsam_orani": round(100.0 * otomatik / len(sonuclar), 1) if sonuclar else 0.0,
        "ozet": ozet,
        "sonuclar": sonuclar,
        "manuel_liste": [s for s in sonuclar if s["sonuc"] == MANUEL],
        "belirsiz": belirsiz,
        "hesap_ozeti": hesap,
        "form": b.form,
        "yasal_uyari": config.YASAL_UYARI,
        "otomasyon_uyarisi": config.OTOMASYON_UYARISI,
    }
