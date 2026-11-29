"""Yerel belge okuma modülü (PDF metin + OCR). Hiçbir belge dışarı gönderilmez; tüm işlem bu bilgisayarda yapılır.

Akış:
1. PDF  -> önce doğrudan metin çıkarımı: pymupdf -> pdfplumber -> mevcut yerleşik okuyucu (belgeler.pdf_metni).
           Metin yeterliyse (anlamlı uzunluk + harf/rakam yoğunluğu + en az bir tanınan alan) OCR'a hiç girilmez
           (yöntem: "pdf_metin").
2. Taranmış PDF / görsel (JPG, JPEG, PNG, WEBP, TIFF) -> sayfa sayfa görüntü (PDF: pymupdf, ~250 DPI, piksel üst sınırlı),
           iyileştirme (gri ton, kontrast germe, medyan filtre, keskinleştirme) ve yerel Tesseract (tur+eng) ile
           sayfa başına birden fazla deneme (iyileştirilmiş gri, Otsu eşiği, sabit düşük/yüksek eşik). Alan bazında
           çoğunluk oyu + Tesseract güven puanı ile seçim yapılır (yöntem: "ocr").
3. Alan eşleme: anahtar kelime + sayı + birim (m², m, kat). Aralık dışı, birimi uyumsuz, düşük güvenli veya denemeler
           arasında çelişkili değerler TAHMİN EDİLMEZ, boş (None) bırakılır ve "belirsiz" olarak raporlanır.
4. Bellek (8 GB): aynı anda yalnızca 1 belge işlenir (OKUMA_KILIDI); her sayfa/belge sonrası nesneler kapatılır, gc.collect().
"""
from __future__ import annotations

import gc
import os
import re
import shutil
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any

from . import config

OCR_UYARI = "OCR ile bulundu, kontrol edin"
PDF_UYARI = "PDF metninden okundu, kontrol edin"
BELIRSIZ_UYARI = "Emin olunamadı, boş bırakıldı – belgeden kontrol edin"
DILLER = "tur+eng"
PDF_DPI = 250
MAX_PIKSEL = 20_000_000        # sayfa başına üst sınır (~20 MP gri ton ≈ 20 MB)
MIN_KENAR = 1400               # küçük görseller OCR için büyütülür
MAX_OCR_SAYFA = 15
MAX_METIN_SAYFA = 50
TESS_TIMEOUT = 120             # sn / deneme
MIN_GUVEN = 55.0               # Tesseract satır güveni (0-100) bunun altındaysa değer boş bırakılır

OKUMA_KILIDI = threading.Lock()  # 8 GB RAM: aynı anda yalnızca 1 belge
_motor_cache: dict[str, Any] | None = None
_motor_lock = threading.Lock()

# ------------------------------------------------------------------ alan tanımları
# form: İmar Durumu Formu'ndaki input id'si ; birim: beklenen birim ailesi
ALAN_TANIM: dict[str, dict[str, Any]] = {
    "parsel_alani_m2": {"ad": "Parsel Alanı", "form": "parsel_alani_m2", "birim": "m²", "aralik": (1.0, 10_000_000.0)},
    "taks": {"ad": "TAKS", "form": "taks", "birim": "", "aralik": (0.01, 1.0)},
    "emsal": {"ad": "Emsal (KAKS)", "form": "emsal", "birim": "", "aralik": (0.01, 20.0)},
    "on_bahce_m": {"ad": "Ön Bahçe", "form": "on_bahce_m", "birim": "m", "aralik": (0.0, 100.0)},
    "yan_bahce_m": {"ad": "Yan Bahçe", "form": "yan_bahce_m", "birim": "m", "aralik": (0.0, 100.0)},
    "arka_bahce_m": {"ad": "Arka Bahçe", "form": "arka_bahce_m", "birim": "m", "aralik": (0.0, 100.0)},
    "kat_adedi": {"ad": "Kat Adedi", "form": "plan_kat_adedi", "birim": "kat", "aralik": (1, 60), "tam": True},
    "yol_genisligi_m": {"ad": "Yol Genişliği", "form": "yol_genisligi_m", "birim": "m", "aralik": (1.0, 200.0)},
}
NIZAM_FORM = {"ayrik": "ayrik", "bitisik": "bitisik", "blok": "blok_basi", "blok basi": "blok_basi"}

_SAYI = r"(\d{1,3}(?:\.\d{3})+(?:,\d{1,3})?|\d+(?:[.,]\d{1,3})?)"
_AYRAC = r"(?:\s*\(\s*(?:m\s*2|m2|m|metrekare|mt|kat|emsal|kaks|taks|max\.?|maks\.?|maksimum)\s*\))?[\s:=;|_\-.…]{0,40}?"
_BIRIM = r"\s*(m\s*2\b|m2\b|m\s*[?*'\x22^]|mz\b|metrekare|mt\b|metre\b|m\b|kat\b(?!\s*(?:adedi|adet|say|alan))|k\b)?"
_ANAHTAR: dict[str, str] = {
    # Konya İmar Durumu / Tapu / Plankote / LİHKAP belgelerinde görülen etiketler (normalize: küçük harf, Türkçe karakter yok)
    "parsel_alani_m2": (r"(?:parsel\s*alan[ıi1l]?|parselin\s*alan[ıi1l]?|parsel\s*yuz\s*olcumu|yuz\s*olcum(?:u|leri)?|yuzolcum(?:u)?"
                        r"|tapu\s*alan[ıi1l]?|tapudaki\s*alan[ıi1l]?|parsel\s*buyuklugu|^[ \t]*alan[ıi1l]?(?=\s*\(\s*m\s*2))"),
    "taks": r"(?:\bt\.?\s?a\.?\s?k\.?\s?s\b|taban\s*alan[ıi]?\s*kat\s*say[ıi1]s[ıi1])",
    "emsal": (r"(?:\bemsal\b(?!\s*(?:alan|harici|disi|hesab))|\bk\.?\s?a\.?\s?k\.?\s?s\b|kat\s*alan[ıi]?\s*kat\s*say[ıi1]s[ıi1]"
              r"|(?<![a-z0-9.])e(?=\s*[:=]\s*\d))"),
    "on_bahce_m": (r"(?:\bon\s*bahce(?:\s*mesafesi)?|\bon\s*cephe\s*bahce(?:si)?|\bon\s*cekme(?:\s*mesafesi)?"
                   r"|\byol(?:a|dan)\s*cekme(?:\s*mesafesi)?)"),
    "yan_bahce_m": r"(?:\byan\s*bahce(?:\s*mesafesi)?|\byan\s*cekme(?:\s*mesafesi)?|\bkomsu(?:ya)?\s*cekme(?:\s*mesafesi)?)",
    "arka_bahce_m": r"(?:\barka\s*bahce(?:\s*mesafesi)?|\barka\s*cekme(?:\s*mesafesi)?)",
    "kat_adedi": (r"(?:kat\s*adedi|kat\s*adet|kat\s*say[ıi1]s[ıi1]|maksimum\s*kat(?:\s*(?:adedi|sayisi))?|maks\.?\s*kat(?:\s*(?:adedi|sayisi))?"
                  r"|max\.?\s*kat(?:\s*(?:adedi|sayisi))?|en\s*fazla\s*kat(?:\s*(?:adedi|sayisi))?|blok\s*kat(?:\s*(?:adedi|sayisi))?"
                  r"|yapi\s*kat\s*adedi|bina\s*kat\s*adedi|izin\s*verilen\s*kat(?:\s*(?:adedi|sayisi))?)"),
    "yol_genisligi_m": (r"(?:yol\s*genisli(?:gi|k)|cephe\s*aldigi\s*yol(?:un)?(?:\s*genisligi)?|yol\s*cephesi(?:\s*genisligi)?"
                        r"|imar\s*yolu(?:\s*genisligi)?)"),
}
_DESEN = {k: re.compile(v + r"(?:\s*\(?\s*(?:m\s*2|m²|m)?\s*\)?)?" + _AYRAC + r"\s*" + _SAYI + _BIRIM, re.M) for k, v in _ANAHTAR.items()}
_ANAHTAR_DESEN = {k: re.compile(v, re.M) for k, v in _ANAHTAR.items()}
_TABLO_SAYI = re.compile(_SAYI + r"\s*(m\s*2\b|m2\b|m\b|kat\b)?")
_NIZAM_DESEN = re.compile(r"(?:yapi\s*nizami|nizam[ıi]?)\s*[:=\-]?\s*(ayrik|bitisik|blok\s*basi|blok)")

_TR = str.maketrans({"İ": "i", "I": "i", "ı": "i", "Ş": "s", "ş": "s", "Ğ": "g", "ğ": "g", "Ü": "u", "ü": "u",
                     "Ö": "o", "ö": "o", "Ç": "c", "ç": "c", "Â": "a", "â": "a", "Î": "i", "î": "i", "Û": "u", "û": "u",
                     "²": "2", "³": "3", "–": "-", "—": "-", "\u00a0": " "})


def normalize_hizali(s: str) -> str:
    """Uzunluğu koruyan normalize (her karakter -> tek karakter); eşleşme konumları orijinal metne geri eşlenebilir."""
    out = []
    for ch in (s or "").translate(_TR):
        c = ch.lower()
        if len(c) != 1:
            c = ch
        if ord(c) > 127:
            d = unicodedata.normalize("NFKD", c).encode("ascii", "ignore").decode("ascii")
            c = d[0] if d else " "
        out.append(c)
    return "".join(out)


def _sayi(s: str, alan: str) -> float | None:
    from .belgeler import sayi_cevir
    return sayi_cevir(s, alan=alan == "parsel_alani_m2")


def _birim_norm(b: str | None) -> str:
    b = re.sub(r"\s", "", (b or "").lower())
    if b in ("m2", "metrekare", "mz") or (len(b) == 2 and b[0] == "m" and b[1] in "?*'\"^"):
        return "m²"
    if b in ("m", "mt", "metre"):
        return "m"
    if b in ("kat", "k"):
        return "kat"
    return ""


def _birim_uyumlu(alan: str, birim: str) -> bool:
    beklenen = ALAN_TANIM[alan]["birim"]
    if not birim:
        return True
    if beklenen == "m²":
        return birim in ("m²", "m")  # OCR üst simgeyi (²) sıklıkla düşürür; alan etiketi m² olduğunu belirler
    if beklenen == "m":
        return birim == "m"
    if beklenen == "kat":
        return birim == "kat"
    return birim not in ("m²", "m", "kat")  # TAKS/Emsal birimsizdir


def _yanlis_kat_eslesmesi(alan: str, n: str, bas: int) -> bool:
    """'Taban/Kat Alanı Kat Sayısı' (TAKS/KAKS) içindeki 'kat sayısı' kat adedi değildir."""
    return alan == "kat_adedi" and re.search(r"alan[ıi1l]?\s*$", n[max(0, bas - 16):bas]) is not None


def _tablo_adaylari(n: str) -> tuple[dict[str, list[dict[str, Any]]], list[tuple[int, int]]]:
    """Tablo yerleşimi: başlık satırında birden fazla etiket (TAKS | KAKS | Kat Adedi ...), değerler bir sonraki satırda aynı
    sırayla. Sayı adedi etiket adedine eşit değilse eşleme YAPILMAZ (tahmin yok). (adaylar, başlık satırı aralıkları) döner."""
    adaylar: dict[str, list[dict[str, Any]]] = {}
    basliklar: list[tuple[int, int]] = []
    satirlar = []
    poz = 0
    for sat in n.split("\n"):
        satirlar.append((poz, sat))
        poz += len(sat) + 1
    for i, (sp, sat) in enumerate(satirlar):
        bulunan = []
        for alan, d in _ANAHTAR_DESEN.items():
            for m in d.finditer(sat):
                if _yanlis_kat_eslesmesi(alan, sat, m.start()):
                    continue
                bulunan.append((m.start(), m.end(), alan))
        bulunan.sort()
        # çakışan (iç içe) eşleşmeleri ele: en uzun olan kalsın
        temiz: list[tuple[int, int, str]] = []
        for b in bulunan:
            if temiz and b[0] < temiz[-1][1]:
                if (b[1] - b[0]) > (temiz[-1][1] - temiz[-1][0]):
                    temiz[-1] = b
                continue
            temiz.append(b)
        if len(temiz) < 2 or len({t[2] for t in temiz}) != len(temiz):
            continue
        if re.search(r"\d", re.sub(r"m\s*2", "", sat[temiz[0][0]:])):  # başlık satırında sayı varsa tablo başlığı değildir
            continue
        # Çok etiketli, sayısız satır = tablo başlığı. Sütun eşlemesi kurulamasa bile bu satırdaki etiketler alt satırdaki
        # sayıları düz desenle "tahmin ederek" almasın diye başlık olarak işaretlenir.
        basliklar.append((sp, sp + len(sat)))
        j = i + 1
        while j < len(satirlar) and not satirlar[j][1].strip():
            j += 1
        if j >= len(satirlar):
            continue
        vp, vsat = satirlar[j]
        sayilar = list(_TABLO_SAYI.finditer(vsat))
        if len(sayilar) != len(temiz):
            continue
        for (_, _, alan), m in zip(temiz, sayilar):
            adaylar.setdefault(alan, []).append({"ham": m.group(1), "birim_ham": m.group(2), "bas": sp + temiz[0][0],
                                                 "son": vp + m.end(), "deger_bas": vp + m.start(1)})
    return adaylar, basliklar


def alanlari_esle(metin: str, satir_guven: list[tuple[int, int, float]] | None = None) -> dict[str, Any]:
    """Metinden alanları (değer + birim + bağlam) çıkarır. Emin olunmayanlar 'belirsiz' listesine düşer, değer verilmez.

    satir_guven: [(baslangic, bitis, guven)] OCR satır güvenleri (metin içi karakter konumlarıyla).
    """
    from .belgeler import _aralikta  # aralık + tamsayı kuralları belgeler.ALANLAR ile ortak
    n = normalize_hizali(metin or "")
    bulunan: dict[str, dict[str, Any]] = {}
    belirsiz: dict[str, dict[str, Any]] = {}
    tablo, basliklar = _tablo_adaylari(n)

    def _baslikta(i: int) -> bool:
        return any(a <= i < b for a, b in basliklar)

    for alan, desen in _DESEN.items():
        adaylar = []
        ham_eslesmeler = []
        for m in desen.finditer(n):
            if _yanlis_kat_eslesmesi(alan, n, m.start()):
                continue
            # tablo başlığındaki etiketin değeri sütun eşlemesinden gelir; düz desen alt satıra kayıp yanlış sütunu almasın
            if _baslikta(m.start()):
                continue
            if m.start(1) > 0 and n[m.start(1) - 1] == "m":  # "(m2)" içindeki 2 sayı değildir
                continue
            ham_eslesmeler.append((m.group(1), m.group(2), m.start(), m.end(), m.start(1)))
        for t in tablo.get(alan, []):
            ham_eslesmeler.append((t["ham"], t["birim_ham"], t["bas"], t["son"], t["deger_bas"]))
        for ham, birim_ham, bas, son, deger_bas in ham_eslesmeler:
            birim = _birim_norm(birim_ham)
            # "m2" birimi parantez içinde anahtarın hemen ardından geldiyse (Parsel Alanı (m²)) yakala
            if not birim and alan == "parsel_alani_m2" and re.search(r"m\s*2", n[bas:deger_bas]):
                birim = "m²"
            if alan == "parsel_alani_m2" and birim == "m":
                birim = "m²"
            v = _sayi(ham, alan)
            g = None
            if satir_guven:
                gl = [c for (a, b, c) in satir_guven if a <= deger_bas < b or (a < son and b > bas)]
                g = round(min(gl), 1) if gl else None
            baglam = re.sub(r"\s+", " ", (metin or "")[bas:son]).strip()
            neden = None
            if v is None:
                neden = "sayı okunamadı"
            elif not _birim_uyumlu(alan, birim):
                neden = f"birim uyumsuz ({birim})"
            elif _aralikta(alan, v) is None:
                neden = "değer olası aralığın dışında"
            elif ALAN_TANIM[alan].get("tam") and not float(v).is_integer():
                neden = "kat adedi tam sayı değil"
            elif g is not None and g < MIN_GUVEN:
                neden = f"OCR güveni düşük (%{g:.0f})"
            adaylar.append({"deger": None if neden else _aralikta(alan, v), "ham": ham, "birim": birim or ALAN_TANIM[alan]["birim"],
                            "metin": baglam[:120], "guven": g, "neden": neden})
        gecerli = [a for a in adaylar if a["neden"] is None]
        if gecerli:
            farkli = {a["deger"] for a in gecerli}
            if len(farkli) > 1:
                belirsiz[alan] = {"neden": "belgede birden fazla farklı değer: " + ", ".join(sorted(a["ham"] for a in gecerli)),
                                  "adaylar": [a["ham"] for a in gecerli], "metin": gecerli[0]["metin"]}
            else:
                bulunan[alan] = gecerli[0]
        elif adaylar:
            a = adaylar[0]
            belirsiz[alan] = {"neden": a["neden"], "adaylar": [x["ham"] for x in adaylar], "metin": a["metin"], "guven": a["guven"]}
    nizam = None
    m = _NIZAM_DESEN.search(n)
    if m:
        nizam = NIZAM_FORM.get(re.sub(r"\s+", " ", m.group(1)))
    return {"bulunan": bulunan, "belirsiz": belirsiz, "nizam": nizam}


# ------------------------------------------------------------------ motor tespiti
def _tesseract_yolu() -> str | None:
    adaylar = [os.environ.get("IMAR_TESSERACT", ""),
               str(Path(config.BASE_DIR) / "tools" / "Tesseract-OCR" / "tesseract.exe"),
               str(Path(config.BASE_DIR) / "tools" / "Tesseract-OCR" / "tesseract"),
               r"C:\Program Files\Tesseract-OCR\tesseract.exe",
               r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
               str(Path(os.environ.get("LOCALAPPDATA", "~")) / "Programs" / "Tesseract-OCR" / "tesseract.exe"),
               shutil.which("tesseract") or ""]
    for a in adaylar:
        if a and Path(a).is_file():
            return a
    return None


def motor_durumu(yenile: bool = False) -> dict[str, Any]:
    """OCR/PDF bileşenlerinin durumu (sürümler, tur+eng). Sonuç önbelleğe alınır."""
    global _motor_cache
    with _motor_lock:
        if _motor_cache is not None and not yenile:
            return _motor_cache
        d: dict[str, Any] = {"pymupdf": None, "pdfplumber": None, "pillow": None, "pytesseract": None,
                             "tesseract": None, "tesseract_yol": None, "diller": [], "tur_eng": False, "ocr_hazir": False,
                             "dis_servis": False}
        try:
            import pymupdf  # type: ignore
            d["pymupdf"] = pymupdf.VersionBind
        except Exception:  # noqa: BLE001
            pass
        try:
            import pdfplumber  # type: ignore
            d["pdfplumber"] = pdfplumber.__version__
        except Exception:  # noqa: BLE001
            pass
        try:
            import PIL
            d["pillow"] = PIL.__version__
        except Exception:  # noqa: BLE001
            pass
        yol = _tesseract_yolu()
        try:
            import pytesseract  # type: ignore
            d["pytesseract"] = getattr(pytesseract, "__version__", "kurulu")
            if yol:
                pytesseract.pytesseract.tesseract_cmd = yol
                td = Path(yol).parent / "tessdata"
                if td.is_dir() and not os.environ.get("TESSDATA_PREFIX"):
                    os.environ["TESSDATA_PREFIX"] = str(td)
                d["tesseract_yol"] = yol
                d["tesseract"] = str(pytesseract.get_tesseract_version())
                d["diller"] = sorted(pytesseract.get_languages(config=""))
                d["tur_eng"] = {"tur", "eng"} <= set(d["diller"])
                d["ocr_hazir"] = d["tur_eng"]
        except Exception as e:  # noqa: BLE001
            d["hata"] = f"{type(e).__name__}: {e}"[:200]
        _motor_cache = d
        return d


# ------------------------------------------------------------------ PDF doğrudan metin
def metin_yeterli(metin: str) -> bool:
    t = re.sub(r"\s+", " ", metin or "").strip()
    if len(t) < 40:
        return False
    anlamli = sum(1 for c in t if c.isalnum())
    harf = sum(1 for c in t if c.isalpha())
    return anlamli / max(1, len(t.replace(" ", ""))) >= 0.6 and harf >= 20


def pdf_dogrudan_metin(yol: Path) -> tuple[str, str]:
    """(metin, kullanilan_okuyucu). pymupdf -> pdfplumber -> yerleşik."""
    try:
        import pymupdf  # type: ignore
        doc = pymupdf.open(str(yol))
        try:
            parcalar = []
            for i, sayfa in enumerate(doc):
                if i >= MAX_METIN_SAYFA:
                    break
                parcalar.append(sayfa.get_text("text") or "")
            metin = "\n".join(parcalar)
        finally:
            doc.close()
        if metin_yeterli(metin):
            return metin, "pymupdf"
    except Exception:  # noqa: BLE001
        metin = ""
    try:
        import pdfplumber  # type: ignore
        with pdfplumber.open(str(yol)) as pdf:
            metin2 = "\n".join((p.extract_text() or "") for p in pdf.pages[:MAX_METIN_SAYFA])
        if metin_yeterli(metin2):
            return metin2, "pdfplumber"
    except Exception:  # noqa: BLE001
        pass
    try:
        from .belgeler import pdf_metni
        metin3 = pdf_metni(yol)
        if metin3.strip():
            return metin3, "yerlesik"
    except Exception:  # noqa: BLE001
        pass
    return metin or "", "pymupdf"


# ------------------------------------------------------------------ görüntü üretimi ve iyileştirme
def _olcekle(img):
    from PIL import Image
    w, h = img.size
    if w * h > MAX_PIKSEL:
        k = (MAX_PIKSEL / float(w * h)) ** 0.5
        img = img.resize((max(1, int(w * k)), max(1, int(h * k))), Image.LANCZOS)
    elif max(w, h) < MIN_KENAR:
        k = min(3.0, MIN_KENAR / float(max(w, h)))
        img = img.resize((int(w * k), int(h * k)), Image.LANCZOS)
    return img


def _sayfa_goruntuleri(yol: Path, uz: str):
    """Sayfa sayfa gri ton PIL görüntüsü üretir (generator: bellekte aynı anda tek sayfa)."""
    from PIL import Image, ImageOps
    if uz == ".pdf":
        import pymupdf  # type: ignore
        doc = pymupdf.open(str(yol))
        try:
            for i, sayfa in enumerate(doc):
                if i >= MAX_OCR_SAYFA:
                    break
                r = sayfa.rect
                zoom = PDF_DPI / 72.0
                px = (r.width * zoom) * (r.height * zoom)
                if px > MAX_PIKSEL:
                    zoom *= (MAX_PIKSEL / px) ** 0.5
                pix = sayfa.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csGRAY, alpha=False)
                img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
                del pix
                yield i + 1, img
                img.close()
                gc.collect()
        finally:
            doc.close()
    else:
        Image.MAX_IMAGE_PIXELS = 200_000_000
        with Image.open(str(yol)) as kaynak:
            n = getattr(kaynak, "n_frames", 1)
            for i in range(min(n, MAX_OCR_SAYFA)):
                if n > 1:
                    kaynak.seek(i)
                    kare = kaynak.copy()
                else:
                    kare = ImageOps.exif_transpose(kaynak)
                if kare.mode in ("RGBA", "LA", "P"):
                    zemin = Image.new("RGB", kare.size, (255, 255, 255))
                    rgba = kare.convert("RGBA")
                    zemin.paste(rgba, mask=rgba.split()[-1])
                    kare = zemin
                    rgba.close()
                img = _olcekle(kare.convert("L"))
                kare.close()
                yield i + 1, img
                img.close()
                gc.collect()


def _otsu(img) -> int:
    hist = img.histogram()[:256]
    toplam = sum(hist)
    if not toplam:
        return 128
    sum_t = sum(i * h for i, h in enumerate(hist))
    sum_b = w_b = 0.0
    en_iyi, esik = -1.0, 128
    for t in range(256):
        w_b += hist[t]
        if w_b == 0:
            continue
        w_f = toplam - w_b
        if w_f == 0:
            break
        sum_b += t * hist[t]
        m_b, m_f = sum_b / w_b, (sum_t - sum_b) / w_f
        ara = w_b * w_f * (m_b - m_f) ** 2
        if ara > en_iyi:
            en_iyi, esik = ara, t
    return int(esik)


def iyilestir(img):
    """Gri ton + kontrast germe + gürültü azaltma (medyan) + hafif keskinleştirme."""
    from PIL import ImageFilter, ImageOps
    g = img if img.mode == "L" else img.convert("L")
    g = ImageOps.autocontrast(g, cutoff=1)
    g = g.filter(ImageFilter.MedianFilter(3))
    g = g.filter(ImageFilter.UnsharpMask(radius=2, percent=120, threshold=3))
    return g


def varyasyonlar(img):
    """(ad, görüntü, psm) denemeleri. İlk ikisi her sayfada; diğerleri sonuç eksikse kullanılır."""
    base = iyilestir(img)
    t = _otsu(base)
    yield "gri_iyilestirilmis", base, 4
    yield f"otsu_esik_{t}", base.point(lambda p, t=t: 255 if p > t else 0), 6
    yield "dusuk_esik_150", base.point(lambda p: 255 if p > 150 else 0), 6
    yield "yuksek_esik_200", base.point(lambda p: 255 if p > 200 else 0), 4


def _ocr_calistir(img, psm: int) -> tuple[str, list[tuple[int, int, float]], float]:
    """Tesseract (tur+eng) -> (metin, satır güven aralıkları, ortalama güven)."""
    import pytesseract  # type: ignore
    d = pytesseract.image_to_data(img, lang=DILLER, config=f"--oem 1 --psm {psm}",
                                  output_type=pytesseract.Output.DICT, timeout=TESS_TIMEOUT)
    satirlar: dict[tuple[int, int, int, int], list[tuple[str, float]]] = {}
    for i, kelime in enumerate(d.get("text", [])):
        kelime = (kelime or "").strip()
        if not kelime:
            continue
        try:
            conf = float(d["conf"][i])
        except (TypeError, ValueError):
            conf = -1.0
        if conf < 0:
            continue
        k = (d["page_num"][i], d["block_num"][i], d["par_num"][i], d["line_num"][i])
        satirlar.setdefault(k, []).append((kelime, conf))
    metin_parca, guven, tum = [], [], []
    poz = 0
    for k in sorted(satirlar):
        sat = " ".join(w for w, _ in satirlar[k])
        c = sum(cf for _, cf in satirlar[k]) / len(satirlar[k])
        guven.append((poz, poz + len(sat) + 1, c))
        tum.extend(cf for _, cf in satirlar[k])
        metin_parca.append(sat)
        poz += len(sat) + 1
    return "\n".join(metin_parca), guven, (sum(tum) / len(tum) if tum else 0.0)


def _oyla(denemeler: list[dict[str, Any]]) -> dict[str, Any]:
    """Denemeler arası alan bazında çoğunluk oyu. Eşit oyda farklı değer -> belirsiz (boş)."""
    bulunan: dict[str, Any] = {}
    belirsiz: dict[str, Any] = {}
    for alan in ALAN_TANIM:
        adaylar = [(d, d["esleme"]["bulunan"][alan]) for d in denemeler if alan in d["esleme"]["bulunan"]]
        if not adaylar:
            b = next((d["esleme"]["belirsiz"][alan] for d in denemeler if alan in d["esleme"]["belirsiz"]), None)
            if b:
                belirsiz[alan] = b
            continue
        oy: dict[float, list] = {}
        for d, a in adaylar:
            oy.setdefault(a["deger"], []).append((d, a))
        sirali = sorted(oy.items(), key=lambda kv: (len(kv[1]), max((a["guven"] or 0) for _, a in kv[1])), reverse=True)
        if len(sirali) > 1 and len(sirali[0][1]) == len(sirali[1][1]):
            belirsiz[alan] = {"neden": "OCR denemeleri farklı değerler verdi: " + ", ".join(str(v) for v, _ in sirali),
                              "adaylar": [str(v) for v, _ in sirali], "metin": sirali[0][1][0][1]["metin"]}
            continue
        deger, liste = sirali[0]
        d0, a0 = max(liste, key=lambda x: x[1]["guven"] or 0)
        bulunan[alan] = {**a0, "oy": len(liste), "deneme_sayisi": len(denemeler), "sayfa": d0["sayfa"],
                         "varyasyon": d0["varyasyon"]}
    nizamlar = [d["esleme"]["nizam"] for d in denemeler if d["esleme"].get("nizam")]
    nizam = max(set(nizamlar), key=nizamlar.count) if nizamlar else None
    return {"bulunan": bulunan, "belirsiz": belirsiz, "nizam": nizam}


def _ocr_belge(yol: Path, uz: str) -> dict[str, Any]:
    motor = motor_durumu()
    if not motor.get("ocr_hazir"):
        return {"yontem": "ocr_yok", "bulunan": {}, "belirsiz": {}, "nizam": None, "sayfa_sayisi": 0, "denemeler": [],
                "not": "Yerel OCR motoru (Tesseract tur+eng) bulunamadı; değerleri elle girin."}
    denemeler: list[dict[str, Any]] = []
    ozet: list[dict[str, Any]] = []
    sayfa_sayisi = 0
    ram_durdu = False
    for sayfa_no, img in _sayfa_goruntuleri(yol, uz):
        sayfa_sayisi = sayfa_no
        sayfa_denemeleri = []
        for j, (ad, v_img, psm) in enumerate(varyasyonlar(img)):
            if j >= 2:
                # ilk iki deneme tüm alanları tutarlı bulduysa ek eşik denemesine gerek yok
                ort = _oyla(sayfa_denemeleri)
                if len(ort["bulunan"]) >= 7 and not ort["belirsiz"]:
                    v_img.close()
                    break
            try:
                metin, sg, ort_g = _ocr_calistir(v_img, psm)
            except RuntimeError as e:  # timeout
                metin, sg, ort_g = "", [], 0.0
                ozet.append({"sayfa": sayfa_no, "varyasyon": ad, "hata": str(e)[:100]})
            finally:
                if j > 0:
                    v_img.close()
            es = alanlari_esle(metin, sg)
            sayfa_denemeleri.append({"sayfa": sayfa_no, "varyasyon": ad, "metin": metin, "guven": ort_g, "esleme": es})
            ozet.append({"sayfa": sayfa_no, "varyasyon": ad, "ortalama_guven": round(ort_g, 1),
                         "bulunan_alan": len(es["bulunan"]), "karakter": len(metin)})
        denemeler.extend(sayfa_denemeleri)
        gc.collect()
        if config.ram_durumu()["asildi"]:
            ram_durdu = True
            break
    sonuc = _oyla(denemeler) if denemeler else {"bulunan": {}, "belirsiz": {}, "nizam": None}
    en_iyi = max(denemeler, key=lambda d: (len(d["esleme"]["bulunan"]), d["guven"]), default=None)
    not_ = f"OCR (Tesseract {DILLER}): {sayfa_sayisi} sayfa, {len(denemeler)} deneme, {len(sonuc['bulunan'])} değer bulundu"
    if sonuc["belirsiz"]:
        not_ += f", {len(sonuc['belirsiz'])} belirsiz değer boş bırakıldı"
    if ram_durdu:
        not_ += "; bellek eşiği aşıldığı için kalan sayfalar okunmadı"
    return {"yontem": "ocr", **sonuc, "sayfa_sayisi": sayfa_sayisi, "denemeler": ozet,
            "metin_ornegi": (en_iyi["metin"][:1500] if en_iyi else ""), "not": not_ + "."}


# ------------------------------------------------------------------ ana giriş
def belge_oku(yol: Path, uz: str, dosya_adi: str | None = None) -> dict[str, Any]:
    """Tek belgeyi okur (kilitli: aynı anda 1 belge). Dönüş: yontem, alanlar (liste), degerler (emin olunanlar), not."""
    bas = time.monotonic()
    yol = Path(yol)
    uz = (uz or yol.suffix).lower()
    with OKUMA_KILIDI:
        try:
            okuyucu = None
            if uz == ".pdf":
                metin, okuyucu = pdf_dogrudan_metin(yol)
                es = alanlari_esle(metin)
                if metin_yeterli(metin) and es["bulunan"]:
                    sonuc = {"yontem": "pdf_metin", **es, "sayfa_sayisi": None, "denemeler": [],
                             "metin_ornegi": metin[:1500],
                             "not": f"PDF metni doğrudan okundu ({okuyucu}); OCR'a gerek kalmadı. {len(es['bulunan'])} değer bulundu."}
                else:
                    sonuc = _ocr_belge(yol, uz)
                    if sonuc["yontem"] == "ocr_yok" and es["bulunan"]:
                        sonuc = {"yontem": "pdf_metin", **es, "sayfa_sayisi": None, "denemeler": [], "metin_ornegi": metin[:1500],
                                 "not": f"PDF metninden ({okuyucu}) {len(es['bulunan'])} değer okundu; yerel OCR motoru yok."}
                    elif not metin_yeterli(metin):
                        sonuc["not"] = "PDF'te yeterli metin katmanı yok (taranmış olabilir). " + sonuc["not"]
            else:
                sonuc = _ocr_belge(yol, uz)
        except Exception as e:  # noqa: BLE001  - okuma hatası yüklemeyi/denetimi durdurmaz
            sonuc = {"yontem": "hata", "bulunan": {}, "belirsiz": {}, "nizam": None, "denemeler": [],
                     "not": f"Belge okunamadı ({type(e).__name__}); değerleri elle girin. OCR/okuma yapılamadı."}
        finally:
            gc.collect()
    yontem = sonuc["yontem"]
    uyari = OCR_UYARI if yontem == "ocr" else PDF_UYARI
    alanlar = []
    for alan, tanim in ALAN_TANIM.items():
        if alan in sonuc["bulunan"]:
            a = sonuc["bulunan"][alan]
            alanlar.append({"alan": alan, "ad": tanim["ad"], "form_alani": tanim["form"], "deger": a["deger"],
                            "birim": a["birim"], "metin": a["metin"], "guven": a.get("guven"), "sayfa": a.get("sayfa"),
                            "kaynak_yontem": yontem, "kaynak_dosya": dosya_adi or yol.name, "uyari": uyari,
                            "ocr_ile_bulundu": yontem == "ocr", "belirsiz": False})
        elif alan in sonuc["belirsiz"]:
            b = sonuc["belirsiz"][alan]
            alanlar.append({"alan": alan, "ad": tanim["ad"], "form_alani": tanim["form"], "deger": None,
                            "birim": tanim["birim"], "metin": b.get("metin"), "guven": b.get("guven"),
                            "adaylar": b.get("adaylar", []), "neden": b.get("neden"), "kaynak_yontem": yontem,
                            "kaynak_dosya": dosya_adi or yol.name, "uyari": BELIRSIZ_UYARI,
                            "ocr_ile_bulundu": yontem == "ocr", "belirsiz": True})
    degerler = {a["alan"]: a["deger"] for a in alanlar if not a["belirsiz"] and a["deger"] is not None}
    return {"yontem": yontem, "alanlar": alanlar, "degerler": degerler, "nizam": sonuc.get("nizam"),
            "sayfa_sayisi": sonuc.get("sayfa_sayisi"), "denemeler": sonuc.get("denemeler", []),
            "metin_ornegi": sonuc.get("metin_ornegi", ""), "not": sonuc["not"],
            "sure_sn": round(time.monotonic() - bas, 2), "yerel": True}
