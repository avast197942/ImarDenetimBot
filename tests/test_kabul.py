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


# ---------------------------------------------------------------------------
# K09–K13 kabul testleri (sentetik DXF + form verisi).
# Motor davranışı (app/rules_engine.py):
# - K09 geometriktir (cikma rolü + parsel/yol/bina); HATA ve UYGUN üretebilir.
# - K10/K11/K12 form beyanına dayanır; HATA üretebilir, sınır içi sonuç "kesitten
#   doğrulanmalı" gerekçesiyle bilinçli olarak UYGUN yerine MANUEL KONTROL döner.
# - K13 geometriktir (kuranglez rolü); parsel dışı taşma HATA, uygun durum MANUEL KONTROL.
# Kurallar her testte geçici dizindeki taslaktan onaylanır (conftest `ortam`); canlı kurallar.json'a dokunulmaz.
# ---------------------------------------------------------------------------
import io as _io

import ezdxf as _ezdxf


def _dxf_ek(ek_katmanlar: dict[str, list[tuple[float, float, float, float]]]) -> bytes:
    """conftest.dxf_bytes() ile aynı vaziyet planı (parsel 20x30, yol y=0, bina 4..16 x 6..20) + ek dikdörtgen katmanlar."""
    doc = _ezdxf.read(_io.StringIO(dxf_bytes().decode("utf-8")))
    msp = doc.modelspace()
    for katman, dikdortgenler in ek_katmanlar.items():
        if katman not in doc.layers:
            doc.layers.add(katman)
        for x1, y1, x2, y2 in dikdortgenler:
            msp.add_lwpolyline([(x1, y1), (x2, y1), (x2, y2), (x1, y2)], close=True, dxfattribs={"layer": katman})
    buf = _io.StringIO()
    doc.write(buf)
    return buf.getvalue().encode("utf-8")


def _denetle_k(client, kod, form=None, dxf=None, esleme=None):
    _onayla_hepsi()
    job, _ = akis(client, form=form, dxf=dxf, esleme=esleme)
    r = client.post("/denetle", json={"job_id": job})
    assert r.status_code == 200, r.text
    rap = r.json()
    assert rap["kurallar_onayli"] is True and rap["yururluk"]["tum_manuel"] is False
    return _sonuc(rap, kod)


# K09 — Çıkmalar
def test_k09_yol_cephesi_tasma_fazla_hata(client):
    # Ön bahçede bina cephesinden yola doğru 2.00 m taşan çıkma (y 4..6); yola yaklaşma 4.00 m (>=3.50 sağlanıyor).
    dxf = _dxf_ek({"CIKMA": [(6, 4, 14, 6)]})
    s = _denetle_k(client, "K09", dxf=dxf, esleme={**ESLEME_TAM, "cikma": ["CIKMA"]})
    assert s["sonuc"] == "HATA", s
    assert "yol cephesi" in s["not"] and "taşma 2.00" in s["not"]
    assert s["katman"] == "CIKMA" and s["handle"] not in ("", "-")


def test_k09_yol_cephesi_tasma_sinir_icinde_uygun(client):
    # 1.00 m taşma (<=1.50), yola yaklaşma 5.00 m (>=3.50) -> UYGUN.
    dxf = _dxf_ek({"CIKMA": [(6, 5, 14, 6)]})
    s = _denetle_k(client, "K09", dxf=dxf, esleme={**ESLEME_TAM, "cikma": ["CIKMA"]})
    assert s["sonuc"] == "UYGUN", s
    assert "taşma 1.00" in s["not"]


def test_k09_cikma_katmani_eslenmezse_manuel(client):
    s = _denetle_k(client, "K09")
    assert s["sonuc"] == "MANUEL KONTROL" and "cikma" in s["not"]


# K10 — Kat Yüksekliği
def test_k10_ticaret_zemin_kat_4_50_ustu_hata(client):
    s = _denetle_k(client, "K10", form={**FORM, "kullanim": "ticaret", "zemin_kat_yuksekligi_m": 5.00})
    assert s["sonuc"] == "HATA", s
    assert "zemin 5.00" in s["olculen"] and "ticaret zemin" in s["olculen"]


def test_k10_ticaret_zemin_kat_sinir_icinde_hata_degil(client):
    # Motor tasarımı: sınır içi form beyanı kesitten doğrulanmalı -> UYGUN yerine MANUEL KONTROL.
    s = _denetle_k(client, "K10", form={**FORM, "kullanim": "ticaret", "zemin_kat_yuksekligi_m": 4.00})
    assert s["sonuc"] == "MANUEL KONTROL", s
    assert "kesitten doğrulanmalı" in s["not"]


# K11 — Kademelendirme
def test_k11_kademe_mesafesi_yetersiz_hata(client):
    # Kademe cephe 4.00 m < 6.00 m (Konya) -> HATA
    s = _denetle_k(client, "K11", form={**FORM, "kademe_var": True, "kademe_cephe_m": 4.00})
    assert s["sonuc"] == "HATA", s
    assert "kademe cephe 4.00" in s["olculen"]


def test_k11_kademe_yuksekligi_fazla_hata(client):
    s = _denetle_k(client, "K11", form={**FORM, "kademe_var": True, "kademe_cephe_m": 7.00, "kademe_yuksekligi_m": 4.00})
    assert s["sonuc"] == "HATA", s


def test_k11_kademe_olculeri_uygun_veya_eksikse_manuel(client):
    s = _denetle_k(client, "K11", form={**FORM, "kademe_var": True, "kademe_cephe_m": 7.00, "kademe_yuksekligi_m": 3.00})
    assert s["sonuc"] == "MANUEL KONTROL" and "doğrulanmalı" in s["not"], s
    s = _denetle_k(client, "K11", form={**FORM, "kademe_var": True})
    assert s["sonuc"] == "MANUEL KONTROL" and "ölçüleri girilmedi" in s["not"], s


# K12 — Asma Kat
def test_k12_konutta_asma_kat_hata(client):
    s = _denetle_k(client, "K12", form={**FORM, "kullanim": "konut", "asma_kat_var": True})
    assert s["sonuc"] == "HATA", s
    assert "konut kullanımında asma kat" in s["olculen"]


def test_k12_asma_kat_ic_yukseklik_2_40_alti_hata(client):
    s = _denetle_k(client, "K12", form={**FORM, "kullanim": "ticaret", "asma_kat_var": True, "asma_kat_ic_yukseklik_m": 2.20})
    assert s["sonuc"] == "HATA", s
    assert "iç yükseklik 2.20" in s["olculen"]


def test_k12_ticarette_uygun_asma_kat_hata_degil(client):
    s = _denetle_k(client, "K12", form={**FORM, "kullanim": "ticaret", "asma_kat_var": True,
                                        "asma_kat_ic_yukseklik_m": 3.00, "zemin_kat_yuksekligi_m": 5.50})
    assert s["sonuc"] == "MANUEL KONTROL", s     # sınır içi -> UYGUN yerine MANUEL (yola yaklaşma elle)


# K13 — Bodrum / Kuranglez
def test_k13_parsel_disina_tasan_kuranglez_hata(client):
    # Binaya bitişik (x=4) kuranglez, parsel sınırının (x=0) 1.00 m dışına taşıyor -> 2.00 m² parsel dışı.
    dxf = _dxf_ek({"KURANGLEZ": [(-1, 8, 4, 10)]})
    s = _denetle_k(client, "K13", dxf=dxf, esleme={**ESLEME_TAM, "kuranglez": ["KURANGLEZ"]})
    assert s["sonuc"] == "HATA", s
    assert "parsel dışı alan 2.00" in s["olculen"] and s["katman"] == "KURANGLEZ"


def test_k13_parsel_icinde_bitisik_kuranglez_hata_degil(client):
    dxf = _dxf_ek({"KURANGLEZ": [(3, 8, 4, 10)]})
    s = _denetle_k(client, "K13", dxf=dxf, esleme={**ESLEME_TAM, "kuranglez": ["KURANGLEZ"]})
    assert s["sonuc"] == "MANUEL KONTROL", s     # uygun geometri -> gömülülük koşulu elle kontrol
    assert "parsel dışı alan 0.00" in s["olculen"]
