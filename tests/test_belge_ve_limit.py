"""DXF boyut limiti (20 MB uyarı / 50 MB red) ve belge sekmeleri (İmar Durumu, Plankote, Tapu, LİHKAP) testleri."""
from __future__ import annotations

import io
import json

import pytest
from fpdf import FPDF
from PIL import Image

from app import belgeler, config, rules_store
from tests.conftest import FORM, akis, dxf_bytes

MB = 1024 * 1024
TIPLER = ("imar_durumu", "plankote", "tapu", "lihkap")


@pytest.fixture()
def belge_dir(ortam, monkeypatch):
    d = ortam / "data" / "belgeler"
    monkeypatch.setattr(config, "BELGE_DIR", d)
    return d


@pytest.fixture()
def bclient(client, belge_dir):
    return client


def _onayla_hepsi():
    rules_store.kurallari_onayla([k["kod"] for k in rules_store.taslak()["kurallar"]], mevzuat_teyit=True)


def _sonuc(rapor, kod):
    return next(s for s in rapor["sonuclar"] if s["kural"] == kod)


def pdf_bytes(*satirlar: str) -> bytes:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("helvetica", size=12)
    for s in satirlar:
        pdf.cell(0, 10, s, new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


def img_bytes(fmt: str) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (200, 10, 10)).save(buf, format=fmt)
    return buf.getvalue()


def _job(c):
    return c.post("/imar-durumu", json=FORM).json()["job_id"]


def _buyuk_dxf(hedef_bayt: int) -> bytes:
    """Geçerli sentetik DXF + DXF yorum (999) grupları ile şişirilmiş dosya."""
    temel = dxf_bytes()
    satir = b"999\n" + b"X" * 2040 + b"\n"
    adet = max(0, (hedef_bayt - len(temel)) // len(satir) + 1)
    return satir * adet + temel


# ------------------------------------------------------------------ 1) DXF boyut limiti
def test_limit_sabitleri():
    assert config.DXF_UYARI_MB * MB == 20 * MB
    assert config.DXF_MAX_MB * MB == 50 * MB


def test_dxf_20mb_alti_uyarisiz(bclient):
    job = _job(bclient)
    r = bclient.post("/dxf-incele", data={"job_id": job}, files={"dosya": ("p.dxf", dxf_bytes(), "application/dxf")})
    assert r.status_code == 200, r.text
    assert r.json()["uyarilar"] == [] and r.json()["uyari"] is False


def test_dxf_20_50mb_arasi_uyarili_kabul(bclient, ortam):
    job = _job(bclient)
    veri = _buyuk_dxf(21 * MB)
    assert 20 * MB < len(veri) <= 50 * MB
    r = bclient.post("/dxf-incele", data={"job_id": job}, files={"dosya": ("p.dxf", veri, "application/dxf")})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["uyari"] is True and j["uyarilar"] and "20 MB" in j["uyarilar"][0]
    assert {k["ad"] for k in j["katmanlar"]} >= {"PARSEL", "BINA"}
    assert not any((ortam / "uploads").iterdir())


def test_dxf_50mb_ustu_reddedilir(bclient, ortam):
    job = _job(bclient)
    veri = _buyuk_dxf(50 * MB + 10)
    assert len(veri) > 50 * MB
    r = bclient.post("/dxf-incele", data={"job_id": job}, files={"dosya": ("p.dxf", veri, "application/dxf")})
    assert r.status_code == 413
    assert "50 MB" in r.json()["detail"]
    assert not any((ortam / "uploads").iterdir()), "reddedilen dosya diskte kaldı"


def test_ram_guard_korunuyor(bclient, monkeypatch):
    job = _job(bclient)
    monkeypatch.setattr(config, "RAM_ESIK", 0.0)
    r = bclient.post("/dxf-incele", data={"job_id": job}, files={"dosya": ("p.dxf", dxf_bytes(), "application/dxf")})
    assert r.status_code == 503
    r = bclient.post(f"/belge/{job}/tapu", files=[("files", ("a.png", img_bytes("PNG"), "image/png"))])
    assert r.status_code == 503


# ------------------------------------------------------------------ 2) belge yükleme
@pytest.mark.parametrize("tip", TIPLER)
def test_belge_tipleri_ve_uzantilar(bclient, belge_dir, tip):
    job = _job(bclient)
    dosyalar = [
        ("files", ("belge.pdf", pdf_bytes("Deneme"), "application/pdf")),
        ("files", ("foto.jpg", img_bytes("JPEG"), "image/jpeg")),
        ("files", ("foto2.JPEG", img_bytes("JPEG"), "image/jpeg")),
        ("files", ("plan.png", img_bytes("PNG"), "image/png")),
        ("files", ("plan.webp", img_bytes("WEBP"), "image/webp")),
        ("files", ("tarama.tiff", img_bytes("TIFF"), "image/tiff")),
        ("files", ("tarama2.tif", img_bytes("TIFF"), "image/tiff")),
    ]
    r = bclient.post(f"/belge/{job}/{tip}", files=dosyalar)
    assert r.status_code == 200, r.text
    j = r.json()
    assert len(j["yuklenen"]) == 7 and j["tip"] == tip and j["tip_adi"] == belgeler.TIPLER[tip]
    klasor = belge_dir / job / tip
    assert klasor.is_dir() and len(list(klasor.iterdir())) == 7
    assert (belge_dir / job / "belgeler.json").exists()
    l = bclient.get(f"/belge/{job}").json()
    assert l["toplam"] == 7 and len(l["tipler"][tip]["belgeler"]) == 7
    b = l["tipler"][tip]["belgeler"][0]
    assert {"dosya_adi", "tip", "boyut_bayt", "yukleme_zamani", "degerler"} <= set(b)


def test_tek_file_alani_ve_ek_yukleme(bclient, belge_dir):
    job = _job(bclient)
    assert bclient.post(f"/belge/{job}/lihkap", files={"file": ("a.png", img_bytes("PNG"), "image/png")}).status_code == 200
    assert bclient.post(f"/belge/{job}/lihkap", files=[("files", ("b.png", img_bytes("PNG"), "image/png")),
                                                       ("files", ("c.png", img_bytes("PNG"), "image/png"))]).status_code == 200
    l = bclient.get(f"/belge/{job}").json()
    assert len(l["tipler"]["lihkap"]["belgeler"]) == 3 and l["toplam"] == 3


def test_gecersiz_uzanti_tip_ve_icerik(bclient, belge_dir):
    job = _job(bclient)
    for ad in ("virus.exe", "not.txt", "proje.dxf", "x.docx", "uzantisiz"):
        r = bclient.post(f"/belge/{job}/tapu", files=[("files", (ad, b"%PDF-1.4 abc", "application/octet-stream"))])
        assert r.status_code == 400, ad
    # Biri geçersizse hiçbiri kaydedilmez
    r = bclient.post(f"/belge/{job}/tapu", files=[("files", ("ok.png", img_bytes("PNG"), "image/png")),
                                                  ("files", ("kotu.exe", b"MZ", "application/octet-stream"))])
    assert r.status_code == 400
    assert bclient.get(f"/belge/{job}").json()["toplam"] == 0
    # Geçersiz tip
    assert bclient.post(f"/belge/{job}/ruhsat", files=[("files", ("a.png", img_bytes("PNG"), "image/png"))]).status_code == 400
    # İçerik uzantıyla uyuşmuyor
    assert bclient.post(f"/belge/{job}/tapu", files=[("files", ("sahte.pdf", b"MZ....", "application/pdf"))]).status_code == 400
    # Dosya yok
    assert bclient.post(f"/belge/{job}/tapu").status_code == 400
    # Bilinmeyen / geçersiz iş
    assert bclient.post("/belge/00000000-0000-4000-8000-000000000000/tapu",
                        files=[("files", ("a.png", img_bytes("PNG"), "image/png"))]).status_code == 404
    assert bclient.get("/belge/00000000-0000-4000-8000-000000000000").status_code == 404
    assert bclient.get("/belge/..%2F..%2Fetc").status_code == 404
    assert not list(belge_dir.glob(f"{job}/tapu/*"))


def test_path_traversal_dosya_adi(bclient, belge_dir):
    job = _job(bclient)
    r = bclient.post(f"/belge/{job}/tapu", files=[("files", ("../../../evil.png", img_bytes("PNG"), "image/png"))])
    assert r.status_code == 200
    kayit = r.json()["yuklenen"][0]
    assert ".." not in kayit["kayit_adi"] and "/" not in kayit["dosya_adi"]
    dosyalar = [p for p in (belge_dir / job).rglob("*") if p.is_file()]
    assert all(belge_dir in p.parents for p in dosyalar)
    assert not (belge_dir.parent / "evil.png").exists()


def test_pdf_metin_cikarimi_ve_elle_deger(bclient):
    job = _job(bclient)
    r = bclient.post(f"/belge/{job}/imar_durumu", files=[("files", ("imar.pdf", pdf_bytes(
        "IMAR DURUMU BELGESI", "Parsel Alani: 1.250,50 m2", "Emsal: 1,20", "TAKS: 0.35", "Kat Adedi: 4",
        "On Bahce: 5.00 m", "Yan Bahce Mesafesi: 3,00", "Arka Bahce: 3 m"), "application/pdf"))])
    d = r.json()["yuklenen"][0]["degerler"]
    assert d == {"parsel_alani_m2": 1250.5, "emsal": 1.2, "taks": 0.35, "kat_adedi": 4.0, "on_bahce_m": 5.0,
                 "yan_bahce_m": 3.0, "arka_bahce_m": 3.0}
    r = bclient.post(f"/belge/{job}/tapu", files=[("files", ("tapu.jpg", img_bytes("JPEG"), "image/jpeg"))],
                     data={"parsel_alani_m2": "600,00"})
    y = r.json()["yuklenen"][0]
    assert y["degerler"] == {"parsel_alani_m2": 600.0} and y["deger_kaynagi"]["parsel_alani_m2"] == "kullanici"
    assert "OCR" in y["cikarim_notu"]
    assert bclient.post(f"/belge/{job}/tapu", files=[("files", ("t.png", img_bytes("PNG"), "image/png"))],
                        data={"taks": "7"}).status_code == 400


def test_unicode_turkce_pdf_cikarimi(bclient):
    from app.report_pdf import font_sec
    pdf = FPDF()
    pdf.add_page()
    pdf.add_font("T", "", font_sec()["regular"])
    pdf.set_font("T", size=12)
    for st in ("TAPU SENEDİ", "Yüzölçümü: 612,40 m²", "Ön Bahçe Mesafesi: 5,00 m"):
        pdf.cell(0, 10, st, new_x="LMARGIN", new_y="NEXT")
    job = _job(bclient)
    r = bclient.post(f"/belge/{job}/tapu", files=[("files", ("tapu.pdf", bytes(pdf.output()), "application/pdf"))])
    assert r.json()["yuklenen"][0]["degerler"] == {"parsel_alani_m2": 612.4, "on_bahce_m": 5.0}


def test_turkce_metin_normalizasyonu():
    d = belgeler.degerleri_cikar("PARSEL ALANI : 600,00 m² — EMSAL (KAKS)= 1.50 ; TAKS=0,30 ; ÖN BAHÇE MESAFESİ: 5 m ; YOL GENİŞLİĞİ: 12,5")
    assert d["parsel_alani_m2"] == 600.0 and d["emsal"] == 1.5 and d["taks"] == 0.3
    assert d["on_bahce_m"] == 5.0 and d["yol_genisligi_m"] == 12.5
    assert belgeler.degerleri_cikar("Tapu Yüzölçümü: 1.250 m2")["parsel_alani_m2"] == 1250.0


# ------------------------------------------------------------------ 3) belge–DXF uyuşmazlığı
def test_belgesiz_denetim_degismez(bclient, belge_dir):
    _onayla_hepsi()
    job, _ = akis(bclient)
    rap = bclient.post("/denetle", json={"job_id": job}).json()
    assert "belgeler" not in rap
    for kod in ("K01", "K02", "K04", "K06", "K07", "K08"):
        assert _sonuc(rap, kod)["sonuc"] == "UYGUN", kod
        assert belgeler.UYUSMAZLIK_NOTU not in _sonuc(rap, kod)["not"]
    assert _sonuc(rap, "K15")["sonuc"] == "HATA"
    assert not belge_dir.exists() or not any(belge_dir.iterdir())


def test_uyumlu_belge_sonucu_degistirmez(bclient):
    _onayla_hepsi()
    job, _ = akis(bclient)
    temel = bclient.post("/denetle", json={"job_id": job}).json()
    bclient.post(f"/belge/{job}/tapu", files=[("files", ("tapu.pdf", pdf_bytes("Yuzolcumu: 600,00 m2"), "application/pdf"))])
    bclient.post(f"/belge/{job}/imar_durumu", files=[("files", ("imar.pdf", pdf_bytes("On Bahce: 5 m", "TAKS: 0,35"), "application/pdf"))])
    rap = bclient.post("/denetle", json={"job_id": job}).json()
    assert [s["sonuc"] for s in rap["sonuclar"]] == [s["sonuc"] for s in temel["sonuclar"]]
    assert rap["ozet"] == temel["ozet"] and rap["belgeler"]["toplam"] == 2 and rap["belgeler"]["uyusmazliklar"] == []
    assert len(rap["belgeler"]["referans_degerler"]) == 3


def test_uyusmazlik_manuel_kontrol(bclient, belge_dir):
    _onayla_hepsi()
    job, _ = akis(bclient)
    once = bclient.post("/denetle", json={"job_id": job}).json()
    assert _sonuc(once, "K04")["sonuc"] == "UYGUN" and _sonuc(once, "K06")["sonuc"] == "UYGUN"
    r = bclient.post(f"/belge/{job}/tapu", files=[("files", ("tapu.pdf", pdf_bytes("TAPU", "Yuzolcumu: 750,00 m2"), "application/pdf"))])
    assert r.status_code == 200 and r.json()["denetim_yenilenmeli"] is True
    assert bclient.get(f"/rapor/{job}/pdf").status_code == 400  # eski rapor geçersizleşti
    bclient.post(f"/belge/{job}/imar_durumu", files=[("files", ("imar.png", img_bytes("PNG"), "image/png"))],
                 data={"on_bahce_m": "6,50"})
    rap = bclient.post("/denetle", json={"job_id": job}).json()
    for kod in ("K04", "K05", "K06"):
        s = _sonuc(rap, kod)
        assert s["sonuc"] == "MANUEL KONTROL", kod
        assert "Belge ile DXF uyuşmuyor" in s["not"], kod
    assert "750" in _sonuc(rap, "K04")["not"] and "600" in _sonuc(rap, "K04")["not"]
    assert "Hesaplanan ön sonuç: UYGUN" in _sonuc(rap, "K06")["not"]
    for kod in ("K01", "K02", "K07", "K08"):
        assert _sonuc(rap, kod)["sonuc"] == "UYGUN", kod
    assert rap["belgeler"]["etkilenen_kurallar"] == ["K04", "K05", "K06"]
    assert rap["ozet"]["MANUEL KONTROL"] == sum(1 for s in rap["sonuclar"] if s["sonuc"] == "MANUEL KONTROL")
    assert rap["kapsam_orani"] < once["kapsam_orani"]
    # Raporlar hâlâ üretilir
    for tur in ("pdf", "excel", "dxf"):
        assert bclient.get(f"/rapor/{job}/{tur}").status_code == 200, tur
    meta = json.loads((belge_dir / job / "belgeler.json").read_text(encoding="utf-8"))
    assert len(meta["belgeler"]) == 2


def test_belge_hatasi_denetimi_durdurmaz(bclient, belge_dir, monkeypatch):
    _onayla_hepsi()
    job, _ = akis(bclient)
    bclient.post(f"/belge/{job}/tapu", files=[("files", ("t.png", img_bytes("PNG"), "image/png"))], data={"parsel_alani_m2": "900"})

    def patla(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(belgeler, "denetime_uygula", patla)
    r = bclient.post("/denetle", json={"job_id": job})
    assert r.status_code == 200 and "hata" in r.json()["belgeler"]
    assert _sonuc(r.json(), "K04")["sonuc"] == "UYGUN"


def test_arayuzde_sekmeler(bclient):
    h = bclient.get("/").text
    for s in ("İmar Durumu Belgesi", "Plankote", "Tapu Bilgileri", "LİHKAP", "DXF İndir (Görsel)", "multiple"):
        assert s in h, s
    paths = bclient.get("/openapi.json").json()["paths"]
    assert "post" in paths["/belge/{job_id}/{tip}"] and "get" in paths["/belge/{job_id}"]
