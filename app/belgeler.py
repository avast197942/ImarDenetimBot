"""Belge yükleme ve belge–DXF referans karşılaştırması.

- Belge tipleri: İmar Durumu Belgesi, Plankote, Tapu Bilgileri, LİHKAP.
- Kabul edilen uzantılar: PDF, JPG, JPEG, PNG, WEBP, TIFF/TIF (içerik imzası da doğrulanır).
- Dosyalar yalnızca yerel diskte, data/belgeler/{job_id}/{tip}/ altında tutulur; hiçbir dış servise gönderilmez.
- Referans değerler: (1) kullanıcının yükleme sırasında girdiği değerler, (2) belgeden yerel olarak okunan değerler
  (ocr_okuyucu: PDF'te önce doğrudan metin [pymupdf/pdfplumber/yerleşik], yetmezse ve görsellerde yerel Tesseract OCR
  tur+eng). Emin olunmayan değerler boş bırakılır; OCR ile bulunanlar "OCR ile bulundu, kontrol edin" diye işaretlenir.
- Denetim sonrası, belge değeri ile DXF ölçümü / denetimde kullanılan değer arasında bariz fark varsa ilgili kural
  MANUEL KONTROL'e düşer ve nota "Belge ile DXF uyuşmuyor" eklenir. Belge yoksa sonuç hiç değiştirilmez.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import unicodedata
import uuid
import zlib
from pathlib import Path
from typing import Any

from starlette.concurrency import run_in_threadpool

from . import config, ocr_okuyucu, rules_store, session_store

TIPLER: dict[str, str] = {
    "imar_durumu": "İmar Durumu Belgesi",
    "plankote": "Plankote",
    "tapu": "Tapu Bilgileri",
    "lihkap": "LİHKAP",
}
UZANTILAR = (".pdf", ".jpg", ".jpeg", ".png", ".webp", ".tiff", ".tif")
META_DOSYA = "belgeler.json"
UYUSMAZLIK_NOTU = "Belge ile DXF uyuşmuyor"

_lock = threading.RLock()


class BelgeHatasi(ValueError):
    """Kullanıcıya 4xx olarak dönecek doğrulama hatası."""

    def __init__(self, mesaj: str, kod: int = 400):
        super().__init__(mesaj)
        self.kod = kod


# Referans alanları: hangi kurallarla ilgili, neyle karşılaştırılır.
#   dxf  : denetim sonucundaki hesap_ozeti anahtarı (DXF ölçümü)  -> öncelikli karşılaştırma
#   form : denetimde kullanılan form (beyan) alanı                 -> DXF ölçümü yoksa / sınır değerleri için
ALANLAR: dict[str, dict[str, Any]] = {
    "parsel_alani_m2": {"ad": "Parsel alanı (m²)", "kurallar": ["K04", "K05"], "dxf": "parsel_alani_dxf_m2",
                        "form": "parsel_alani_m2", "min_fark": 1.0, "aralik": (1.0, 10_000_000.0)},
    "emsal": {"ad": "Emsal (KAKS)", "kurallar": ["K05"], "form": "emsal", "min_fark": 0.01, "aralik": (0.01, 20.0)},
    "taks": {"ad": "TAKS", "kurallar": ["K04"], "form": "taks", "min_fark": 0.01, "aralik": (0.01, 1.0)},
    "kat_adedi": {"ad": "Kat adedi (plan)", "kurallar": ["K03"], "form": "plan_kat_adedi", "tam": True, "aralik": (1, 60)},
    "on_bahce_m": {"ad": "Ön bahçe (m)", "kurallar": ["K06"], "form": "on_bahce_m", "min_fark": 0.10, "aralik": (0.0, 100.0)},
    "yan_bahce_m": {"ad": "Yan bahçe (m)", "kurallar": ["K07"], "form": "yan_bahce_m", "min_fark": 0.10, "aralik": (0.0, 100.0)},
    "arka_bahce_m": {"ad": "Arka bahçe (m)", "kurallar": ["K08"], "form": "arka_bahce_m", "min_fark": 0.10, "aralik": (0.0, 100.0)},
    "yol_genisligi_m": {"ad": "Yol genişliği (m)", "kurallar": ["K03"], "form": "yol_genisligi_m", "min_fark": 0.10, "aralik": (1.0, 200.0)},
}
TOLERANS_ORAN = 0.05  # %5 üzeri fark "bariz" kabul edilir

_NUM = r"(\d+(?:[.,]\d+)*)"
_DESENLER: dict[str, list[str]] = {
    "parsel_alani_m2": [rf"(?:parsel alani|parselin alani|yuzolcumu|yuz olcumu|tapu alani)\s*(?:\((?:m2|m²)\))?\s*[:=]?\s*{_NUM}"],
    "emsal": [rf"(?:emsal|kaks)\s*(?:\([^)]{{0,20}}\))?\s*[:=]?\s*{_NUM}", rf"\be\s*=\s*{_NUM}"],
    "taks": [rf"\btaks\s*[:=]?\s*{_NUM}"],
    "kat_adedi": [r"(?:kat adedi|kat sayisi|kat adet)\s*[:=]?\s*(\d{1,2})\b"],
    "on_bahce_m": [rf"on bahce(?: mesafesi)?\s*[:=]?\s*{_NUM}"],
    "yan_bahce_m": [rf"yan bahce(?: mesafesi)?\s*[:=]?\s*{_NUM}"],
    "arka_bahce_m": [rf"arka bahce(?: mesafesi)?\s*[:=]?\s*{_NUM}"],
    "yol_genisligi_m": [rf"yol genisligi\s*[:=]?\s*{_NUM}"],
}


# ----------------------------------------------------------------- yardımcılar
def _kok() -> Path:
    return Path(config.BELGE_DIR)


def _job_dizin(job_id: str) -> Path:
    if not session_store.gecerli_job_id(job_id):
        raise BelgeHatasi("Geçersiz job_id.", 404)
    kok = _kok().resolve()
    d = (kok / job_id.lower()).resolve()
    if d.parent != kok:
        raise BelgeHatasi("Geçersiz job_id.", 404)
    return d


def tip_dogrula(tip: str) -> str:
    t = (tip or "").strip().lower()
    if t not in TIPLER:
        raise BelgeHatasi(f"Geçersiz belge tipi: '{tip}'. Geçerli tipler: {', '.join(TIPLER)}.")
    return t


def guvenli_ad(ad: str | None) -> str:
    """Yol bileşenlerini atar, yalnızca güvenli karakterleri bırakır."""
    ad = (ad or "").replace("\\", "/").split("/")[-1]
    ad = unicodedata.normalize("NFKD", ad).encode("ascii", "ignore").decode("ascii")
    ad = re.sub(r"[^A-Za-z0-9._-]+", "_", ad).strip("._")
    ad = re.sub(r"\.{2,}", ".", ad)
    return ad[:120] or "belge"


def uzanti(ad: str | None) -> str:
    return Path((ad or "").lower().strip()).suffix


def _imza_uygun(uz: str, bas: bytes) -> bool:
    if uz == ".pdf":
        return b"%PDF" in bas[:1024]
    if uz in (".jpg", ".jpeg"):
        return bas[:3] == b"\xff\xd8\xff"
    if uz == ".png":
        return bas[:8] == b"\x89PNG\r\n\x1a\n"
    if uz == ".webp":
        return bas[:4] == b"RIFF" and bas[8:12] == b"WEBP"
    if uz in (".tif", ".tiff"):
        return bas[:4] in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
    return False


def _meta_yol(job_id: str) -> Path:
    return _job_dizin(job_id) / META_DOSYA


def _meta_oku(job_id: str) -> list[dict[str, Any]]:
    p = _meta_yol(job_id)
    if not p.exists():
        return []
    try:
        return json.loads(p.read_text(encoding="utf-8")).get("belgeler", [])
    except (OSError, ValueError):
        return []


def _meta_yaz(job_id: str, kayitlar: list[dict[str, Any]]) -> None:
    p = _meta_yol(job_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"job_id": job_id.lower(), "belgeler": kayitlar}, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def normalize_metin(s: str) -> str:
    s = s.replace("İ", "i").replace("I", "ı")
    s = s.lower()
    s = s.translate(str.maketrans("ıişğüöçâîû", "iisguocaiu"))
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"\s+", " ", s)


def sayi_cevir(s: Any, alan: bool = False) -> float | None:
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return float(s)
    s = str(s).strip().replace(" ", "")
    if not s:
        return None
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", ".") if s.count(",") == 1 else s.replace(",", "")
    elif s.count(".") > 1:
        s = s.replace(".", "")
    elif alan and re.fullmatch(r"\d{1,3}\.\d{3}", s):
        s = s.replace(".", "")
    try:
        return float(s)
    except ValueError:
        return None


def _aralikta(anahtar: str, v: float | None) -> float | None:
    if v is None:
        return None
    lo, hi = ALANLAR[anahtar]["aralik"]
    if not (lo <= v <= hi):
        return None
    return float(int(round(v))) if ALANLAR[anahtar].get("tam") else v


def degerleri_cikar(metin: str) -> dict[str, float]:
    n = normalize_metin(metin or "")
    out: dict[str, float] = {}
    for anahtar, desenler in _DESENLER.items():
        for d in desenler:
            m = re.search(d, n)
            if m:
                v = _aralikta(anahtar, sayi_cevir(m.group(1), alan=anahtar == "parsel_alani_m2"))
                if v is not None:
                    out[anahtar] = v
                    break
    return out


# ----------------------------------------------------------------- yerel PDF metin çıkarımı (dış servis yok)
def _literal_coz(b: bytes) -> bytes:
    out = bytearray()
    i = 0
    esc = {ord("n"): b"\n", ord("r"): b"\r", ord("t"): b"\t", ord("b"): b"\b", ord("f"): b"\f"}
    while i < len(b):
        c = b[i]
        if c == 0x5C and i + 1 < len(b):
            n = b[i + 1]
            if n in esc:
                out += esc[n]; i += 2; continue
            if 0x30 <= n <= 0x37:
                j = i + 1
                while j < len(b) and j < i + 4 and 0x30 <= b[j] <= 0x37:
                    j += 1
                out.append(int(b[i + 1:j], 8) & 0xFF); i = j; continue
            if n in (0x0A, 0x0D):
                i += 2; continue
            out.append(n); i += 2; continue
        out.append(c); i += 1
    return bytes(out)


def _cmap_oku(dec: bytes, cmap: dict[bytes, str]) -> None:
    def h2s(h: bytes) -> str:
        try:
            return bytes.fromhex(h.decode()).decode("utf-16-be", "ignore")
        except ValueError:
            return ""
    for blok in re.findall(rb"beginbfchar(.*?)endbfchar", dec, re.S):
        for src, dst in re.findall(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", blok):
            cmap[bytes.fromhex(src.decode())] = h2s(dst)
    for blok in re.findall(rb"beginbfrange(.*?)endbfrange", dec, re.S):
        for a, b_, dst in re.findall(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(<[0-9A-Fa-f]+>|\[[^\]]*\])", blok):
            ai, bi, w = int(a, 16), int(b_, 16), len(a) // 2
            if bi - ai > 5000:
                continue
            if dst.startswith(b"<"):
                base = int(dst[1:-1], 16)
                for k in range(ai, bi + 1):
                    try:
                        cmap[k.to_bytes(w, "big")] = chr(base + (k - ai))
                    except (ValueError, OverflowError):
                        pass
            else:
                for k, h in zip(range(ai, bi + 1), re.findall(rb"<([0-9A-Fa-f]+)>", dst)):
                    cmap[k.to_bytes(w, "big")] = h2s(h)


def _hex_coz(h: bytes, cmap: dict[bytes, str]) -> str:
    temiz = re.sub(rb"\s", b"", h)
    return _kod_coz(bytes.fromhex(temiz.decode() + ("0" if len(temiz) % 2 else "")), cmap)


def _kod_coz(raw: bytes, cmap: dict[bytes, str]) -> str:
    if cmap:
        w = 2 if any(len(k) == 2 for k in cmap) else 1
        if len(raw) % w == 0:
            parts = [cmap.get(raw[i:i + w]) for i in range(0, len(raw), w)]
            if parts and sum(1 for x in parts if x) >= 0.6 * len(parts):
                return "".join(x or "" for x in parts)
    return raw.decode("cp1254", "ignore")


_TOKEN = re.compile(rb"\((?:\\.|[^\\()])*\)|<[0-9A-Fa-f\s]+>|\[|\]|-?\d+(?:\.\d+)?|T[dDm*]|TJ|Tj|ET|'|\"", re.S)


def _icerik_metni(dec: bytes, cmap: dict[bytes, str]) -> str:
    out: list[str] = []
    for blok in re.findall(rb"BT(.*?)ET", dec, re.S):
        dizi = False
        for t in _TOKEN.findall(blok):
            if t.startswith(b"("):
                out.append(_kod_coz(_literal_coz(t[1:-1]), cmap))
            elif t.startswith(b"<"):
                out.append(_hex_coz(t[1:-1], cmap))
            elif t == b"[":
                dizi = True
            elif t == b"]":
                dizi = False
            elif t in (b"Td", b"TD", b"Tm", b"T*", b"'", b'"'):
                out.append("\n")
            elif dizi and re.fullmatch(rb"-?\d+(?:\.\d+)?", t):
                if float(t) < -180:
                    out.append(" ")
        out.append("\n")
    return "".join(out)


def pdf_metni(yol: Path, max_bayt: int = 30 * 1024 * 1024) -> str:
    try:
        import pypdf  # type: ignore  # isteğe bağlı; kurulu değilse yerleşik okuyucu kullanılır
        r = pypdf.PdfReader(str(yol))
        metin = "\n".join((p.extract_text() or "") for p in r.pages[:50])
        if metin.strip():
            return metin
    except Exception:  # noqa: BLE001
        pass
    data = yol.read_bytes()[:max_bayt]
    akislar: list[bytes] = []
    for m in re.finditer(rb"stream\r?\n", data):
        bas = m.end()
        son = data.find(b"endstream", bas)
        if son < 0:
            continue
        ham = data[bas:son]
        try:
            dec = zlib.decompressobj().decompress(ham)
        except zlib.error:
            dec = ham
        akislar.append(dec)
    cmap: dict[bytes, str] = {}
    for dec in akislar:
        if b"begincmap" in dec:
            _cmap_oku(dec, cmap)
    return "\n".join(_icerik_metni(dec, cmap) for dec in akislar if b"BT" in dec)


def _cikarim_eski(yol: Path, uz: str) -> tuple[dict[str, float], str]:
    if uz != ".pdf":
        return {}, "Görsel dosya: yerel OCR yok; referans değerleri yükleme sırasında elle girilebilir."
    try:
        metin = pdf_metni(yol)
    except Exception as e:  # noqa: BLE001
        return {}, f"PDF metni okunamadı ({type(e).__name__}); değerler elle girilebilir."
    if not metin.strip():
        return {}, "PDF'te metin katmanı bulunamadı (taranmış olabilir); değerler elle girilebilir."
    d = degerleri_cikar(metin)
    return d, (f"PDF metninden {len(d)} referans değer çıkarıldı." if d else "PDF metninde tanınan referans değer yok.")


def oku_detay(yol: Path, uz: str, dosya_adi: str | None = None) -> tuple[dict[str, float], str, dict[str, Any]]:
    """Belgeyi yerel olarak okur (ocr_okuyucu). Dönüş: (emin olunan değerler, not, okuma özeti)."""
    okuma = ocr_okuyucu.belge_oku(yol, uz, dosya_adi)
    degerler: dict[str, float] = {}
    for k, v in (okuma.get("degerler") or {}).items():
        x = _aralikta(k, v) if k in ALANLAR else None
        if x is not None:
            degerler[k] = x
    if okuma.get("yontem") == "pdf_metin":
        # Geriye dönük uyum: eski desenlerin bulduğu ama yeni eşleyicinin hiç görmediği (belirsiz de değil) alanlar
        gorulen = {a["alan"] for a in okuma.get("alanlar", [])}
        try:
            eski = degerleri_cikar(pdf_metni(yol))
        except Exception:  # noqa: BLE001
            eski = {}
        for k, v in eski.items():
            if k not in gorulen and k not in degerler:
                degerler[k] = v
                okuma["alanlar"].append({"alan": k, "ad": ALANLAR[k]["ad"], "form_alani": ALANLAR[k].get("form"),
                                         "deger": v, "birim": "", "metin": None, "guven": None, "kaynak_yontem": "pdf_metin",
                                         "kaynak_dosya": dosya_adi or yol.name, "uyari": ocr_okuyucu.PDF_UYARI,
                                         "ocr_ile_bulundu": False, "belirsiz": False})
        okuma["degerler"] = dict(degerler)
    return degerler, okuma.get("not", ""), okuma


def _cikarim(yol: Path, uz: str) -> tuple[dict[str, float], str]:
    d, n, _ = oku_detay(yol, uz)
    return d, n


def _okuma_ozeti(okuma: dict[str, Any]) -> dict[str, Any]:
    return {k: okuma.get(k) for k in ("yontem", "alanlar", "nizam", "sayfa_sayisi", "denemeler", "not", "sure_sn")} | {
        "metin_ornegi": (okuma.get("metin_ornegi") or "")[:800], "okuma_zamani": rules_store.simdi_tsi()}


def _kaynak_etiketi(yontem: str | None) -> str:
    return "ocr" if yontem == "ocr" else "belge_metni"


# ----------------------------------------------------------------- kayıt / listeleme
async def kaydet(job_id: str, tip: str, dosyalar: list[Any], kullanici_degerleri: dict[str, Any] | None = None) -> dict[str, Any]:
    tip = tip_dogrula(tip)
    if not dosyalar:
        raise BelgeHatasi("En az bir dosya seçin (alan adı: files).")
    if len(dosyalar) > config.BELGE_MAX_ADET:
        raise BelgeHatasi(f"Tek seferde en fazla {config.BELGE_MAX_ADET} dosya yüklenebilir.")
    for d in dosyalar:
        if uzanti(d.filename) not in UZANTILAR:
            raise BelgeHatasi(f"Desteklenmeyen dosya: '{guvenli_ad(d.filename)}'. Yalnızca PDF, JPG, JPEG, PNG, WEBP, TIFF kabul edilir.")
    elle: dict[str, float] = {}
    for k, v in (kullanici_degerleri or {}).items():
        if k in ALANLAR and v not in (None, ""):
            x = _aralikta(k, sayi_cevir(v, alan=k == "parsel_alani_m2"))
            if x is None:
                raise BelgeHatasi(f"Referans değer geçersiz/aralık dışı: {ALANLAR[k]['ad']} = {v}")
            elle[k] = x
    hedef = _job_dizin(job_id) / tip
    hedef.mkdir(parents=True, exist_ok=True)
    limit = int(config.BELGE_MAX_MB * 1024 * 1024)
    yeni: list[dict[str, Any]] = []
    yazilan: list[Path] = []
    try:
        for d in dosyalar:
            uz = uzanti(d.filename)
            ad = guvenli_ad(d.filename)
            if not ad.lower().endswith(uz):
                ad = f"{Path(ad).stem or 'belge'}{uz}"
            bid = uuid.uuid4().hex[:12]
            yol = hedef / f"{bid}_{ad}"
            h = hashlib.sha256()
            boyut, bas = 0, b""
            with yol.open("wb") as f:
                yazilan.append(yol)
                while True:
                    parca = await d.read(1024 * 1024)
                    if not parca:
                        break
                    if len(bas) < 1024:
                        bas += parca[:1024]
                    boyut += len(parca)
                    if boyut > limit:
                        raise BelgeHatasi(f"'{ad}' {config.BELGE_MAX_MB:.0f} MB belge sınırını aşıyor.", 413)
                    h.update(parca)
                    f.write(parca)
            if boyut == 0:
                raise BelgeHatasi(f"'{ad}' boş dosya.")
            if not _imza_uygun(uz, bas):
                raise BelgeHatasi(f"'{ad}' içeriği {uz} uzantısıyla uyuşmuyor (dosya bozuk veya yanlış uzantılı).")
            cikan, cik_not, okuma = await run_in_threadpool(oku_detay, yol, uz, ad)  # OCR olay döngüsünü kilitlemez
            degerler = {**cikan, **elle}
            kaynak = {k: ("kullanici" if k in elle else _kaynak_etiketi(okuma.get("yontem"))) for k in degerler}
            yeni.append({
                "id": bid, "tip": tip, "tip_adi": TIPLER[tip], "dosya_adi": ad, "kayit_adi": f"{tip}/{yol.name}",
                "boyut_bayt": boyut, "sha256": h.hexdigest(), "yukleme_zamani": rules_store.simdi_tsi(),
                "degerler": degerler, "deger_kaynagi": kaynak, "cikarim_notu": cik_not,
                "kullanici_degerleri": elle, "okuma": _okuma_ozeti(okuma),
            })
    except BaseException:
        for p in yazilan:
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
        raise
    finally:
        for d in dosyalar:
            try:
                await d.close()
            except Exception:  # noqa: BLE001
                pass
    with _lock:
        kayitlar = _meta_oku(job_id) + yeni
        _meta_yaz(job_id, kayitlar)
    return {"job_id": job_id.lower(), "tip": tip, "tip_adi": TIPLER[tip], "yuklenen": yeni, "toplam_belge": len(kayitlar),
            "dizin": f"data/belgeler/{job_id.lower()}/", "yerel": True}


def listele(job_id: str) -> dict[str, Any]:
    kayitlar = _meta_oku(job_id)
    tipler = {t: {"ad": ad, "belgeler": [k for k in kayitlar if k.get("tip") == t]} for t, ad in TIPLER.items()}
    return {"job_id": job_id.lower(), "toplam": len(kayitlar), "tipler": tipler, "referans": referans_degerler(kayitlar),
            "dizin": f"data/belgeler/{job_id.lower()}/", "yerel": True}


def var_mi(job_id: str) -> bool:
    try:
        return _meta_yol(job_id).exists()
    except BelgeHatasi:
        return False


def referans_degerler(kayitlar: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for k in kayitlar:
        for alan, v in (k.get("degerler") or {}).items():
            if alan in ALANLAR:
                out.append({"alan": alan, "ad": ALANLAR[alan]["ad"], "deger": v, "tip": k.get("tip"),
                            "tip_adi": k.get("tip_adi"), "dosya": k.get("dosya_adi"),
                            "kaynak": (k.get("deger_kaynagi") or {}).get(alan, "belge_metni")})
    return out


# ----------------------------------------------------------------- denetim entegrasyonu
def _bariz_fark(alan: str, belge: float, olcu: float) -> bool:
    tanim = ALANLAR[alan]
    if tanim.get("tam"):
        return int(round(belge)) != int(round(olcu))
    esik = max(TOLERANS_ORAN * max(abs(olcu), abs(belge)), tanim.get("min_fark", 0.0))
    return abs(belge - olcu) > esik


def _fmt(v: float) -> str:
    return f"{v:.0f}" if float(v).is_integer() else f"{v:.2f}"


def denetime_uygula(sonuc: dict[str, Any], job_id: str) -> dict[str, Any]:
    """Belge yoksa sonucu DEĞİŞTİRMEDEN döndürür. Varsa referans özeti ekler, bariz uyuşmazlıkta kuralı MANUEL yapar."""
    if not var_mi(job_id):
        return sonuc
    kayitlar = _meta_oku(job_id)
    if not kayitlar:
        return sonuc
    form = sonuc.get("form") or {}
    hesap = sonuc.get("hesap_ozeti") or {}
    referans = referans_degerler(kayitlar)
    uyusmazliklar: list[dict[str, Any]] = []
    kural_notlari: dict[str, list[str]] = {}
    for r in referans:
        tanim = ALANLAR[r["alan"]]
        karsi, karsi_ad = None, None
        if tanim.get("dxf") and hesap.get(tanim["dxf"]) is not None:
            karsi, karsi_ad = float(hesap[tanim["dxf"]]), "DXF ölçümü"
        elif tanim.get("form") and form.get(tanim["form"]) is not None:
            karsi, karsi_ad = float(form[tanim["form"]]), "DXF denetiminde kullanılan beyan değeri"
        if karsi is None:
            continue
        if _bariz_fark(r["alan"], float(r["deger"]), karsi):
            u = {**r, "karsilastirilan": karsi, "karsilastirilan_ad": karsi_ad, "kurallar": tanim["kurallar"]}
            uyusmazliklar.append(u)
            metin = (f"{tanim['ad']}: belge ({r['tip_adi']}, {r['dosya']}) {_fmt(float(r['deger']))} ≠ "
                     f"{karsi_ad} {_fmt(karsi)}")
            for kod in tanim["kurallar"]:
                kural_notlari.setdefault(kod, []).append(metin)
    for s in sonuc.get("sonuclar", []):
        notlar = kural_notlari.get(s.get("kural"))
        if not notlar:
            continue
        ek = f"{UYUSMAZLIK_NOTU}: " + "; ".join(dict.fromkeys(notlar)) + "."
        if s["sonuc"] != config.SONUC_MANUEL:
            ek += f" (Hesaplanan ön sonuç: {s['sonuc']})"
        s["sonuc"] = config.SONUC_MANUEL
        s["not"] = (s["not"] + " | " if s.get("not") else "") + ek
    if kural_notlari:
        sl = sonuc.get("sonuclar", [])
        sonuc["ozet"] = {k: sum(1 for s in sl if s["sonuc"] == k) for k in config.SONUCLAR}
        sonuc["manuel_liste"] = [s for s in sl if s["sonuc"] == config.SONUC_MANUEL]
        otomatik = sum(1 for s in sl if s["sonuc"] in (config.SONUC_UYGUN, config.SONUC_HATA))
        sonuc["kapsam_orani"] = round(100.0 * otomatik / len(sl), 1) if sl else 0.0
        sonuc.setdefault("belirsiz", []).extend(f"{UYUSMAZLIK_NOTU} ({', '.join(u['kurallar'])}): {u['ad']} belge "
                                                f"{_fmt(float(u['deger']))} / {u['karsilastirilan_ad']} {_fmt(u['karsilastirilan'])}"
                                                for u in uyusmazliklar)
    sonuc["belgeler"] = {
        "toplam": len(kayitlar),
        "tipler": {t: sum(1 for k in kayitlar if k.get("tip") == t) for t in TIPLER},
        "dosyalar": [{"tip_adi": k.get("tip_adi"), "dosya": k.get("dosya_adi"), "cikarim_notu": k.get("cikarim_notu")} for k in kayitlar],
        "referans_degerler": referans,
        "uyusmazliklar": uyusmazliklar,
        "etkilenen_kurallar": sorted(kural_notlari),
        "not": "Belgeler yalnızca yerel diskte referans olarak kullanıldı.",
    }
    return sonuc


# ----------------------------------------------------------------- "Oku ve Forma Aktar"
# Alan bazında belge önceliği (aynı alan birden fazla belgede varsa): parsel alanında tapu, diğerlerinde imar durumu.
_ONCELIK = {
    "parsel_alani_m2": ["tapu", "imar_durumu", "plankote", "lihkap"],
}
_VARSAYILAN_ONCELIK = ["imar_durumu", "lihkap", "plankote", "tapu"]


def form_onerisi(kayitlar: list[dict[str, Any]]) -> dict[str, Any]:
    """Okunan belge değerlerini İmar Durumu Formu alanlarına eşler (emin olunanlar), belirsizleri ayrıca listeler."""
    adaylar: dict[str, list[dict[str, Any]]] = {}
    belirsiz: list[dict[str, Any]] = []
    nizam = None
    for k in kayitlar:
        ok = k.get("okuma") or {}
        if ok.get("nizam") and not nizam:
            nizam = {"deger": ok["nizam"], "kaynak_dosya": k.get("dosya_adi"), "tip": k.get("tip"),
                     "kaynak_yontem": ok.get("yontem"),
                     "uyari": ocr_okuyucu.OCR_UYARI if ok.get("yontem") == "ocr" else ocr_okuyucu.PDF_UYARI}
        for a in ok.get("alanlar") or []:
            if a.get("belirsiz") or a.get("deger") is None:
                belirsiz.append({**a, "tip": k.get("tip"), "tip_adi": k.get("tip_adi")})
            else:
                adaylar.setdefault(a["alan"], []).append({**a, "tip": k.get("tip"), "tip_adi": k.get("tip_adi")})
        for alan, v in (k.get("kullanici_degerleri") or {}).items():
            if alan in ocr_okuyucu.ALAN_TANIM:
                t = ocr_okuyucu.ALAN_TANIM[alan]
                adaylar.setdefault(alan, []).append({"alan": alan, "ad": t["ad"], "form_alani": t["form"], "deger": v,
                                                     "birim": t["birim"], "kaynak_yontem": "kullanici",
                                                     "kaynak_dosya": k.get("dosya_adi"), "tip": k.get("tip"),
                                                     "tip_adi": k.get("tip_adi"), "uyari": "Yüklemede elle girildi",
                                                     "ocr_ile_bulundu": False})
    alanlar: dict[str, Any] = {}
    yontem_sira = {"kullanici": 0, "pdf_metin": 1, "ocr": 2}
    for alan, liste in adaylar.items():
        sira = _ONCELIK.get(alan, _VARSAYILAN_ONCELIK)
        liste = sorted(liste, key=lambda a: (sira.index(a["tip"]) if a.get("tip") in sira else 9,
                                             yontem_sira.get(a.get("kaynak_yontem"), 3), -(a.get("guven") or 0)))
        secilen = dict(liste[0])
        farkli = sorted({float(a["deger"]) for a in liste} - {float(secilen["deger"])})
        if farkli:
            secilen["celiski"] = "Diğer belgelerde farklı değer: " + ", ".join(_fmt(x) for x in farkli)
        deger = secilen["deger"]
        if ocr_okuyucu.ALAN_TANIM[alan].get("tam"):
            deger = int(round(float(deger)))
        secilen["deger"] = deger
        alanlar[secilen["form_alani"]] = secilen
    bulunan_formlar = {a["form_alani"] for a in alanlar.values()}
    belirsiz = [b for b in belirsiz if b.get("form_alani") not in bulunan_formlar]
    if nizam:
        alanlar["nizam"] = {"alan": "nizam", "ad": "Yapı Nizamı", "form_alani": "nizam", "birim": "", **nizam,
                            "ocr_ile_bulundu": nizam["kaynak_yontem"] == "ocr"}
    return {"alanlar": alanlar, "belirsiz": belirsiz, "uyari": ocr_okuyucu.OCR_UYARI}


def oku(job_id: str, tip: str | None = None, yeniden: bool = True) -> dict[str, Any]:
    """Yüklü belgeleri (veya yalnızca seçili tipi) yerel olarak tekrar okur, metadata'yı günceller, form önerisi döndürür."""
    if tip:
        tip = tip_dogrula(tip)
    kayitlar = _meta_oku(job_id)
    if not kayitlar:
        raise BelgeHatasi("Bu iş için yüklenmiş belge yok. Önce belge yükleyin.", 404)
    dizin = _job_dizin(job_id)
    okunan: list[dict[str, Any]] = []
    for k in kayitlar:
        if tip and k.get("tip") != tip:
            continue
        if yeniden or not k.get("okuma"):
            yol = (dizin / k["kayit_adi"]).resolve()
            if dizin not in yol.parents or not yol.exists():
                k["cikarim_notu"] = "Dosya diskte bulunamadı; okunamadı."
                continue
            cikan, cik_not, okuma = oku_detay(yol, uzanti(k.get("dosya_adi")), k.get("dosya_adi"))
            elle = k.get("kullanici_degerleri") or {a: v for a, v in (k.get("degerler") or {}).items()
                                                      if (k.get("deger_kaynagi") or {}).get(a) == "kullanici"}
            k["degerler"] = {**cikan, **elle}
            k["deger_kaynagi"] = {a: ("kullanici" if a in elle else _kaynak_etiketi(okuma.get("yontem"))) for a in k["degerler"]}
            k["kullanici_degerleri"] = elle
            k["cikarim_notu"] = cik_not
            k["okuma"] = _okuma_ozeti(okuma)
        okunan.append(k)
    with _lock:
        guncel = {k["id"]: k for k in kayitlar}
        mevcut = _meta_oku(job_id)
        _meta_yaz(job_id, [guncel.get(m.get("id"), m) for m in mevcut])
    oneri = form_onerisi(okunan)
    return {"job_id": job_id.lower(), "tip": tip, "okunan_belge": len(okunan),
            "belgeler": [{"id": k["id"], "tip": k.get("tip"), "tip_adi": k.get("tip_adi"), "dosya_adi": k.get("dosya_adi"),
                          "yontem": (k.get("okuma") or {}).get("yontem"), "not": k.get("cikarim_notu"),
                          "alanlar": (k.get("okuma") or {}).get("alanlar", []),
                          "sure_sn": (k.get("okuma") or {}).get("sure_sn")} for k in okunan],
            "form_onerisi": oneri["alanlar"], "belirsiz": oneri["belirsiz"], "uyari": oneri["uyari"],
            "motor": ocr_okuyucu.motor_durumu(), "yerel": True}


def belge_sil(job_id: str, tip: str, dosya_id: str) -> bool:
    """Belirtilen belgeyi diskten ve belgeler.json kaydından güvenli biçimde siler."""
    tip = tip_dogrula(tip)
    dizin = _job_dizin(job_id)
    with _lock:
        kayitlar = _meta_oku(job_id)
        hedef = None
        yeni: list[dict[str, Any]] = []
        for b in kayitlar:
            if b.get("id") == dosya_id and b.get("tip") == tip:
                hedef = b
            else:
                yeni.append(b)
        if not hedef:
            return False
        kayit_adi = hedef.get("kayit_adi") or hedef.get("dosya_adi") or dosya_id
        dosya_yolu = dizin / kayit_adi
        # Path traversal koruması: silinecek dosya mutlaka bu işin belge klasöründe olmalı.
        if not dosya_yolu.resolve().is_relative_to(_job_dizin(job_id).resolve()):
            raise BelgeHatasi("Geçersiz belge yolu: dosya bu işin belge klasörü dışında; silme reddedildi.", 400)
        if dosya_yolu.is_file():
            dosya_yolu.unlink(missing_ok=True)
        _meta_yaz(job_id, yeni)
        return True

