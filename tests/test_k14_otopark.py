"""K14 Otopark kabul testleri (sentetik DXF). Kural: konut bantları 80 alt 3d/1o, 80-120 2d/1o, 120-180 1d/1o, 180 ust 2o/d; 75+ daire her 10 icin 1 misafir."""
from __future__ import annotations

import io

import ezdxf

from tests.conftest import ESLEME_TAM, FORM, akis
from tests.test_kabul import _onayla_hepsi, _sonuc


def _dxf(daire_alanlari: list[float], otopark_adet: int) -> bytes:
    """Parsel/bina/yol standart; BB katmaninda her daire icin dikdortgen, OTOPARK katmaninda 2x5 birim kapali poligonlar."""
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 6
    for ad in ("PARSEL", "BINA", "YOL", "OTOPARK", "BB"):
        doc.layers.add(ad)
    msp = doc.modelspace()

    def rect(x1, y1, x2, y2, layer):
        msp.add_lwpolyline([(x1, y1), (x2, y1), (x2, y2), (x1, y2)], close=True, dxfattribs={"layer": layer})

    rect(0, 0, 20, 30, "PARSEL")
    rect(4, 6, 16, 20, "BINA")
    msp.add_line((-5, 0), (25, 0), dxfattribs={"layer": "YOL"})
    for i, alan in enumerate(daire_alanlari):
        x = 100 + (i % 10) * 30          # parsel disinda, birbirine degmeyen
        y = 100 + (i // 10) * 30
        rect(x, y, x + 10, y + alan / 10.0, "BB")
    for i in range(otopark_adet):
        x = 500 + (i % 20) * 4
        y = 500 + (i // 20) * 8
        rect(x, y, x + 2, y + 5, "OTOPARK")
    buf = io.StringIO()
    doc.write(buf)
    return buf.getvalue().encode("utf-8")


def _k14(client, daireler, otopark, form=None, esleme=None):
    _onayla_hepsi()
    job, _ = akis(client, form=form, dxf=_dxf(daireler, otopark), esleme=esleme)
    r = client.post("/denetle", json={"job_id": job})
    assert r.status_code == 200, r.text
    return _sonuc(r.json(), "K14")


# 1) 120-180 m2 bandi: daire basina 1 otopark
def test_k14_150m2_3_daire_yetersiz_otopark_hata(client):
    s = _k14(client, [150, 150, 150], 2)            # gereken 3, var 2
    assert s["sonuc"] == "HATA", s
    assert "2 otopark" in s["olculen"] and ">=3" in s["sinir"]


def test_k14_150m2_3_daire_yeterli_otopark_uygun(client):
    s = _k14(client, [150, 150, 150], 3)
    assert s["sonuc"] == "UYGUN", s


# 2) 180 m2 ust bandi: daire basina 2 otopark
def test_k14_200m2_2_daire_3_otopark_hata(client):
    s = _k14(client, [200, 200], 3)                 # gereken 4
    assert s["sonuc"] == "HATA", s
    assert ">=4" in s["sinir"]


def test_k14_200m2_2_daire_4_otopark_uygun(client):
    assert _k14(client, [200, 200], 4)["sonuc"] == "UYGUN"


# 3) 80 alti: 3 daireye 1 otopark (bant sinirinda belirsizlik -> MANUEL)
def test_k14_70m2_6_daire_2_otopark_uygun(client):
    s = _k14(client, [70] * 6, 2)                   # 6/3 = 2
    assert s["sonuc"] == "UYGUN", s


def test_k14_70m2_6_daire_1_otopark_hata(client):
    assert _k14(client, [70] * 6, 1)["sonuc"] == "HATA"


# 4) Bant siniri (tam 80 m2: iki banta da girer -> aralik 2..3): HATA/MANUEL/UYGUN uclusu
def test_k14_bant_siniri_80m2_belirsizlik_araligi(client):
    assert _k14(client, [80] * 6, 1)["sonuc"] == "HATA"
    s = _k14(client, [80] * 6, 2)
    assert s["sonuc"] == "MANUEL KONTROL" and "belirsizliği" in s["not"], s
    assert _k14(client, [80] * 6, 3)["sonuc"] == "UYGUN"


# 5) Misafir otoparki: 75+ daire her 10 daire icin 1
def test_k14_75_daire_misafir_otoparki_eklenir_hata(client):
    s = _k14(client, [150] * 75, 75)                # temel 75, misafir +7..8 -> eksik
    assert s["sonuc"] == "HATA", s
    assert "misafir otoparkı eklendi" in s["not"]


def test_k14_75_daire_misafir_dahil_yeterli_uygun(client):
    assert _k14(client, [150] * 75, 83)["sonuc"] == "UYGUN"


def test_k14_74_daire_misafir_eklenmez(client):
    s = _k14(client, [150] * 74, 74)
    assert s["sonuc"] == "UYGUN" and "misafir" not in s["not"], s


# 6) Kapsam disi / eksik veri -> MANUEL
def test_k14_konut_disi_kullanim_manuel(client):
    s = _k14(client, [150] * 3, 3, form={**FORM, "kullanim": "ticaret"})
    assert s["sonuc"] == "MANUEL KONTROL" and "yalnızca konut" in s["not"], s


def test_k14_otopark_katmani_eslenmezse_manuel(client):
    esleme = {k: v for k, v in ESLEME_TAM.items() if k != "otopark"}
    s = _k14(client, [150] * 3, 3, esleme=esleme)
    assert s["sonuc"] == "MANUEL KONTROL" and "otopark" in s["not"], s


def test_k14_daire_alanlari_formdan_gelirse_uygun_olmaz(client):
    """Alanlar form beyanindan -> UYGUN yerine MANUEL; yetersizse yine HATA."""
    esleme = {k: v for k, v in ESLEME_TAM.items() if k != "bagimsiz_bolum"}
    form = {**FORM, "bagimsiz_bolumler": [{"tur": "konut", "alan_m2": 150}] * 3}
    s = _k14(client, [], 3, form=form, esleme=esleme)
    assert s["sonuc"] == "MANUEL KONTROL" and "form beyanından" in s["not"], s
    s = _k14(client, [], 2, form=form, esleme=esleme)
    assert s["sonuc"] == "HATA", s
