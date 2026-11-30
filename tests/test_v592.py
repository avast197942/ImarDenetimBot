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


# ---------------------------------------------------------------- v5.9.2 ek kapsam testleri
from tests.conftest import FORM, dxf_bytes  # noqa: E402


def _belge_yukle(client, job, ad="imar.png"):
    up = client.post(f"/belge/{job}/imar_durumu", files=[("files", (ad, _png_bytes(), "image/png"))])
    assert up.status_code == 200, up.text
    return up.json()["yuklenen"][0]


def test_belge_sil_kayit_adi_dosya_adi_fallback_ve_traversal(client, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "BELGE_DIR", tmp_path / "belgeler")
    job = client.post("/imar-durumu", json=dict(FORM)).json()["job_id"]
    dizin = belgeler._job_dizin(job)

    # 1) kayit_adi ile normal silme: dosya diskten ve belgeler.json'dan gider
    b1 = _belge_yukle(client, job, "a.png")
    yol1 = dizin / b1["kayit_adi"]
    assert yol1.is_file()
    assert belgeler.belge_sil(job, "imar_durumu", b1["id"]) is True
    assert not yol1.exists()
    assert all(k["id"] != b1["id"] for k in belgeler._meta_oku(job))

    # 2) kayit_adi yoksa dosya_adi kullanılır
    b2 = _belge_yukle(client, job, "b.png")
    kayitlar = belgeler._meta_oku(job)
    hedef = next(k for k in kayitlar if k["id"] == b2["id"])
    eski = dizin / hedef["kayit_adi"]
    yeni_ad = "fallback_b.png"
    eski.rename(dizin / yeni_ad)
    hedef.pop("kayit_adi")
    hedef["dosya_adi"] = yeni_ad
    belgeler._meta_yaz(job, kayitlar)
    assert belgeler.belge_sil(job, "imar_durumu", b2["id"]) is True
    assert not (dizin / yeni_ad).exists()

    # 3) path traversal reddi: klasör dışındaki dosya silinmez, kayıt korunur
    disari = tmp_path / "gizli.txt"
    disari.write_text("dokunma")
    b3 = _belge_yukle(client, job, "c.png")
    kayitlar = belgeler._meta_oku(job)
    hedef = next(k for k in kayitlar if k["id"] == b3["id"])
    hedef["kayit_adi"] = "../../gizli.txt"
    belgeler._meta_yaz(job, kayitlar)
    with pytest.raises(belgeler.BelgeHatasi):
        belgeler.belge_sil(job, "imar_durumu", b3["id"])
    assert disari.read_text() == "dokunma"
    assert any(k["id"] == b3["id"] for k in belgeler._meta_oku(job))
    r = client.delete(f"/belge/{job}/imar_durumu/{b3['id']}")
    assert r.status_code == 400
    assert disari.exists()


def test_belge_silme_sonuc_none_ve_kaydet(client, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "BELGE_DIR", tmp_path / "belgeler")
    _onayla_hepsi()
    job, _ = akis(client)
    b = _belge_yukle(client, job)
    assert client.post("/denetle", json={"job_id": job}).status_code == 200
    assert session_store.getir(job)["sonuc"] is not None
    assert client.delete(f"/belge/{job}/imar_durumu/{b['id']}").status_code == 200
    session_store.bellegi_bosalt()  # diske kaydedildiğini doğrula
    assert session_store.getir(job)["sonuc"] is None


def test_katman_oneri_13_rol_normalize_ve_tokenler():
    assert set(katman_oneri.KATMAN_ONERILERI) == set(config.ROLLER)
    assert len(katman_oneri.KATMAN_ONERILERI) == 13
    assert katman_oneri.normalize_metin("BİNA_OTURUMU Çıkma Işıklık") == katman_oneri.normalize_metin("bina_oturumu cikma isiklik")
    assert katman_oneri._tokenlere_ayir("A-PARSEL_Sınır.01") >= {"parsel", "sinir"}
    # issubset: "asma kat" iki token gerektirir; yalnızca "KAT" geçen katman asma_kat olmamalı
    o = katman_oneri.katman_oneri(["KAT_PLANI", "ASMA_KAT", "PARSELASYON", "KADEME_HATTI"])
    assert o.get("asma_kat") == ["ASMA_KAT"]
    assert "PARSELASYON" not in o.get("parsel_siniri", [])  # alt dize değil, token eşleşmesi
    assert o.get("kademe") == ["KADEME_HATTI"]
    import inspect
    kaynak = inspect.getsource(katman_oneri)
    assert "issubset" in kaynak and " & " not in kaynak


def test_katman_oneri_endpoint_dxf_katmanlari(client):
    job, _ = akis(client)
    j = client.get(f"/katman-oneri?job_id={job}").json()
    assert "PARSEL" in j["oneriler"]["parsel_siniri"]
    assert "BINA" in j["oneriler"]["bina_oturumu"]
    assert "YOL" in j["oneriler"]["yol_siniri"]
    assert "OTOPARK" in j["oneriler"]["otopark"]
    # DXF yoksa 400, iş yoksa 404
    j2 = client.post("/imar-durumu", json=dict(FORM)).json()["job_id"]
    assert client.get(f"/katman-oneri?job_id={j2}").status_code == 400
    assert client.get("/katman-oneri?job_id=00000000-0000-4000-8000-000000000000").status_code == 404


@pytest.mark.parametrize("ox,oy,w,h", [(0, 0, 1000, 1000), (500000, 4200000, 1000, 1000), (500000, 4200000, 50, 30)])
def test_dxf_lejand_konumu_buyuk_ve_utm(tmp_path, ox, oy, w, h):
    sonuc = {"sonuclar": [{"kural": "K01", "sonuc": "UYGUN", "olculen": "1", "handle": "P1"}],
             "ozet": {"UYGUN": 1}, "form_onay_uyarisi": "Form onayı verilmedi"}
    dxf_veri = {"katmanlar": {"PARSEL": {"ogeler": [
        {"handle": "P1", "kind": "polygon", "coords": [(ox, oy), (ox + w, oy), (ox + w, oy + h), (ox, oy + h)]}]}}}
    hedef = tmp_path / "r.dxf"
    report_dxf.dxf_rapor_uret(sonuc, dxf_veri, hedef)
    msp = ezdxf.readfile(str(hedef)).modelspace()
    baslik = next(t for t in msp.query("TEXT") if t.dxf.text == "ÖN KONTROL GÖRSEL RAPOR")
    beklenen_x = ox + w - w * 0.28
    assert abs(baslik.dxf.insert.x - beklenen_x) < max(w, h) * 0.02
    # y: maxy - yukseklik*0.04 (etiket metinleri extents'e katılmadan önce hesaplanır)
    assert abs(baslik.dxf.insert.y - (oy + h - h * 0.04)) < max(w, h) * 0.02
    assert baslik.dxf.height == pytest.approx(max(0.4, min(w, h) * 0.007) * 1.3)
    # sabit 80/10 sınırına sıkışmamış olmalı
    assert baslik.dxf.insert.x > 80 or w < 100
    # Form onayı uyarısı korunuyor
    assert any(t.dxf.layer == "IMAR_UYARI" for t in msp.query("TEXT"))
    src = Path(report_dxf.__file__).read_text(encoding="utf-8")
    assert "from ezdxf.bbox import extents" in src and "ext is not None" in src


def test_request_timeout_dxf_incele_408_ve_gecici_dosya_temizligi(client, ortam, monkeypatch):
    job = client.post("/imar-durumu", json=dict(FORM)).json()["job_id"]
    monkeypatch.setattr(config, "REQUEST_TIMEOUT_SN", 0.05)
    orijinal = dxf_parser.dxf_incele

    def yavas(yol):
        time.sleep(0.4)
        return orijinal(yol)

    monkeypatch.setattr(main.dxf_parser, "dxf_incele", yavas)
    r = client.post("/dxf-incele", data={"job_id": job}, files={"dosya": ("p.dxf", dxf_bytes(), "application/dxf")})
    assert r.status_code == 408
    assert "saniye" in r.json()["detail"]
    time.sleep(0.8)  # arka plan iş parçacığı bitince finally geçici dosyayı siler
    up = Path(config.UPLOAD_DIR)
    assert not list(up.glob("*.dxf"))


def test_dxf_yazma_hatasinda_gecici_dosya_silinir(client, monkeypatch):
    job = client.post("/imar-durumu", json=dict(FORM)).json()["job_id"]
    monkeypatch.setattr(config, "DXF_MAX_MB", 0.0001)  # yazma sırasında 413
    r = client.post("/dxf-incele", data={"job_id": job}, files={"dosya": ("p.dxf", dxf_bytes(), "application/dxf")})
    assert r.status_code == 413
    assert not list(Path(config.UPLOAD_DIR).glob("*.dxf"))


def test_disk_kontrol_lifespan_log_ve_endpoint_507(client, monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(config, "BELGE_DIR", tmp_path / "belgeler")
    job = client.post("/imar-durumu", json=dict(FORM)).json()["job_id"]
    monkeypatch.setattr(main.shutil, "disk_usage", lambda _p: SimpleNamespace(total=10**10, used=10**10, free=10 * 1024**2))
    import logging
    with caplog.at_level(logging.WARNING):
        main.disk_kontrol(min_gb=1.0, raise_error=False)
    assert "disk_uyari" in caplog.text
    r = client.post("/dxf-incele", data={"job_id": job}, files={"dosya": ("p.dxf", dxf_bytes(), "application/dxf")})
    assert r.status_code == 507 and "disk" in r.json()["detail"].lower()
    r = client.post(f"/belge/{job}/imar_durumu", files=[("files", ("a.png", _png_bytes(), "image/png"))])
    assert r.status_code == 507
    import inspect
    assert "disk_kontrol(raise_error=False)" in inspect.getsource(main._yasam)


def test_job_lock_buyuk_kucuk_harf_ve_eski_isleri_temizle(ortam, monkeypatch):
    o = session_store.yeni()
    jid = o["job_id"]
    assert isinstance(session_store.job_lock(jid), type(__import__("threading").RLock()))
    assert session_store.job_lock(jid.upper()) is session_store.job_lock(jid)
    monkeypatch.setattr(config, "JOB_TTL_SAAT", -1)
    session_store.eski_isleri_temizle()
    assert jid.lower() not in session_store._job_locks


def test_eszamanli_ayni_job_istekleri_siralanir(client, monkeypatch):
    _onayla_hepsi()
    job, _ = akis(client)
    aktif = {"n": 0, "max": 0}
    orijinal = main.rules_engine.denetle

    def izle(oturum):
        aktif["n"] += 1
        aktif["max"] = max(aktif["max"], aktif["n"])
        time.sleep(0.1)
        try:
            return orijinal(oturum)
        finally:
            aktif["n"] -= 1

    monkeypatch.setattr(main.rules_engine, "denetle", izle)
    idler = [job, job.upper(), job, job.upper()]
    with ThreadPoolExecutor(max_workers=4) as ex:
        sonuclar = list(ex.map(lambda j: client.post("/denetle", json={"job_id": j}).status_code, idler))
    assert sonuclar == [200, 200, 200, 200]
    assert aktif["max"] == 1  # aynı job için denetim asla paralel çalışmaz
