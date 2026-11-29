"""Kabul testleri T1–T11 + ek testler."""
from __future__ import annotations

import warnings
from io import BytesIO
from pathlib import Path

from openpyxl import load_workbook

from app import config, rules_store
from tests.conftest import ESLEME_TAM, FORM, akis, dxf_bytes

GECERLI = {"UYGUN", "HATA", "MANUEL KONTROL"}


def _sonuc(rapor, kod):
    return next(s for s in rapor["sonuclar"] if s["kural"] == kod)


def _onayla_hepsi():
    kodlar = [k["kod"] for k in rules_store.taslak()["kurallar"]]
    rules_store.kurallari_onayla(kodlar, mevzuat_teyit=True)


# T1
def test_t1_ana_sayfa(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "MİMARİ PROJE ÖN KONTROL SİSTEMİ" in r.text
    h = client.get("/health").json()
    assert h["durum"] == "ok" and h["workers"] == 1 and h["kurallar"]["onayli"] is False


# T2
def test_t2_job_id_uretir(client):
    r = client.post("/imar-durumu", json=FORM)
    assert r.status_code == 200
    jid = r.json()["job_id"]
    import uuid
    assert str(uuid.UUID(jid, version=4)) == jid
    r2 = client.post("/imar-durumu", json={**FORM, "job_id": jid, "yol_genisligi_m": 15})
    assert r2.json()["job_id"] == jid


# T3 (v5.9.0: form onayı kilidi kaldırıldı; onaysız formda denetim yapılır, raporun başına uyarı eklenir)
def test_t3_form_onaysiz_denetim_uyariyla_yapilir(client):
    job, _ = akis(client, form={**FORM, "form_onay": False})
    r = client.post("/denetle", json={"job_id": job})
    assert r.status_code == 200, r.text
    assert r.json()["form_onay"] is False and r.json()["uyarilar"][0].startswith("Form onayı verilmedi")
    assert client.post("/denetle", json={}).status_code == 400


# T4
def test_t4_katman_eslemesiz_geometrik_kural_calismaz(client):
    job, _ = akis(client, esleme={}, katman_onay=True)
    r = client.post("/denetle", json={"job_id": job})
    assert r.status_code == 400 and "Katman" in r.json()["detail"]
    _onayla_hepsi()
    job, _ = akis(client, esleme={"parsel_siniri": ["PARSEL"]})
    rap = client.post("/denetle", json={"job_id": job}).json()
    for kod in ("K04", "K06", "K07", "K08"):
        s = _sonuc(rap, kod)
        assert s["sonuc"] == "MANUEL KONTROL" and "eşlemesi yapılmadı" in s["not"]


# T5
def test_t5_insunits_belirsiz_olcum_yok(client):
    _onayla_hepsi()
    job, inc = akis(client, dxf=dxf_bytes(insunits=0))
    assert inc["birim_teyidi_gerekli"] is True
    r = client.post("/denetle", json={"job_id": job})
    assert r.status_code == 400 and "birim" in r.json()["detail"].lower()
    assert client.post("/birim-teyit", json={"job_id": job, "birim": "m"}).status_code == 200
    rap = client.post("/denetle", json={"job_id": job}).json()
    assert _sonuc(rap, "K01")["sonuc"] == "UYGUN"


def test_t5b_supheli_birim(client):
    # INSUNITS=m ama koordinatlar mm ölçeğinde -> şüpheli
    job, inc = akis(client, dxf=dxf_bytes(insunits=6, olcek=1000))
    assert inc["birim_teyidi_gerekli"] is True and inc["birim"]["supheli"] is True


# T6
def test_t6_bozuk_dxf_cokmez(client, ortam):
    job = client.post("/imar-durumu", json=FORM).json()["job_id"]
    bozuk = b"0\nSECTION\n2\nENTITIES\n0\nLWPOLYLINE\n8\nX\n90\nabc\n" + b"\x00\xff" * 50
    r = client.post("/dxf-incele", data={"job_id": job}, files={"dosya": ("bozuk.dxf", bozuk, "application/dxf")})
    assert r.status_code == 422
    j = r.json()
    assert j["sonuc"] == "MANUEL KONTROL" and j["hata"]
    assert client.get("/health").status_code == 200
    assert client.post("/denetle", json={"job_id": job}).status_code == 400
    assert not any((ortam / "uploads").iterdir())


# T7
def test_t7_dwg_reddedilir(client):
    job = client.post("/imar-durumu", json=FORM).json()["job_id"]
    r = client.post("/dxf-incele", data={"job_id": job}, files={"dosya": ("proje.dwg", b"AC1032", "application/octet-stream")})
    assert r.status_code == 400 and "DWG" in r.json()["detail"]


# T8
def test_t8_job_idler_karismaz(client):
    _onayla_hepsi()
    a, _ = akis(client, form={**FORM, "yol_genisligi_m": 12.5})
    b, _ = akis(client, form={**FORM, "yol_genisligi_m": 6.0, "proje_kat_adedi": 4}, dxf=dxf_bytes(kapici=True))
    assert a != b
    ia, ib = client.get(f"/is/{a}").json(), client.get(f"/is/{b}").json()
    assert ia["job_id"] == a and ib["job_id"] == b
    ra = client.post("/denetle", json={"job_id": a}).json()
    rb = client.post("/denetle", json={"job_id": b}).json()
    assert ra["form"]["yol_genisligi_m"] == 12.5 and rb["form"]["yol_genisligi_m"] == 6.0
    assert _sonuc(rb, "K03")["sonuc"] == "HATA"      # 6 m yolda 4 kat > 2
    assert _sonuc(ra, "K03")["sonuc"] != "HATA"
    from app import session_store
    assert session_store.getir(b)["dxf"]["katmanlar"]["KAPICI"]["oge_sayisi"] == 1
    assert session_store.getir(a)["dxf"]["katmanlar"]["KAPICI"]["oge_sayisi"] == 0
    assert session_store.getir(a)["form"]["yol_genisligi_m"] == 12.5


# T9
def test_t9_yururluk_oncesi_tum_manuel(client):
    _onayla_hepsi()
    for form in ({**FORM, "basvuru_tarihi": "2026-03-01"}, {**FORM, "insaat_basladi": True}):
        job, _ = akis(client, form=form)
        rap = client.post("/denetle", json={"job_id": job}).json()
        assert rap["yururluk"]["tum_manuel"] is True
        assert all(s["sonuc"] == "MANUEL KONTROL" for s in rap["sonuclar"])
        assert rap["kapsam_orani"] == 0.0


# T10
def test_t10_onayli_kurallarla_geometri(client, ortam):
    _onayla_hepsi()
    job, _ = akis(client)
    rap = client.post("/denetle", json={"job_id": job}).json()
    assert all(s["sonuc"] in GECERLI for s in rap["sonuclar"])
    assert rap["kurallar_onayli"] is True
    for kod in ("K01", "K02", "K04", "K06", "K07", "K08"):
        s = _sonuc(rap, kod)
        assert s["sonuc"] == "UYGUN", (kod, s)
        assert s["handle"] not in ("", "-") and s["katman"] not in ("", "-")
    assert abs(rap["hesap_ozeti"]["taks_olculen"] - 0.28) < 1e-6
    assert _sonuc(rap, "K15")["sonuc"] == "HATA"     # 45 m² konut < 75
    assert _sonuc(rap, "K14")["sonuc"] in GECERLI
    assert 0 < rap["kapsam_orani"] <= 100
    # TAKS ihlali -> HATA (0.28 > 0.20 + 0.05)
    job2, _ = akis(client, form={**FORM, "taks": 0.20})
    assert _sonuc(client.post("/denetle", json={"job_id": job2}).json(), "K04")["sonuc"] == "HATA"
    # Tolerans bandı: ön bahçe tam sınırda (6.00 vs 6.00) -> MANUEL
    job3, _ = akis(client, form={**FORM, "on_bahce_m": 6.0})
    assert _sonuc(client.post("/denetle", json={"job_id": job3}).json(), "K06")["sonuc"] == "MANUEL KONTROL"
    assert not any((ortam / "uploads").iterdir()), "uploads temizlenmedi"


def test_onaysiz_kurallar_tum_manuel(client):
    job, _ = akis(client)
    rap = client.post("/denetle", json={"job_id": job}).json()
    assert rap["kurallar_onayli"] is False
    assert all(s["sonuc"] == "MANUEL KONTROL" for s in rap["sonuclar"])
    assert "onayı bekliyor" in _sonuc(rap, "K01")["not"]
    assert not (Path(config.RULES_DIR) / "kurallar.json").exists()


def test_mevzuat_guncel_degilse_manuel(client):
    kodlar = [k["kod"] for k in rules_store.taslak()["kurallar"]]
    rules_store.kurallari_onayla(kodlar, mevzuat_teyit=False)
    job, _ = akis(client)
    rap = client.post("/denetle", json={"job_id": job}).json()
    assert all(s["sonuc"] == "MANUEL KONTROL" for s in rap["sonuclar"])
    assert "GÜNCEL değil" in _sonuc(rap, "K06")["not"]


def test_kismi_onay(client):
    rules_store.kurallari_onayla(["K01"], mevzuat_teyit=True)
    job, _ = akis(client)
    rap = client.post("/denetle", json={"job_id": job}).json()
    assert _sonuc(rap, "K01")["sonuc"] == "UYGUN"
    assert _sonuc(rap, "K06")["sonuc"] == "MANUEL KONTROL"


def test_kurallar_onay_beyani_zorunlu(client):
    r = client.post("/kurallar/onay", json={"onaylanan_kodlar": ["K01"], "mevzuat_teyit": True, "onay_beyani": False})
    assert r.status_code == 400
    assert client.get("/kurallar").json()["onay_durumu"] == "ONAY_BEKLIYOR"


# T11
def test_t11_pdf_ve_excel(client):
    _onayla_hepsi()
    job, _ = akis(client, form={**FORM, "ada_parsel": "Çğüşıİö 101/5"})
    client.post("/denetle", json={"job_id": job})
    with warnings.catch_warnings(record=True) as w:
        warnings.simplefilter("always")
        r = client.get(f"/rapor/{job}/pdf")
    assert r.status_code == 200 and r.content[:4] == b"%PDF"
    assert r.headers["X-PDF-Font"] in ("Arial", "DejaVuSans")
    assert not [x for x in w if "missing" in str(x.message).lower() and "glyph" in str(x.message).lower()]
    assert b"FontFile2" in r.content
    r = client.get(f"/rapor/{job}/excel")
    assert r.status_code == 200
    wb = load_workbook(BytesIO(r.content))
    assert wb.sheetnames == ["Kural Sonuclari", "Form", "Mevzuat"]


def test_t11b_pdf_turkce_metin(ortam, tmp_path):
    """PDF metin akışında Türkçe karakterlerin glif olarak gömüldüğünü fpdf2 üzerinden doğrular."""
    from app.report_pdf import Rapor, font_sec
    font = font_sec()
    pdf = Rapor("alt", font)
    pdf.add_page()
    pdf.set_font("TR", "", 10)
    metin = "ğüşıİöç ĞÜŞÖÇ"
    for ch in set(metin.replace(" ", "")):
        assert pdf.current_font.cmap.get(ord(ch)) is not None, f"Fontta glif yok: {ch}"
    pdf.cell(0, 5, metin)
    pdf.output(str(tmp_path / "t.pdf"))
    assert (tmp_path / "t.pdf").stat().st_size > 1000


def test_buyuk_dosya_ve_ram(client, monkeypatch):
    job = client.post("/imar-durumu", json=FORM).json()["job_id"]
    monkeypatch.setattr(config, "RAM_ESIK", 0.0)
    r = client.post("/dxf-incele", data={"job_id": job}, files={"dosya": ("p.dxf", dxf_bytes(), "application/dxf")})
    assert r.status_code == 503


def test_rapor_denetimsiz_400(client):
    job = client.post("/imar-durumu", json=FORM).json()["job_id"]
    assert client.get(f"/rapor/{job}/pdf").status_code == 400
    assert client.get("/rapor/00000000-0000-4000-8000-000000000000/pdf").status_code == 404
