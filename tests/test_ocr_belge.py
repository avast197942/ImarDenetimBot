"""Belge okuma (PDF doğrudan metin + yerel Tesseract OCR tur+eng) testleri."""
from __future__ import annotations

import io
import threading

import pytest
from fpdf import FPDF
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from app import belgeler, config, ocr_okuyucu
from tests.conftest import FORM, ROOT

SATIRLAR = ["İMAR DURUMU BELGESİ", "Parsel Alanı: 650,50 m²", "TAKS: 0,30", "Emsal: 1,50", "Ön Bahçe: 5,00 m",
            "Yan Bahçe: 3,00 m", "Arka Bahçe: 4,00 m", "Kat Adedi: 5 kat", "Yapı Nizamı: Ayrık"]
BEKLENEN = {"parsel_alani_m2": 650.5, "taks": 0.3, "emsal": 1.5, "on_bahce_m": 5.0, "yan_bahce_m": 3.0,
            "arka_bahce_m": 4.0, "kat_adedi": 5.0}
OCR_VAR = ocr_okuyucu.motor_durumu(yenile=True).get("ocr_hazir")
ocr_gerekli = pytest.mark.skipif(not OCR_VAR, reason="Yerel Tesseract (tur+eng) yok")


@pytest.fixture()
def belge_dir(ortam, monkeypatch):
    d = ortam / "data" / "belgeler"
    monkeypatch.setattr(config, "BELGE_DIR", d)
    return d


@pytest.fixture()
def bclient(client, belge_dir):
    return client


def metin_pdf(satirlar=SATIRLAR) -> bytes:
    from app.report_pdf import font_sec
    pdf = FPDF()
    pdf.add_page()
    pdf.add_font("T", "", font_sec()["regular"])
    pdf.set_font("T", size=13)
    for s in satirlar:
        pdf.cell(0, 10, s, new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


def belge_gorseli(satirlar=SATIRLAR, gurultu: bool = True) -> Image.Image:
    """Taranmış belgeyi taklit eden görsel: Türkçe metin, hafif bulanıklık + gri zemin."""
    from app.report_pdf import font_sec
    img = Image.new("RGB", (1700, 1300), (236, 233, 226))
    d = ImageDraw.Draw(img)
    f = ImageFont.truetype(font_sec()["regular"], 44)
    for i, s in enumerate(satirlar):
        d.text((90, 70 + i * 128), s, fill=(35, 35, 40), font=f)
    if gurultu:
        img = img.filter(ImageFilter.GaussianBlur(0.8))
    return img


def img_bytes(img: Image.Image, fmt: str) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


def taranmis_pdf() -> bytes:
    """Metin katmanı OLMAYAN (yalnızca görüntü) PDF."""
    buf = io.BytesIO()
    belge_gorseli().save(buf, format="PDF", resolution=200.0)
    return buf.getvalue()


def _job(c):
    return c.post("/imar-durumu", json=FORM).json()["job_id"]


# ------------------------------------------------------------------ 1) PDF doğrudan metin
def test_metin_pdf_dogrudan_okunur_ocr_calismaz(tmp_path, monkeypatch):
    p = tmp_path / "imar.pdf"
    p.write_bytes(metin_pdf())
    monkeypatch.setattr(ocr_okuyucu, "_ocr_belge", lambda *a, **k: pytest.fail("metin yeterliyken OCR'a girildi"))
    r = ocr_okuyucu.belge_oku(p, ".pdf", "imar.pdf")
    assert r["yontem"] == "pdf_metin"
    assert r["degerler"] == BEKLENEN
    assert r["nizam"] == "ayrik"
    assert all(a["uyari"] == ocr_okuyucu.PDF_UYARI and a["kaynak_dosya"] == "imar.pdf" for a in r["alanlar"])


def test_pdf_okuyucu_sirasi_pymupdf():
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as t:
        p = Path(t) / "a.pdf"
        p.write_bytes(metin_pdf())
        metin, okuyucu = ocr_okuyucu.pdf_dogrudan_metin(p)
    assert okuyucu == "pymupdf" and "Parsel Alanı" in metin


# ------------------------------------------------------------------ 2) gerçek OCR (görsel + taranmış PDF)
@ocr_gerekli
@pytest.mark.parametrize("fmt,uz", [("PNG", ".png"), ("JPEG", ".jpg")])
def test_gorsel_gercek_turkce_ocr(tmp_path, fmt, uz):
    p = tmp_path / f"belge{uz}"
    p.write_bytes(img_bytes(belge_gorseli(), fmt))
    r = ocr_okuyucu.belge_oku(p, uz, p.name)
    assert r["yontem"] == "ocr"
    assert r["degerler"] == BEKLENEN, r
    for a in r["alanlar"]:
        assert a["uyari"] == ocr_okuyucu.OCR_UYARI and a["ocr_ile_bulundu"] is True
    birimler = {a["alan"]: a["birim"] for a in r["alanlar"]}
    assert birimler["parsel_alani_m2"] == "m²" and birimler["on_bahce_m"] == "m" and birimler["kat_adedi"] == "kat"
    assert len({d["varyasyon"] for d in r["denemeler"]}) >= 2  # sayfa başına birden fazla deneme


@ocr_gerekli
def test_taranmis_pdf_ocr_ile_okunur(tmp_path):
    p = tmp_path / "taranmis.pdf"
    p.write_bytes(taranmis_pdf())
    r = ocr_okuyucu.belge_oku(p, ".pdf", p.name)
    assert r["yontem"] == "ocr"
    assert r["degerler"] == BEKLENEN, r
    assert "taranmış" in r["not"]


# ------------------------------------------------------------------ 3) alan eşleme + belirsizler boş kalır
def test_alan_esleme_birim_ve_varyasyonlar():
    e = ocr_okuyucu.alanlari_esle("Tapu Yüzölçümü: 1.250 m2\nKAKS (Emsal) = 1,20\nMaksimum Kat: 4\n"
                                   "Ön Bahçe Mesafesi: 5 m\nYol Genişliği: 12,5 m\nYapı Nizamı: Bitişik")
    b = e["bulunan"]
    assert b["parsel_alani_m2"]["deger"] == 1250.0 and b["parsel_alani_m2"]["birim"] == "m²"
    assert b["emsal"]["deger"] == 1.2 and b["kat_adedi"]["deger"] == 4.0 and b["on_bahce_m"]["birim"] == "m"
    assert b["yol_genisligi_m"]["deger"] == 12.5 and e["nizam"] == "bitisik"


def test_belirsiz_deger_bos_birakilir():
    e = ocr_okuyucu.alanlari_esle("TAKS: 3,0\nÖn Bahçe: 5 m2\nKat Adedi: 4 kat\nKat Adedi: 6 kat\nEmsal: 1,50")
    assert set(e["bulunan"]) == {"emsal"}
    assert {"taks", "on_bahce_m", "kat_adedi"} <= set(e["belirsiz"])
    # düşük OCR güveni -> boş
    e2 = ocr_okuyucu.alanlari_esle("TAKS: 0,30", [(0, 11, 30.0)])
    assert "taks" not in e2["bulunan"] and "güveni düşük" in e2["belirsiz"]["taks"]["neden"]


def test_ocr_denemeleri_celisirse_bos():
    def den(v, g):
        return {"sayfa": 1, "varyasyon": "x", "guven": g, "esleme": {"bulunan": {"taks": {"deger": v, "ham": str(v), "birim": "",
                "metin": "TAKS", "guven": g, "neden": None}}, "belirsiz": {}, "nizam": None}}
    assert "taks" in ocr_okuyucu._oyla([den(0.3, 90), den(0.8, 90)])["belirsiz"]
    assert ocr_okuyucu._oyla([den(0.3, 90), den(0.3, 80), den(0.8, 95)])["bulunan"]["taks"]["deger"] == 0.3


# ------------------------------------------------------------------ 4) tek belge kilidi + gc
def test_tek_belge_kilidi_ve_gc(tmp_path, monkeypatch):
    p = tmp_path / "imar.pdf"
    p.write_bytes(metin_pdf())
    aktif, en_fazla, gc_sayisi = [0], [0], [0]
    kilit = threading.Lock()
    asil = ocr_okuyucu.pdf_dogrudan_metin

    def izle(yol):
        with kilit:
            aktif[0] += 1
            en_fazla[0] = max(en_fazla[0], aktif[0])
        import time
        time.sleep(0.15)
        try:
            return asil(yol)
        finally:
            with kilit:
                aktif[0] -= 1
    monkeypatch.setattr(ocr_okuyucu, "pdf_dogrudan_metin", izle)
    import gc as _gc
    gercek = _gc.collect
    monkeypatch.setattr(ocr_okuyucu.gc, "collect", lambda *a: (gc_sayisi.__setitem__(0, gc_sayisi[0] + 1), gercek())[1])
    th = [threading.Thread(target=ocr_okuyucu.belge_oku, args=(p, ".pdf")) for _ in range(3)]
    [t.start() for t in th]
    [t.join() for t in th]
    assert en_fazla[0] == 1 and gc_sayisi[0] >= 3
    assert isinstance(ocr_okuyucu.OKUMA_KILIDI, type(threading.Lock()))


# ------------------------------------------------------------------ 5) uç noktalar + arayüz
def test_yuklemede_otomatik_okuma_ve_oku_endpoint(bclient):
    job = _job(bclient)
    r = bclient.post(f"/belge/{job}/imar_durumu", files=[("files", ("imar.pdf", metin_pdf(), "application/pdf"))])
    assert r.status_code == 200
    y = r.json()["yuklenen"][0]
    assert y["degerler"] == BEKLENEN and y["okuma"]["yontem"] == "pdf_metin"
    assert set(y["deger_kaynagi"].values()) == {"belge_metni"}
    o = bclient.post(f"/belge/{job}/oku")
    assert o.status_code == 200, o.text
    j = o.json()
    f = j["form_onerisi"]
    assert f["parsel_alani_m2"]["deger"] == 650.5 and f["parsel_alani_m2"]["birim"] == "m²"
    assert f["plan_kat_adedi"]["deger"] == 5 and f["taks"]["deger"] == 0.3 and f["emsal"]["deger"] == 1.5
    assert f["nizam"]["deger"] == "ayrik"
    assert f["taks"]["kaynak_dosya"] == "imar.pdf" and f["taks"]["kaynak_yontem"] == "pdf_metin"
    assert j["yerel"] is True and j["okunan_belge"] == 1
    # seçili tip + yeniden okumadan
    assert bclient.post(f"/belge/{job}/oku?tip=tapu&yeniden=false").json()["okunan_belge"] == 0
    assert bclient.post(f"/belge/{job}/oku?tip=xyz").status_code == 400


@ocr_gerekli
def test_oku_endpoint_gercek_ocr_gorsel(bclient):
    job = bclient.post("/is/yeni").json()["job_id"]  # formdan önce belge yüklenebilir
    r = bclient.post(f"/belge/{job}/imar_durumu", files=[("files", ("imar.png", img_bytes(belge_gorseli(), "PNG"), "image/png"))])
    assert r.status_code == 200
    assert r.json()["yuklenen"][0]["okuma"]["yontem"] == "ocr"
    assert set(r.json()["yuklenen"][0]["deger_kaynagi"].values()) == {"ocr"}
    j = bclient.post(f"/belge/{job}/oku").json()
    f = j["form_onerisi"]
    assert {k: v["deger"] for k, v in f.items() if k != "nizam"} == {
        "parsel_alani_m2": 650.5, "taks": 0.3, "emsal": 1.5, "on_bahce_m": 5.0, "yan_bahce_m": 3.0, "arka_bahce_m": 4.0,
        "plan_kat_adedi": 5}
    assert all(v["uyari"] == "OCR ile bulundu, kontrol edin" for v in f.values())
    # iş sonra formla tamamlanabilir (mevcut akış)
    assert bclient.post("/imar-durumu", json={**FORM, "job_id": job}).status_code == 200


def test_oku_belgesiz_404_ve_tapu_onceligi(bclient):
    job = _job(bclient)
    assert bclient.post(f"/belge/{job}/oku").status_code == 404
    bclient.post(f"/belge/{job}/imar_durumu", files=[("files", ("imar.pdf", metin_pdf(), "application/pdf"))])
    bclient.post(f"/belge/{job}/tapu", files=[("files", ("tapu.pdf", metin_pdf(["TAPU SENEDİ", "Yüzölçümü: 640,00 m²",
                                                                                   "Malik: Deneme Kişi, Konya Selçuklu"]),
                                                          "application/pdf"))])
    f = bclient.post(f"/belge/{job}/oku").json()["form_onerisi"]
    assert f["parsel_alani_m2"]["deger"] == 640.0 and f["parsel_alani_m2"]["tip"] == "tapu"
    assert "650.50" in f["parsel_alani_m2"]["celiski"]


def test_health_ocr_ve_arayuz(bclient):
    h = bclient.get("/health").json()
    assert h["surum"] == config.VERSION and "ocr" in h and h["ocr"]["dis_servis"] is False
    if OCR_VAR:
        assert h["ocr"]["tur_eng"] is True
    html = bclient.get("/").text
    assert "Oku ve Forma Aktar" in html and "okuVeAktar" in html and "OCR ile bulundu, kontrol edin" in html
    for s in ("İmar Durumu Belgesi", "Plankote", "Tapu Bilgileri", "LİHKAP", "DXF İndir (Görsel)"):
        assert s in html


def test_okuma_hatasi_yuklemeyi_durdurmaz(bclient, monkeypatch):
    def patla(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(ocr_okuyucu, "pdf_dogrudan_metin", patla)
    job = _job(bclient)
    r = bclient.post(f"/belge/{job}/imar_durumu", files=[("files", ("imar.pdf", metin_pdf(), "application/pdf"))])
    assert r.status_code == 200 and r.json()["yuklenen"][0]["okuma"]["yontem"] == "hata"
