"""ImarDenetimBot FastAPI uygulaması. Yalnızca 127.0.0.1:8000, tek worker."""
from __future__ import annotations

import gc
import logging
import os
import tempfile
import uuid
from contextlib import asynccontextmanager
from datetime import date
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator
from starlette.background import BackgroundTask

from . import config, dxf_parser, rules_engine, rules_store, session_store
from .report_excel import excel_uret
from .report_pdf import font_sec, pdf_uret


def _log_kur() -> logging.Logger:
    lg = logging.getLogger("imar")
    if not lg.handlers:
        Path(config.LOG_DIR).mkdir(parents=True, exist_ok=True)
        h = RotatingFileHandler(Path(config.LOG_DIR) / "app.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        lg.addHandler(h)
        lg.setLevel(logging.INFO)
    return lg


log = _log_kur()
@asynccontextmanager
async def _yasam(_app):
    Path(config.UPLOAD_DIR).mkdir(parents=True, exist_ok=True)
    Path(config.JOBS_DIR).mkdir(parents=True, exist_ok=True)
    silinen = session_store.eski_isleri_temizle()
    log.info("baslangic surum=%s ram_esik=%s eski_is_silinen=%s", config.VERSION, config.RAM_ESIK, silinen)
    yield
    session_store.bellegi_bosalt()
    gc.collect()


app = FastAPI(title="ImarDenetimBot", version=config.VERSION, docs_url="/docs", redoc_url=None, lifespan=_yasam)


# ------------------------------------------------------------------ yardımcılar
def _ram_kontrol() -> None:
    r = config.ram_durumu()
    if r["asildi"]:
        gc.collect()
        r = config.ram_durumu()
        if r["asildi"]:
            log.warning("ram_red kullanilan=%s esik=%s", r["kullanilan_yuzde"], r["esik_yuzde"])
            raise HTTPException(503, f"Bellek kullanımı %{r['kullanilan_yuzde']:.0f} (eşik %{r['esik_yuzde']:.0f}). "
                                     "Diğer programları kapatıp tekrar deneyin.")


def _oturum(job_id: str | None) -> dict[str, Any]:
    if not job_id:
        raise HTTPException(400, "job_id gerekli. Önce İmar Durumu Formu'nu kaydedin.")
    try:
        return session_store.getir(job_id)
    except session_store.JobNotFound:
        raise HTTPException(404, "job_id bulunamadı veya süresi doldu.") from None


@app.exception_handler(Exception)
async def _genel_hata(request: Request, exc: Exception):  # noqa: ARG001
    log.error("beklenmeyen_hata yol=%s tip=%s", request.url.path, type(exc).__name__)
    return JSONResponse(status_code=500, content={"detail": f"Beklenmeyen hata ({type(exc).__name__}). Uygulama çalışmaya devam ediyor."})


# ------------------------------------------------------------------ modeller
class BagimsizBolum(BaseModel):
    tur: Literal["konut", "ofis", "buro", "dukkan", "ticaret"] = "konut"
    alan_m2: float = Field(gt=0)


class ImarDurumu(BaseModel):
    job_id: str | None = None
    ada_parsel: str | None = Field(default=None, max_length=60)
    parsel_alani_m2: float = Field(gt=0)
    yol_genisligi_m: float = Field(gt=0)
    nizam: Literal["ayrik", "bitisik", "blok_basi"]
    kullanim: Literal["konut", "ticaret", "karma"]
    emsal: float | None = Field(default=None, ge=0)
    taks: float | None = Field(default=None, ge=0, le=1)
    on_bahce_m: float | None = Field(default=None, ge=0)
    yan_bahce_m: float | None = Field(default=None, ge=0)
    arka_bahce_m: float | None = Field(default=None, ge=0)
    plan_kat_adedi: int | None = Field(default=None, ge=1)
    proje_kat_adedi: int = Field(ge=1, le=60)
    bina_yuksekligi_m: float | None = Field(default=None, ge=0)
    basvuru_tarihi: date
    insaat_basladi: bool = False
    toplam_emsal_alani_m2: float | None = Field(default=None, ge=0)
    zemin_kat_yuksekligi_m: float | None = Field(default=None, ge=0)
    normal_kat_yuksekligi_m: float | None = Field(default=None, ge=0)
    bodrum_kat_yuksekligi_m: float | None = Field(default=None, ge=0)
    asma_kat_var: bool = False
    asma_kat_ic_yukseklik_m: float | None = Field(default=None, ge=0)
    kademe_var: bool = False
    kademe_cephe_m: float | None = Field(default=None, ge=0)
    kademe_yuksekligi_m: float | None = Field(default=None, ge=0)
    kapici_dairesi: Literal["yok", "bina_ici", "bina_disi"] = "yok"
    otopark_sayisi_beyan: int | None = Field(default=None, ge=0)
    bagimsiz_bolumler: list[BagimsizBolum] = Field(default_factory=list)
    form_onay: bool = False


class BirimTeyit(BaseModel):
    job_id: str
    birim: Literal["mm", "cm", "m"]


class KatmanEsleme(BaseModel):
    job_id: str
    esleme: dict[str, list[str]]
    birim: Literal["mm", "cm", "m"] | None = None
    dxf_onay: bool = False
    katman_onay: bool = False

    @field_validator("esleme")
    @classmethod
    def _roller(cls, v: dict[str, list[str]]) -> dict[str, list[str]]:
        bilinmeyen = [r for r in v if r not in config.ROLLER]
        if bilinmeyen:
            raise ValueError(f"Bilinmeyen rol(ler): {', '.join(bilinmeyen)}")
        return {k: [str(x) for x in lst if str(x).strip()] for k, lst in v.items()}


class JobIstek(BaseModel):
    job_id: str | None = None


class KuralOnay(BaseModel):
    onaylanan_kodlar: list[str]
    mevzuat_teyit: bool = False
    onay_beyani: bool = False


class MevzuatDurum(BaseModel):
    kayit_id: str
    durum: str


# ------------------------------------------------------------------ sayfalar
@app.get("/", response_class=HTMLResponse)
def ana_sayfa() -> HTMLResponse:
    html = (Path(config.STATIC_DIR) / "index.html").read_text(encoding="utf-8")
    return HTMLResponse(html)


@app.get("/health")
def saglik() -> dict[str, Any]:
    try:
        aktif = rules_store.aktif_kurallar()
        kural = {"dosya": aktif["dosya"], "onayli": aktif["onayli"], "sha256": aktif["sha256"]}
    except FileNotFoundError as e:
        kural = {"hata": str(e)}
    try:
        font = font_sec()["ad"]
    except FileNotFoundError:
        font = "YOK"
    return {"durum": "ok", "surum": config.VERSION, "ram": config.ram_durumu(), "kurallar": kural, "pdf_font": font,
            "workers": 1, "adres": f"http://{config.HOST}:{config.PORT}"}


# ------------------------------------------------------------------ iş akışı
@app.post("/imar-durumu")
def imar_durumu(veri: ImarDurumu) -> dict[str, Any]:
    if veri.job_id:
        oturum = _oturum(veri.job_id)
    else:
        oturum = session_store.yeni()
    form = veri.model_dump(mode="json", exclude={"job_id", "form_onay"})
    oturum.update(form=form, form_onay=bool(veri.form_onay), sonuc=None)
    session_store.kaydet(oturum)
    yur, neden = rules_engine.yururluk_kontrol(form)
    log.info("imar_durumu job=%s onay=%s", oturum["job_id"], veri.form_onay)
    return {"job_id": oturum["job_id"], "form_onay": oturum["form_onay"], "yururluk_tum_manuel": yur, "yururluk_notu": neden}


@app.post("/dxf-incele")
async def dxf_incele(job_id: str = Form(...), dosya: UploadFile = File(...)) -> JSONResponse:
    oturum = _oturum(job_id)
    ad = (dosya.filename or "").lower()
    if ad.endswith(".dwg"):
        raise HTTPException(400, "DWG desteklenmez. Projeyi CAD programında DXF olarak kaydedip yükleyin.")
    if not ad.endswith(".dxf"):
        raise HTTPException(400, "Yalnızca .dxf uzantılı dosyalar kabul edilir.")
    _ram_kontrol()
    Path(config.UPLOAD_DIR).mkdir(parents=True, exist_ok=True)
    gecici = Path(config.UPLOAD_DIR) / f"{oturum['job_id']}_{uuid.uuid4().hex}.dxf"
    boyut = 0
    try:
        with gecici.open("wb") as f:
            while True:
                parca = await dosya.read(1024 * 1024)
                if not parca:
                    break
                boyut += len(parca)
                if boyut > config.DXF_MAX_MB * 1024 * 1024:
                    raise HTTPException(413, f"DXF {config.DXF_MAX_MB:.0f} MB sınırını aşıyor. Sadeleştirilmiş DXF yükleyin.")
                f.write(parca)
        uyarilar = []
        mb = boyut / (1024 * 1024)
        if mb > config.DXF_UYARI_MB:
            uyarilar.append(f"DXF {mb:.1f} MB: büyük dosya. Yalnızca vaziyet/kat planı katmanlarını içeren sadeleştirilmiş DXF önerilir.")
        try:
            sonuc = dxf_parser.dxf_incele(gecici)
        except dxf_parser.DxfOkumaHatasi as e:
            oturum.update(dxf={"durum": "OKUNAMADI", "hata": str(e), "katmanlar": {}, "okunamayan": [], "notlar": []},
                          dxf_onay=False, katman_onay=False, katman_esleme={}, birim=None, birim_teyit=False, sonuc=None)
            session_store.kaydet(oturum)
            log.info("dxf_okunamadi job=%s", oturum["job_id"])
            return JSONResponse(status_code=422, content={
                "job_id": oturum["job_id"], "hata": str(e), "sonuc": config.SONUC_MANUEL,
                "aciklama": "DXF okunamadı; tüm geometrik kontroller MANUEL KONTROL'e düşer. Geometrik denetim için okunabilir DXF yükleyin.",
            })
        sonuc["durum"] = "OKUNDU"
        birim = sonuc["birim"]
        otomatik_birim = None if birim["birim_teyidi_gerekli"] else birim["tespit_edilen_birim"]
        oturum.update(dxf=sonuc, dxf_onay=False, katman_onay=False, katman_esleme={}, sonuc=None,
                      birim=otomatik_birim, birim_teyit=otomatik_birim is not None)
        session_store.kaydet(oturum)
        log.info("dxf_incele job=%s oge=%s okunamayan=%s birim_teyit_gerekli=%s", oturum["job_id"], sonuc["toplam_oge"],
                 len(sonuc["okunamayan"]), birim["birim_teyidi_gerekli"])
        return JSONResponse({
            "job_id": oturum["job_id"],
            "dxf_surumu": sonuc["dxf_surumu"],
            "boyut_mb": round(mb, 2),
            "uyarilar": uyarilar,
            "birim": birim,
            "birim_teyidi_gerekli": birim["birim_teyidi_gerekli"],
            "katmanlar": dxf_parser.katman_ozeti(sonuc),
            "okunamayan": sonuc["okunamayan"][:500],
            "okunamayan_sayisi": len(sonuc["okunamayan"]),
            "notlar": sonuc["notlar"],
            "roller": config.ROLLER,
        })
    finally:
        # Yüklenen DXF ayrıştırma biter bitmez silinir (uploads temizliği)
        try:
            if gecici.exists():
                gecici.unlink()
        except OSError:
            log.warning("upload_silinemedi job=%s", oturum["job_id"])
        await dosya.close()
        gc.collect()


@app.post("/birim-teyit")
def birim_teyit(veri: BirimTeyit) -> dict[str, Any]:
    oturum = _oturum(veri.job_id)
    if not oturum.get("dxf") or oturum["dxf"].get("durum") != "OKUNDU":
        raise HTTPException(400, "Önce okunabilir bir DXF yükleyin.")
    oturum.update(birim=veri.birim, birim_teyit=True, sonuc=None)
    session_store.kaydet(oturum)
    return {"job_id": oturum["job_id"], "birim": veri.birim, "birim_teyit": True}


@app.post("/katman-esleme")
def katman_esleme(veri: KatmanEsleme) -> dict[str, Any]:
    oturum = _oturum(veri.job_id)
    dxf = oturum.get("dxf")
    if not dxf or dxf.get("durum") != "OKUNDU":
        raise HTTPException(400, "Önce okunabilir bir DXF yükleyin.")
    mevcut = set(dxf["katmanlar"].keys())
    yok = sorted({k for lst in veri.esleme.values() for k in lst if k not in mevcut})
    if yok:
        raise HTTPException(400, f"DXF'te olmayan katman(lar): {', '.join(yok)}")
    if veri.birim:
        oturum.update(birim=veri.birim, birim_teyit=True)
    esleme = {k: v for k, v in veri.esleme.items() if v}
    oturum.update(katman_esleme=esleme, dxf_onay=bool(veri.dxf_onay), katman_onay=bool(veri.katman_onay) and bool(esleme), sonuc=None)
    session_store.kaydet(oturum)
    eslenmeyen = [r for r in config.ROLLER if r not in esleme]
    return {"job_id": oturum["job_id"], "eslenen_roller": sorted(esleme), "eslenmeyen_roller": eslenmeyen,
            "dxf_onay": oturum["dxf_onay"], "katman_onay": oturum["katman_onay"], "birim": oturum.get("birim"),
            "birim_teyit": oturum.get("birim_teyit"),
            "not": "Eşlenmeyen rollere bağlı geometrik kurallar MANUEL KONTROL olur."}


@app.post("/denetle")
def denetle(veri: JobIstek) -> dict[str, Any]:
    oturum = _oturum(veri.job_id)
    eksik = []
    if not oturum.get("form") or not oturum.get("form_onay"):
        eksik.append("İmar durumu formu onaylanmadı")
    if not oturum.get("dxf") or oturum["dxf"].get("durum") != "OKUNDU":
        eksik.append("Okunabilir DXF yüklenmedi")
    elif not oturum.get("dxf_onay"):
        eksik.append("DXF inceleme sonucu onaylanmadı")
    if oturum.get("dxf") and oturum["dxf"].get("durum") == "OKUNDU" and not oturum.get("birim_teyit"):
        eksik.append("$INSUNITS belirsiz/şüpheli; birim (mm/cm/m) teyidi yapılmadı")
    if not oturum.get("katman_esleme") or not oturum.get("katman_onay"):
        eksik.append("Katman eşlemesi yapılmadı/onaylanmadı")
    if eksik:
        raise HTTPException(400, "FORM ONAYI KİLİDİ: " + "; ".join(eksik) + ".")
    _ram_kontrol()
    try:
        sonuc = rules_engine.denetle(oturum)
    finally:
        gc.collect()
    oturum["sonuc"] = sonuc
    session_store.kaydet(oturum)
    log.info("denetle job=%s kapsam=%s ozet=%s", oturum["job_id"], sonuc["kapsam_orani"], sonuc["ozet"])
    return sonuc


def _rapor_sonuc(job_id: str) -> dict[str, Any]:
    oturum = _oturum(job_id)
    if not oturum.get("sonuc"):
        raise HTTPException(400, "Bu iş için denetim yapılmadı. Önce /denetle çalıştırın.")
    return oturum["sonuc"]


def _sil(p: str) -> None:
    try:
        Path(p).unlink(missing_ok=True)
    except OSError:
        pass
    gc.collect()


@app.get("/rapor/{job_id}/pdf")
def rapor_pdf(job_id: str) -> FileResponse:
    sonuc = _rapor_sonuc(job_id)
    _ram_kontrol()
    fd, yol = tempfile.mkstemp(suffix=".pdf", prefix="rapor_")
    os.close(fd)
    bilgi = pdf_uret(sonuc, Path(yol))
    return FileResponse(yol, media_type="application/pdf", filename=f"on_kontrol_{job_id[:8]}.pdf",
                        headers={"X-PDF-Font": bilgi["font"]}, background=BackgroundTask(_sil, yol))


@app.get("/rapor/{job_id}/excel")
def rapor_excel(job_id: str) -> FileResponse:
    sonuc = _rapor_sonuc(job_id)
    _ram_kontrol()
    fd, yol = tempfile.mkstemp(suffix=".xlsx", prefix="rapor_")
    os.close(fd)
    excel_uret(sonuc, Path(yol))
    return FileResponse(yol, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        filename=f"on_kontrol_{job_id[:8]}.xlsx", background=BackgroundTask(_sil, yol))


@app.get("/is/{job_id}")
def is_durumu(job_id: str) -> dict[str, Any]:
    o = _oturum(job_id)
    return {"job_id": o["job_id"], "form_onay": o["form_onay"], "dxf_durum": (o.get("dxf") or {}).get("durum"),
            "dxf_onay": o["dxf_onay"], "birim": o.get("birim"), "birim_teyit": o.get("birim_teyit"),
            "katman_esleme": o.get("katman_esleme"), "katman_onay": o["katman_onay"], "denetlendi": bool(o.get("sonuc"))}


# ------------------------------------------------------------------ kurallar / mevzuat
@app.get("/kurallar")
def kurallar() -> dict[str, Any]:
    try:
        aktif = rules_store.aktif_kurallar()
    except FileNotFoundError as e:
        raise HTTPException(500, str(e)) from None
    return {"dosya": aktif["dosya"], "onayli": aktif["onayli"], "sha256": aktif["sha256"],
            "onay_durumu": "KULLANICI_ONAYLI" if aktif["onayli"] else "ONAY_BEKLIYOR", "icerik": aktif["icerik"]}


@app.get("/kurallar/taslak")
def kurallar_taslak() -> dict[str, Any]:
    return {"dosya": config.TASLAK_DOSYA, "sha256": rules_store.sha256(config.TASLAK_DOSYA), "icerik": rules_store.taslak()}


@app.post("/kurallar/onay")
def kurallar_onay(veri: KuralOnay) -> dict[str, Any]:
    if not veri.onay_beyani:
        raise HTTPException(400, "Onay beyanı işaretlenmeden kurallar.json oluşturulmaz.")
    try:
        aktif = rules_store.kurallari_onayla(veri.onaylanan_kodlar, veri.mevzuat_teyit)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    log.info("kurallar_onay kod_sayisi=%s mevzuat_teyit=%s", len(veri.onaylanan_kodlar), veri.mevzuat_teyit)
    return {"dosya": aktif["dosya"], "onayli": aktif["onayli"], "sha256": aktif["sha256"]}


@app.post("/kurallar/onay-geri-al")
def kurallar_onay_geri_al() -> dict[str, Any]:
    rules_store.onayi_geri_al()
    log.info("kurallar_onay_geri_alindi")
    return {"durum": "kurallar.json silindi; taslak aktif (tüm kurallar MANUEL)."}


@app.get("/mevzuat")
def mevzuat() -> dict[str, Any]:
    m = rules_store.mevzuat()
    return {**m, "otomatik_yaslanma": False}


@app.post("/mevzuat/durum")
def mevzuat_durum(veri: MevzuatDurum) -> dict[str, Any]:
    try:
        return rules_store.mevzuat_durum_degistir(veri.kayit_id, veri.durum)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
