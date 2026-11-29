"""DXF Görsel Rapor (app/report_dxf.py) ve /rapor/{job_id}/dxf testleri."""
from __future__ import annotations

from pathlib import Path

import ezdxf

from app import rules_store
from app.report_dxf import RENKLER, dxf_rapor_uret
from tests.conftest import ESLEME_TAM, FORM, akis, dxf_bytes

KATMAN_RENK = {"IMAR_UYGUN": 3, "IMAR_HATA": 1, "IMAR_MANUEL_KONTROL": 2, "IMAR_LEJAND": 7,
               "IMAR_OLCU": 5, "IMAR_ETIKET": 7, "ORIJINAL": 8}


def _onayla_hepsi():
    rules_store.kurallari_onayla([k["kod"] for k in rules_store.taslak()["kurallar"]], mevzuat_teyit=True)


def _metinler(doc) -> list[str]:
    return [e.dxf.text for e in doc.modelspace().query("TEXT")]


def _denetlenmis_is(client):
    _onayla_hepsi()
    esleme = {**ESLEME_TAM, "kapici_dairesi": ["KAPICI"]}
    job, _ = akis(client, form={**FORM, "kapici_dairesi": "bina_ici"}, dxf=dxf_bytes(kapici=True), esleme=esleme)
    r = client.post("/denetle", json={"job_id": job})
    assert r.status_code == 200, r.text
    return job, r.json()


def test_rd1_renk_sabitleri():
    assert RENKLER == {"UYGUN": 3, "HATA": 1, "MANUEL KONTROL": 2}


def test_rd2_endpoint_gecerli_dxf_ve_gecici_dosya_temizligi(client, monkeypatch, tmp_path):
    import app.main as main_mod

    uretilen: list[str] = []
    gercek = main_mod.tempfile.mkstemp

    def kaydeden(*a, **k):
        fd, yol = gercek(*a, **k)
        uretilen.append(yol)
        return fd, yol

    monkeypatch.setattr(main_mod.tempfile, "mkstemp", kaydeden)
    job, rapor = _denetlenmis_is(client)
    r = client.get(f"/rapor/{job}/dxf")
    assert r.status_code == 200, r.text
    assert ".dxf" in r.headers.get("content-disposition", "")
    indirilen = tmp_path / "indirilen.dxf"
    indirilen.write_bytes(r.content)          # Windows'ta CRLF satır sonları olabilir; readfile ikisini de okur
    doc = ezdxf.readfile(str(indirilen))
    for ad, renk in KATMAN_RENK.items():
        assert ad in doc.layers, ad
        assert doc.layers.get(ad).color == renk, ad
    metinler = _metinler(doc)
    assert "ÖN KONTROL GÖRSEL RAPOR" in metinler
    for tip in RENKLER:
        assert f"■ {tip}" in metinler
    assert "Toplam kural: 16" in metinler
    # tek handle'a bağlı sonuçlar (ör. K16 kapıcı poligonu) kendi durum katmanında + hatch + etiket
    k16 = next(s for s in rapor["sonuclar"] if s["kural"] == "K16")
    katman = "IMAR_" + k16["sonuc"].replace(" ", "_")
    assert len(doc.modelspace().query(f'LWPOLYLINE[layer=="{katman}"]')) >= 1
    if k16["sonuc"] in ("UYGUN", "HATA"):
        assert len(doc.modelspace().query(f'HATCH[layer=="{katman}"]')) >= 1
    assert any(m.startswith("K16: ") for m in metinler)
    # geri kalan geometri ORIJINAL katmanında
    assert len(doc.modelspace().query('*[layer=="ORIJINAL"]')) >= 1
    # indirme sonrası geçici rapor dosyası silindi
    assert uretilen and all(not Path(p).exists() for p in uretilen)


def test_rd3_denetimsiz_ve_bilinmeyen_is(client):
    job = client.post("/imar-durumu", json=FORM).json()["job_id"]
    r = client.get(f"/rapor/{job}/dxf")
    assert r.status_code == 400 and "denetim" in r.json()["detail"].lower()
    assert client.get("/rapor/00000000-0000-4000-8000-000000000000/dxf").status_code == 404


def test_rd4_dogrudan_cagri_handle_eslemesi(tmp_path):
    dxf_veri = {"katmanlar": {
        "PARSEL": {"ogeler": [{"kind": "polygon", "handle": "A1", "coords": [[0, 0], [20, 0], [20, 30], [0, 30]]}]},
        "BINA": {"ogeler": [{"kind": "polygon", "handle": "B1", "coords": [[4, 6], [16, 6], [16, 20], [4, 20]]}]},
        "YOL": {"ogeler": [{"kind": "line", "handle": "C1", "coords": [[-5, 0], [25, 0]]}]},
    }}
    sonuc = {"sonuclar": [
        {"kural": "K01", "olculen": "20.00 m", "sonuc": "UYGUN", "handle": "A1"},
        {"kural": "K06", "olculen": "6.00 m", "sonuc": "HATA", "handle": "B1"},
        {"kural": "K02", "olculen": "-", "sonuc": "MANUEL KONTROL", "handle": "C1"},
        {"kural": "K04", "olculen": "0.28", "sonuc": "UYGUN", "handle": "A1,B1"},   # çoklu handle eşlenmez
    ], "ozet": {"UYGUN": 2, "HATA": 1, "MANUEL KONTROL": 1}}
    hedef = tmp_path / "alt" / "r.dxf"
    assert dxf_rapor_uret(sonuc, dxf_veri, hedef) == str(hedef)
    doc = ezdxf.readfile(str(hedef))
    msp = doc.modelspace()
    assert len(msp.query('LWPOLYLINE[layer=="IMAR_UYGUN"]')) == 1
    assert len(msp.query('HATCH[layer=="IMAR_UYGUN"]')) == 1
    assert len(msp.query('HATCH[layer=="IMAR_HATA"]')) == 1
    assert len(msp.query('LINE[layer=="IMAR_MANUEL_KONTROL"]')) == 1
    metinler = _metinler(doc)
    assert "K01: 20.00 m" in metinler and "K06: 6.00 m" in metinler and "K02" in metinler
    assert "Toplam kural: 4" in metinler


def test_rd5_bos_veri_cokmez(tmp_path):
    hedef = tmp_path / "bos.dxf"
    dxf_rapor_uret({}, {}, hedef)
    doc = ezdxf.readfile(str(hedef))
    metinler = _metinler(doc)
    assert "ÖN KONTROL GÖRSEL RAPOR" in metinler and "Toplam kural: 0" in metinler
