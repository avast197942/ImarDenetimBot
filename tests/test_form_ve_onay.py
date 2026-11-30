"""v5.9.0: boş/null form alanları, form onayı kilidinin kaldırılması, "Form onayı verilmedi" uyarısı, genişletilmiş OCR."""
from __future__ import annotations

import io
from io import BytesIO

import ezdxf
import pytest
from openpyxl import load_workbook

from app import config, ocr_okuyucu, rules_store
from tests.conftest import ESLEME_TAM, FORM, dxf_bytes

UYARI = "Form onayı verilmedi"
BOS_FORM = {"nizam": "ayrik", "kullanim": "konut", "parsel_alani_m2": "", "yol_genisligi_m": None,
            "proje_kat_adedi": "", "basvuru_tarihi": "", "form_onay": False}


@pytest.fixture(autouse=True)
def belge_dir(ortam, monkeypatch):
    d = ortam / "data" / "belgeler"  # gerçek data/belgeler klasörüne asla yazılmaz
    monkeypatch.setattr(config, "BELGE_DIR", d)
    return d


@pytest.fixture()
def bclient(client, belge_dir):
    return client


def _onayla_hepsi():
    rules_store.kurallari_onayla([k["kod"] for k in rules_store.taslak()["kurallar"]], mevzuat_teyit=True)


def _dxf_esle(client, job):
    r = client.post("/dxf-incele", data={"job_id": job}, files={"dosya": ("p.dxf", dxf_bytes(), "application/dxf")})
    assert r.status_code == 200, r.text
    r = client.post("/katman-esleme", json={"job_id": job, "esleme": ESLEME_TAM, "dxf_onay": True, "katman_onay": True})
    assert r.status_code == 200, r.text


def _pdf_metni(b: bytes, tmp_path) -> str:
    import pymupdf
    with pymupdf.open(stream=b, filetype="pdf") as d:
        return "\n".join(s.get_text() for s in d)


# ------------------------------------------------------------------ 1) form kaydetme
def test_bos_ve_null_alanlarla_form_kaydedilir(client):
    r = client.post("/imar-durumu", json=BOS_FORM)
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["job_id"] and j["form_onay"] is False
    assert j["yururluk_tum_manuel"] is True and "Başvuru tarihi girilmedi" in j["yururluk_notu"]


@pytest.mark.parametrize("bos", ["", "  ", None])
def test_tum_opsiyonel_sayisal_alanlar_bos_kabul(client, bos):
    from app.main import _BOSALABILIR_SAYI, _BOSALABILIR_TAM
    veri = {"nizam": "bitisik", "kullanim": "ticaret", "basvuru_tarihi": bos, "otopark_sayisi_beyan": bos,
            **{k: bos for k in _BOSALABILIR_SAYI}, **{k: bos for k in _BOSALABILIR_TAM}}
    r = client.post("/imar-durumu", json=veri)
    assert r.status_code == 200, r.text


def test_virgullu_ondalik_ve_tr_tarih(client):
    from app.main import ImarDurumu
    m = ImarDurumu(**{**BOS_FORM, "parsel_alani_m2": "720,25", "yol_genisligi_m": " 12 ", "emsal": "1,20",
                      "proje_kat_adedi": "4", "basvuru_tarihi": "01.06.2026", "taks": "0.30"})
    assert m.parsel_alani_m2 == 720.25 and m.yol_genisligi_m == 12.0 and m.emsal == 1.2 and m.taks == 0.3
    assert m.proje_kat_adedi == 4 and m.basvuru_tarihi.isoformat() == "2026-06-01"
    m2 = ImarDurumu(**{**BOS_FORM, "parsel_alani_m2": "1.250,5"})
    assert m2.parsel_alani_m2 == 1250.5


def test_gecersiz_degerler_hala_reddedilir(client):
    assert client.post("/imar-durumu", json={**BOS_FORM, "parsel_alani_m2": "abc"}).status_code == 422
    assert client.post("/imar-durumu", json={**BOS_FORM, "taks": 5}).status_code == 422
    assert client.post("/imar-durumu", json={**BOS_FORM, "nizam": "yanlis"}).status_code == 422


# ------------------------------------------------------------------ 2) form onay kilidi + uyarı
def test_onaysiz_bos_form_denetim_ve_tum_raporlar(client, tmp_path):
    _onayla_hepsi()
    job = client.post("/imar-durumu", json={**BOS_FORM, "basvuru_tarihi": "2026-06-01"}).json()["job_id"]
    _dxf_esle(client, job)
    r = client.post("/denetle", json={"job_id": job})
    assert r.status_code == 200, r.text
    rap = r.json()
    assert rap["form_onay"] is False and rap["form_onay_uyarisi"].startswith(UYARI) and rap["uyarilar"][0].startswith(UYARI)
    sonuc = {s["kural"]: s for s in rap["sonuclar"]}
    for kod in ("K01", "K02", "K03"):  # proje kat adedi / yol genişliği boş -> MANUEL
        assert sonuc[kod]["sonuc"] == "MANUEL KONTROL", sonuc[kod]
    assert "kat adedi" in sonuc["K01"]["not"].lower() or "yol" in sonuc["K03"]["not"].lower()
    assert not any("Hesaplama hatası" in s["not"] for s in rap["sonuclar"]), [s["not"] for s in rap["sonuclar"]]
    pdf = client.get(f"/rapor/{job}/pdf")
    assert pdf.status_code == 200 and UYARI in _pdf_metni(pdf.content, tmp_path)
    xl = client.get(f"/rapor/{job}/excel")
    assert xl.status_code == 200
    ws = load_workbook(BytesIO(xl.content))["Kural Sonuclari"]
    assert str(ws["A1"].value).startswith(UYARI)
    dx = client.get(f"/rapor/{job}/dxf")
    assert dx.status_code == 200
    doc = ezdxf.read(io.StringIO(dx.content.decode("utf-8", "ignore").replace("\r\n", "\n")))
    metinler = [e.dxf.text for e in doc.modelspace().query("TEXT")]
    assert any(UYARI in t for t in metinler)


def test_onayli_formda_uyari_yok(client, tmp_path):
    job = client.post("/imar-durumu", json=FORM).json()["job_id"]
    _dxf_esle(client, job)
    rap = client.post("/denetle", json={"job_id": job}).json()
    assert rap["form_onay"] is True and rap["form_onay_uyarisi"] is None and not rap["uyarilar"]
    assert UYARI not in _pdf_metni(client.get(f"/rapor/{job}/pdf").content, tmp_path)
    ws = load_workbook(BytesIO(client.get(f"/rapor/{job}/excel").content))["Kural Sonuclari"]
    assert ws["A1"].value == config.REPORT_TITLE
    doc = ezdxf.read(io.StringIO(client.get(f"/rapor/{job}/dxf").content.decode("utf-8", "ignore").replace("\r\n", "\n")))
    assert not any(UYARI in e.dxf.text for e in doc.modelspace().query("TEXT"))


@pytest.mark.parametrize("eksik", [{"nizam": ""}, {"kullanim": None}, {"nizam": "  ", "kullanim": ""}, "nizam_yok"])
def test_nizam_kullanim_bos_ise_denetim_400(client, eksik):
    veri = {k: v for k, v in BOS_FORM.items() if k != "nizam"} if eksik == "nizam_yok" else {**BOS_FORM, **eksik}
    r = client.post("/imar-durumu", json=veri)
    assert r.status_code == 200, r.text  # form kaydedilebilir
    job = r.json()["job_id"]
    _dxf_esle(client, job)
    if True:
        r = client.post("/denetle", json={"job_id": job})
        assert r.status_code == 400 and ("Nizam" in r.json()["detail"] or "Kullanım" in r.json()["detail"])


def test_form_kaydedilmeden_denetim_400(client):
    job = client.post("/is/yeni").json()["job_id"]
    r = client.post("/denetle", json={"job_id": job})
    assert r.status_code == 400 and "Form" in r.json()["detail"]


def test_dxf_onkosullari_korunur(client):
    job = client.post("/imar-durumu", json=BOS_FORM).json()["job_id"]
    r = client.post("/denetle", json={"job_id": job})
    assert r.status_code == 400 and "DXF" in r.json()["detail"]


def test_arayuz_zorunlu_alanlar(client):
    h = client.get("/").text
    assert 'id="nizam" required' in h and 'id="kullanim" required' in h
    for alan in ("parsel_alani_m2", "yol_genisligi_m", "proje_kat_adedi", "basvuru_tarihi"):
        i = h.index(f'id="{alan}"')
        assert "required" not in h[i:h.index(">", i)]
    assert "denetim kilitli" not in h and "form-onay-uyari" in h


# ------------------------------------------------------------------ 3) OCR / PDF anahtar kelimeler
METIN = ("KONYA BUYUKSEHIR BELEDIYESI IMAR DURUMU\nOn Cekme: 5 m\nYol Genisligi: 12 m\nYuzolcumu: 720,25 m2\n"
         "KAKS: 1,20\nTaban Alani Katsayisi: 0,30\nKat Sayisi: 4\nYan Cekme Mesafesi: 3 m\nArka Cekme Mesafesi: 4 m\n"
         "Yapi Nizami: Ayrik\n")
METIN_TR = ("KONYA BÜYÜKŞEHİR BELEDİYESİ İMAR DURUMU\nÖn Çekme: 5 m\nYol Genişliği: 12 m\nYüzölçümü: 720,25 m²\n"
            "KAKS: 1,20\nTaban Alanı Katsayısı: 0,30\nKat Sayısı: 4\nYan Çekme Mesafesi: 3 m\nArka Çekme Mesafesi: 4 m\n"
            "Yapı Nizamı: Ayrık\n")
BEKLE = {"on_bahce_m": 5.0, "yol_genisligi_m": 12.0, "parsel_alani_m2": 720.25, "emsal": 1.2, "taks": 0.3,
         "kat_adedi": 4.0, "yan_bahce_m": 3.0, "arka_bahce_m": 4.0}


def test_genisletilmis_anahtar_kelimeler():
    r = ocr_okuyucu.alanlari_esle(METIN_TR)
    assert {k: v["deger"] for k, v in r["bulunan"].items()} == BEKLE and r["nizam"] == "ayrik"


@pytest.mark.parametrize("metin,beklenen", [
    ("Parsel Alanı (m²)  TAKS  KAKS  Kat Adedi\n650,50  0,30  1,50  4", {"parsel_alani_m2": 650.5, "taks": 0.3, "emsal": 1.5, "kat_adedi": 4.0}),
    ("Ön Bahçe  Yan Bahçe  Arka Bahçe\n5 m  3 m  4 m", {"on_bahce_m": 5.0, "yan_bahce_m": 3.0, "arka_bahce_m": 4.0}),
    ("Ön Bahçe Mesafesi\n5,00 m\nCephe Aldığı Yol = 15 m", {"on_bahce_m": 5.0, "yol_genisligi_m": 15.0}),
    ("E=1.50\nAlanı (m²): 812,40", {"emsal": 1.5, "parsel_alani_m2": 812.4}),
    ("Tapu Alanı 1.250 m2\nMax. Kat: 5", {"parsel_alani_m2": 1250.0, "kat_adedi": 5.0}),
    ("Kat Alanı Kat Sayısı: 2\nBlok Kat Adedi: 3", {"emsal": 2.0, "kat_adedi": 3.0}),
])
def test_tablo_ve_alt_satir_yerlesimleri(metin, beklenen):
    r = ocr_okuyucu.alanlari_esle(metin)
    assert {k: v["deger"] for k, v in r["bulunan"].items()} == beklenen, r


def test_belirsiz_deger_bos_birakilir():
    r = ocr_okuyucu.alanlari_esle("TAKS: 0,30\nTAKS: 0,40\nÖn Bahçe  Yan Bahçe\n5 m")
    assert "taks" not in r["bulunan"] and "taks" in r["belirsiz"]
    assert "on_bahce_m" not in r["bulunan"] and "yan_bahce_m" not in r["bulunan"]  # sütun/sayı adedi uyuşmuyor -> tahmin yok


def _pdf_bytes(metin: str) -> bytes:
    import pymupdf
    from app.report_pdf import font_sec
    doc = pymupdf.open()
    sayfa = doc.new_page()
    sayfa.insert_font(fontname="tr", fontfile=font_sec()["regular"])
    sayfa.insert_text((50, 72), metin, fontname="tr", fontsize=12)
    b = doc.tobytes()
    doc.close()
    return b


def _png_bytes(metin: str) -> bytes:
    from PIL import Image, ImageDraw, ImageFont
    from app.report_pdf import font_sec
    img = Image.new("RGB", (1500, 900), "white")
    dr = ImageDraw.Draw(img)
    f = ImageFont.truetype(font_sec()["regular"], 36)
    for i, sat in enumerate(metin.splitlines()):
        dr.text((60, 40 + i * 70), sat, fill="black", font=f)
    buf = BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _oku_ve_aktar(client, ad, veri, mime):
    job = client.post("/is/yeni").json()["job_id"]
    r = client.post(f"/belge/{job}/imar_durumu", files=[("files", (ad, veri, mime))])
    assert r.status_code == 200, r.text
    r = client.post(f"/belge/{job}/oku")
    assert r.status_code == 200, r.text
    return r.json()


def _form_degerleri(j):
    return {k: v["deger"] for k, v in j["form_onerisi"].items()}


BEKLE_FORM = {"on_bahce_m": 5.0, "yol_genisligi_m": 12.0, "parsel_alani_m2": 720.25, "emsal": 1.2, "taks": 0.3,
              "plan_kat_adedi": 4, "yan_bahce_m": 3.0, "arka_bahce_m": 4.0, "nizam": "ayrik"}


def test_oku_ve_forma_aktar_pdf_metin(bclient):
    j = _oku_ve_aktar(bclient, "imar.pdf", _pdf_bytes(METIN_TR), "application/pdf")
    assert j["belgeler"][0]["yontem"] == "pdf_metin"
    assert _form_degerleri(j) == BEKLE_FORM


@pytest.mark.skipif(not ocr_okuyucu.motor_durumu().get("ocr_hazir"), reason="Tesseract tur+eng yok")
def test_oku_ve_forma_aktar_gorsel_ocr(bclient):
    j = _oku_ve_aktar(bclient, "imar.png", _png_bytes(METIN_TR), "image/png")
    assert j["belgeler"][0]["yontem"] == "ocr"
    assert _form_degerleri(j) == BEKLE_FORM
    assert all(v.get("ocr_ile_bulundu") for v in j["form_onerisi"].values())
