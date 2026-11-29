"""Test ortamı: tüm veri klasörleri geçici dizine yönlendirilir; gerçek kurallar.json oluşturulmaz."""
from __future__ import annotations

import io
import shutil
from pathlib import Path

import ezdxf
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def ortam(tmp_path, monkeypatch):
    from app import config, session_store

    rules = tmp_path / "rules"
    rules.mkdir()
    shutil.copy(ROOT / "kurallar.taslak.json", rules / "kurallar.taslak.json")
    shutil.copy(ROOT / "mevzuat.json", rules / "mevzuat.json")
    monkeypatch.setattr(config, "RULES_DIR", rules)
    monkeypatch.setattr(config, "UPLOAD_DIR", tmp_path / "uploads")
    monkeypatch.setattr(config, "JOBS_DIR", tmp_path / "jobs")
    monkeypatch.setattr(config, "RAM_ESIK", 101.0)
    session_store.bellegi_bosalt()
    yield tmp_path
    session_store.bellegi_bosalt()


@pytest.fixture()
def client(ortam):
    from app.main import app

    with TestClient(app) as c:
        yield c


def dxf_bytes(insunits: int = 6, olcek: float = 1.0, kapici: bool = False) -> bytes:
    """Sentetik vaziyet planı (metre): parsel 20x30, yol y=0 hattı, bina 4..16 x 6..20."""
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = insunits
    for ad in ("PARSEL", "BINA", "YOL", "OTOPARK", "BB", "KAPICI", "YAZI"):
        doc.layers.add(ad)
    msp = doc.modelspace()
    s = olcek

    def rect(x1, y1, x2, y2, layer):
        msp.add_lwpolyline([(x1 * s, y1 * s), (x2 * s, y1 * s), (x2 * s, y2 * s), (x1 * s, y2 * s)], close=True,
                           dxfattribs={"layer": layer})

    rect(0, 0, 20, 30, "PARSEL")
    rect(4, 6, 16, 20, "BINA")
    msp.add_line((-5 * s, 0), (25 * s, 0), dxfattribs={"layer": "YOL"})
    for i in range(4):
        rect(1 + i * 3, 22, 3.5 + i * 3, 27, "OTOPARK")
    rect(4, 6, 13, 15, "BB")       # 81 m²
    rect(4, 15, 13, 20, "BB")      # 45 m² -> K15 HATA beklenir (konut >=75)
    if kapici:
        rect(13, 6, 16, 15, "KAPICI")
    msp.add_text("Ölçek 1/200", dxfattribs={"layer": "YAZI"})
    buf = io.StringIO()
    doc.write(buf)
    return buf.getvalue().encode("utf-8")


FORM = {
    "parsel_alani_m2": 600,
    "yol_genisligi_m": 12.5,
    "nizam": "ayrik",
    "kullanim": "konut",
    "emsal": 1.2,
    "taks": 0.35,
    "on_bahce_m": 5,
    "yan_bahce_m": 3,
    "arka_bahce_m": 3,
    "proje_kat_adedi": 4,
    "basvuru_tarihi": "2026-06-01",
    "insaat_basladi": False,
    "form_onay": True,
}

ESLEME_TAM = {
    "parsel_siniri": ["PARSEL"],
    "bina_oturumu": ["BINA"],
    "yol_siniri": ["YOL"],
    "otopark": ["OTOPARK"],
    "bagimsiz_bolum": ["BB"],
}


def akis(client, form=None, dxf=None, esleme=None, birim=None, dxf_onay=True, katman_onay=True):
    f = dict(FORM if form is None else form)
    r = client.post("/imar-durumu", json=f)
    assert r.status_code == 200, r.text
    job = r.json()["job_id"]
    r = client.post("/dxf-incele", data={"job_id": job}, files={"dosya": ("proje.dxf", dxf or dxf_bytes(), "application/dxf")})
    assert r.status_code == 200, r.text
    inc = r.json()
    if birim:
        assert client.post("/birim-teyit", json={"job_id": job, "birim": birim}).status_code == 200
    r = client.post("/katman-esleme", json={"job_id": job, "esleme": ESLEME_TAM if esleme is None else esleme,
                                             "dxf_onay": dxf_onay, "katman_onay": katman_onay})
    assert r.status_code == 200, r.text
    return job, inc
