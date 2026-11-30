"""v5.9.2 testleri: belge silme, katman öneri, DXF lejand ölçekleme + çoklu handle, timeout, disk kontrolü, job lock."""
from __future__ import annotations

import io
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import ezdxf
import pytest
from PIL import Image

from app import belgeler, config, dxf_parser, katman_oneri, main, report_dxf, session_store
from tests.test_kabul import _onayla_hepsi, akis


def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (60, 60), (240, 240, 240)).save(buf, format="PNG")
    return buf.getvalue()


def test_belge_silme_ve_denetim_gecersizlestirme(client, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "BELGE_DIR", tmp_path / "belgeler")
    _onayla_hepsi()
    job, _ = akis(client)
    assert client.post("/denetle", json={"job_id": job}).status_code == 200

    up = client.post(
        f"/belge/{job}/imar_durumu",
        files=[("files", ("imar.png", _png_bytes(), "image/png"))],
    )
    assert up.status_code == 200
    dosya_id = up.json()["yuklenen"][0]["id"]

    # Denetimi yeniden çalıştır, sonra belgeyi sil
    assert client.post("/denetle", json={"job_id": job}).status_code == 200
    d = client.delete(f"/belge/{job}/imar_durumu/{dosya_id}")
    assert d.status_code == 200
    assert d.json() == {"ok": True, "denetim_yenilenmeli": True}

    # Eski rapor geçersizleşmiş olmalı
    assert client.get(f"/rapor/{job}/pdf").status_code == 400
    # Tekrar silinmeye çalışıldığında 404
    assert client.delete(f"/belge/{job}/imar_durumu/{dosya_id}").status_code == 404
    # Geçersiz tip -> 400
    assert client.delete(f"/belge/{job}/gecersiz_tip/{dosya_id}").status_code == 400
    # Liste boş olmalı
    assert client.get(f"/belge/{job}").json()["toplam"] == 0


def test_katman_oneri_issubset_ve_endpoint(client):
    oneriler = katman_oneri.katman_oneri([
        "PARSEL_SINIR",
        "KBB_PARSEL",
        "A-DOOR",
        "A-AREA",
        "BİNA_OTURUM",
        "BB_DAIRE",
        "YOL_SINIRI",
        "OTOPARK_ALANI",
    ])
    assert "PARSEL_SINIR" in oneriler["parsel_siniri"]
    assert "A-DOOR" not in oneriler.get("parsel_siniri", [])
    assert "KBB_PARSEL" not in oneriler.get("bagimsiz_bolum", [])
    assert "BB_DAIRE" in oneriler["bagimsiz_bolum"]
    assert "BİNA_OTURUM" in oneriler["bina_oturumu"]
    assert "YOL_SINIRI" in oneriler["yol_siniri"]
    assert "OTOPARK_ALANI" in oneriler["otopark"]

    job, _ = akis(client)
    r = client.get(f"/katman-oneri?job_id={job}")
    assert r.status_code == 200
    assert r.json()["job_id"] == job
    assert isinstance(r.json()["oneriler"], dict)


def test_dxf_lejand_olcekleme_ve_coklu_handle_onceligi(tmp_path):
    sonuc = {
        "sonuclar": [
            {"kural": "K04", "sonuc": "HATA", "olculen": "0.55", "handle": "H1, H2"},
            {"kural": "K05", "sonuc": "UYGUN", "olculen": "1.20", "handle": "H1"},
        ],
        "ozet": {"UYGUN": 1, "HATA": 1, "MANUEL KONTROL": 0},
    }
    # Büyük mm koordinatlı çizim (10000 x 10000)
    dxf_veri = {
        "katmanlar": {
            "BINA": {
                "ogeler": [
                    {"handle": "H1", "kind": "polygon", "coords": [(0, 0), (10000, 0), (10000, 10000), (0, 10000)]},
                    {"handle": "H2", "kind": "polygon", "coords": [(12000, 0), (20000, 0), (20000, 8000), (12000, 8000)]},
                ]
            }
        }
    }
    hedef = tmp_path / "rapor.dxf"
    report_dxf.dxf_rapor_uret(sonuc, dxf_veri, hedef)
    doc = ezdxf.readfile(str(hedef))
    msp = doc.modelspace()

    # H1 hem HATA hem UYGUN'da geçiyor; HATA öncelikli olmalı (IMAR_HATA)
    polyler = list(msp.query("LWPOLYLINE"))
    assert len(polyler) == 2
    assert all(p.dxf.layer == "IMAR_HATA" for p in polyler)

    # Lejand metni ölçekli olmalı (sabit 1.8 değil, büyük çizime göre >> 10)
    lejand = [t for t in msp.query("TEXT") if t.dxf.layer == "IMAR_LEJAND"]
    assert lejand
    assert lejand[0].dxf.height > 20.0
    assert lejand[0].dxf.insert.x > 1000.0


def test_request_timeout_denetle(client, monkeypatch):
    _onayla_hepsi()
    job, _ = akis(client)
    monkeypatch.setattr(config, "REQUEST_TIMEOUT_SN", 0.05)

    def yavas_denetle(_oturum):
        time.sleep(0.25)
        return {}

    monkeypatch.setattr(main.rules_engine, "denetle", yavas_denetle)
    r = client.post("/denetle", json={"job_id": job})
    assert r.status_code == 408


def test_disk_kontrolu(monkeypatch):
    monkeypatch.setattr(main.shutil, "disk_usage", lambda _p: SimpleNamespace(total=10**10, used=9 * 10**9, free=200 * 1024**2))
    # raise_error=False -> hata fırlatmaz
    main.disk_kontrol(min_gb=1.0, raise_error=False)
    # raise_error=True -> HTTP 507
    with pytest.raises(main.HTTPException) as exc:
        main.disk_kontrol(min_gb=1.0, raise_error=True)
    assert exc.value.status_code == 507


def test_concurrent_job_lock_ve_temizlik():
    o = session_store.yeni()
    jid = o["job_id"]
    l1 = session_store.job_lock(jid)
    l2 = session_store.job_lock(jid.upper())
    assert l1 is l2
    # RLock aynı thread'de tekrar alınabilir
    with l1:
        with l2:
            pass

    sayac = []

    def islem(i: int):
        with session_store.job_lock(jid):
            sayac.append(i)

    with ThreadPoolExecutor(max_workers=4) as ex:
        list(ex.map(islem, range(8)))
    assert len(sayac) == 8

    session_store.sil(jid)
    assert jid.lower() not in session_store._job_locks
