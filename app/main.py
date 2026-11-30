"""ImarDenetimBot FastAPI uygulaması. Yalnızca 127.0.0.1:8000, tek worker."""
from __future__ import annotations

import asyncio
import gc
import logging
import os
import re
import shutil
import tempfile
import uuid
from contextlib import asynccontextmanager
from datetime import date
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator
from starlette.background import BackgroundTask

from . import belgeler, config, dxf_parser, katman_oneri, ocr_okuyucu, rules_engine, rules_store, session_store
from .report_excel import excel_uret
from .report_pdf import font_sec, pdf_uret
from .report_dxf import dxf_rapor_uret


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
    disk_kontrol(raise_error=False)
    log.info("baslangic surum=%s ram_esik=%s eski_is_silinen=%s", config.VERSION, config.RAM_ESIK, silinen)
    yield
    session_store.bellegi_bosalt()
    gc.collect()


app = FastAPI(title="ImarDenetimBot", version=config.VERSION, docs_url="/docs", redoc_url=None, lifespan=_yasam)


# ------------------------------------------------------------------ yardımcılar
def disk_kontrol(min_gb: float | None = None, raise_error: bool = True) -> None:
    """Boş disk alanını kontrol eder; eşiğin altındaysa log yazar veya HTTP 507 fırlatır."""
    esik = config.DISK_MIN_GB if min_gb is None else min_gb
    try:
        usage = shutil.disk_usage(config.BASE_DIR)
        bos_gb = usage.free / (1024 ** 3)
        if bos_gb < esik:
            msg = f"Yetersiz disk alanı: {bos_gb:.1f} GB (en az {esik:.1f} GB gerekli)."
            if raise_error:
                raise HTTPException(507, msg)
            log.warning("disk_uyari bos_gb=%.2f min_gb=%.2f", bos_gb, esik)
    except OSError:
        pass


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


# Boş string / null / yalnızca boşluk gelen sayısal ve tarih alanları None kabul edilir (form kaydı asla bu yüzden düşmez).
_BOSALABILIR_SAYI = ("parsel_alani_m2", "yol_genisligi_m", "emsal", "taks", "on_bahce_m", "yan_bahce_m", "arka_bahce_m",
                     "bina_yuksekligi_m", "toplam_emsal_alani_m2", "zemin_kat_yuksekligi_m", "normal_kat_yuksekligi_m",
                     "bodrum_kat_yuksekligi_m", "asma_kat_ic_yukseklik_m", "kademe_cephe_m", "kademe_yuksekligi_m")
_BOSALABILIR_TAM = ("plan_kat_adedi", "proje_kat_adedi", "otopark_sayisi_beyan")


def _bos_mu(v: Any) -> bool:
    return v is None or (isinstance(v, str) and not v.strip())


def _sayi_metni(v: Any) -> Any:
    """'720,25' -> '720.25', '1.250,5' -> '1250.5', ' 12 ' -> '12'. Sayı değilse olduğu gibi bırakır (Pydantic doğrular)."""
    if not isinstance(v, str):
        return v
    t = v.strip().replace(" ", "").replace("\u00a0", "")
    if "," in t and "." in t:
        t = t.replace(".", "").replace(",", ".") if t.rfind(",") > t.rfind(".") else t.replace(",", "")
    elif "," in t:
        t = t.replace(",", ".") if t.count(",") == 1 else t
    return t


class ImarDurumu(BaseModel):
    job_id: str | None = None
    ada_parsel: str | None = Field(default=None, max_length=60)
    parsel_alani_m2: Optional[float] = Field(default=None, gt=0)
    yol_genisligi_m: Optional[float] = Field(default=None, gt=0)
    # Nizam ve Kullanım denetim için zorunludur; form bunlar boşken de kaydedilebilir, /denetle açık Türkçe 400 verir.
    nizam: Optional[Literal["ayrik", "bitisik", "blok_basi"]] = None
    kullanim: Optional[Literal["konut", "ticaret", "karma"]] = None
    emsal: float | None = Field(default=None, ge=0)
    taks: float | None = Field(default=None, ge=0, le=1)
    on_bahce_m: float | None = Field(default=None, ge=0)
    yan_bahce_m: float | None = Field(default=None, ge=0)
    arka_bahce_m: float | None = Field(default=None, ge=0)
    plan_kat_adedi: int | None = Field(default=None, ge=1)
    proje_kat_adedi: Optional[int] = Field(default=None, ge=1, le=60)
    bina_yuksekligi_m: float | None = Field(default=None, ge=0)
    basvuru_tarihi: Optional[date] = None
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

    @field_validator(*_BOSALABILIR_SAYI, mode="before")
    @classmethod
    def _bos_sayi(cls, v: Any) -> Any:
        return None if _bos_mu(v) else _sayi_metni(v)

    @field_validator(*_BOSALABILIR_TAM, mode="before")
    @classmethod
    def _bos_tam(cls, v: Any) -> Any:
        if _bos_mu(v):
            return None
        v = _sayi_metni(v)
        if isinstance(v, str):
            try:
                f = float(v)
                return int(f) if f.is_integer() else v
            except ValueError:
                return v
        return v

    @field_validator("basvuru_tarihi", mode="before")
    @classmethod
    def _bos_tarih(cls, v: Any) -> Any:
        if _bos_mu(v):
            return None
        if isinstance(v, str):
            t = v.strip()
            m = re.fullmatch(r"(\d{1,2})[./-](\d{1,2})[./-](\d{4})", t)  # 01.06.2026 (TR biçimi) -> 2026-06-01
            if m:
                return f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
            return t
        return v

    @field_validator("ada_parsel", "job_id", mode="before")
    @classmethod
    def _bos_metin(cls, v: Any) -> Any:
        return None if _bos_mu(v) else v

    @field_validator("insaat_basladi", "asma_kat_var", "kademe_var", "form_onay", mode="before")
    @classmethod
    def _bos_bool(cls, v: Any) -> Any:
        return False if _bos_mu(v) else v

    @field_validator("kapici_dairesi", mode="before")
    @classmethod
    def _bos_kapici(cls, v: Any) -> Any:
        return "yok" if _bos_mu(v) else v

    @field_validator("bagimsiz_bolumler", mode="before")
    @classmethod
    def _bos_bb(cls, v: Any) -> Any:
        return [] if v is None else v

    @field_validator("nizam", "kullanim", mode="before")
    @classmethod
    def _zorunlu_secim(cls, v: Any) -> Any:
        if _bos_mu(v):
            return None
        return v.strip() if isinstance(v, str) else v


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
    try:
        m = ocr_okuyucu.motor_durumu()
        ocr = {k: m.get(k) for k in ("ocr_hazir", "tesseract", "diller", "tur_eng", "pytesseract", "pymupdf", "pdfplumber",
                                     "pillow", "dis_servis")}
    except Exception as e:  # noqa: BLE001
        ocr = {"ocr_hazir": False, "hata": type(e).__name__}
    return {"durum": "ok", "surum": config.VERSION, "ram": config.ram_durumu(), "kurallar": kural, "pdf_font": font,
            "workers": 1, "adres": f"http://{config.HOST}:{config.PORT}", "ocr": ocr}


# ------------------------------------------------------------------ iş akışı
@app.post("/imar-durumu")
def imar_durumu(veri: ImarDurumu) -> dict[str, Any]:
    if veri.job_id:
        _oturum(veri.job_id)  # iş yoksa 404
        jid = veri.job_id
    else:
        jid = session_store.yeni()["job_id"]
    with session_store.job_lock(jid):
        oturum = _oturum(jid)
        form = veri.model_dump(mode="json", exclude={"job_id", "form_onay"})
        oturum.update(form=form, form_onay=bool(veri.form_onay), sonuc=None)
        session_store.kaydet(oturum)
    yur, neden = rules_engine.yururluk_kontrol(form)
    log.info("imar_durumu job=%s onay=%s", oturum["job_id"], veri.form_onay)
    return {"job_id": oturum["job_id"], "form_onay": oturum["form_onay"], "yururluk_tum_manuel": yur, "yururluk_notu": neden}


def _dxf_incele_sync(gecici: Path) -> dict[str, Any]:
    """DXF dosyasını ayrıştırır ve geçici dosyayı yalnızca bu fonksiyonun finally bloğunda siler."""
    try:
        return dxf_parser.dxf_incele(gecici)
    finally:
        try:
            gecici.unlink(missing_ok=True)
        except OSError:
            log.warning("upload_silinemedi")
        gc.collect()


@app.post("/dxf-incele")
async def dxf_incele(job_id: str = Form(...), dosya: UploadFile = File(...)) -> JSONResponse:
    oturum = _oturum(job_id)
    ad = (dosya.filename or "").lower()
    if ad.endswith(".dwg"):
        raise HTTPException(400, "DWG desteklenmez. Projeyi CAD programında DXF olarak kaydedip yükleyin.")
    if not ad.endswith(".dxf"):
        raise HTTPException(400, "Yalnızca .dxf uzantılı dosyalar kabul edilir.")
    disk_kontrol(raise_error=True)
    _ram_kontrol()
    Path(config.UPLOAD_DIR).mkdir(parents=True, exist_ok=True)
    gecici = Path(config.UPLOAD_DIR) / f"{oturum['job_id']}_{uuid.uuid4().hex}.dxf"
    boyut = 0
    try:
        try:
            with gecici.open("wb") as f:
                while True:
                    parca = await dosya.read(1024 * 1024)
                    if not parca:
                        break
                    boyut += len(parca)
                    if boyut > config.DXF_MAX_MB * 1024 * 1024:
                        raise HTTPException(
                            413,
                            f"DXF {config.DXF_MAX_MB:.0f} MB üst sınırını aşıyor; dosya reddedildi. Sadeleştirilmiş DXF yükleyin.",
                        )
                    f.write(parca)
        except BaseException:
            gecici.unlink(missing_ok=True)
            raise

        uyarilar = []
        mb = boyut / (1024 * 1024)
        if mb > config.DXF_UYARI_MB:
            uyarilar.append(f"UYARI: DXF {mb:.1f} MB ({config.DXF_UYARI_MB:.0f} MB uyarı eşiğinin üzerinde; üst sınır "
                            f"{config.DXF_MAX_MB:.0f} MB). Yükleme kabul edildi; işlem yavaş olabilir. Yalnızca vaziyet/kat planı "
                            "katmanlarını içeren sadeleştirilmiş DXF önerilir.")
        try:
            sonuc = await asyncio.wait_for(
                asyncio.to_thread(_dxf_incele_sync, gecici),
                timeout=config.REQUEST_TIMEOUT_SN,
            )
        except asyncio.TimeoutError:
            log.warning("dxf_timeout job=%s", oturum["job_id"])
            raise HTTPException(408, f"DXF işleme {int(config.REQUEST_TIMEOUT_SN)} saniyede tamamlanamadı.") from None
        except dxf_parser.DxfOkumaHatasi as e:
            with session_store.job_lock(oturum["job_id"]):
                oturum = _oturum(oturum["job_id"])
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
        with session_store.job_lock(oturum["job_id"]):
            oturum = _oturum(oturum["job_id"])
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
            "uyari": bool(uyarilar),
            "boyut_limit_mb": {"uyari": config.DXF_UYARI_MB, "maksimum": config.DXF_MAX_MB},
            "birim": birim,
            "birim_teyidi_gerekli": birim["birim_teyidi_gerekli"],
            "katmanlar": dxf_parser.katman_ozeti(sonuc),
            "okunamayan": sonuc["okunamayan"][:500],
            "okunamayan_sayisi": len(sonuc["okunamayan"]),
            "notlar": sonuc["notlar"],
            "roller": config.ROLLER,
        })
    finally:
        await dosya.close()
        gc.collect()


@app.post("/birim-teyit")
def birim_teyit(veri: BirimTeyit) -> dict[str, Any]:
    with session_store.job_lock(veri.job_id):
        oturum = _oturum(veri.job_id)
        if not oturum.get("dxf") or oturum["dxf"].get("durum") != "OKUNDU":
            raise HTTPException(400, "Önce okunabilir bir DXF yükleyin.")
        oturum.update(birim=veri.birim, birim_teyit=True, sonuc=None)
        session_store.kaydet(oturum)
        return {"job_id": oturum["job_id"], "birim": veri.birim, "birim_teyit": True}


@app.get("/katman-oneri")
def katman_onerileri(job_id: str) -> dict[str, Any]:
    oturum = _oturum(job_id)
    dxf = oturum.get("dxf")
    if not dxf or dxf.get("durum") != "OKUNDU":
        raise HTTPException(400, "Önce okunabilir bir DXF yükleyin.")
    katmanlar = list((dxf.get("katmanlar") or {}).keys())
    return {"job_id": oturum["job_id"], "oneriler": katman_oneri.katman_oneri(katmanlar)}


@app.post("/katman-esleme")
def katman_esleme(veri: KatmanEsleme) -> dict[str, Any]:
    with session_store.job_lock(veri.job_id):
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


def _denetle_sync(job_id: str) -> dict[str, Any]:
    with session_store.job_lock(job_id):
        oturum = _oturum(job_id)
        eksik = []
        form = oturum.get("form") or {}
        if not form:
            raise HTTPException(400, "İmar Durumu Formu kaydedilmedi. Önce formu kaydedin (en az Nizam ve Kullanım seçili olmalı).")
        bos_zorunlu = [ad for alan, ad in (("nizam", "Nizam"), ("kullanim", "Kullanım")) if _bos_mu(form.get(alan))]
        if bos_zorunlu:
            raise HTTPException(400, f"Denetim başlatılamaz: İmar Durumu Formu'nda {' ve '.join(bos_zorunlu)} boş. "
                                     "Nizam ve Kullanım alanlarını doldurup formu yeniden kaydedin.")
        if not oturum.get("dxf") or oturum["dxf"].get("durum") != "OKUNDU":
            eksik.append("Okunabilir DXF yüklenmedi")
        elif not oturum.get("dxf_onay"):
            eksik.append("DXF inceleme sonucu onaylanmadı")
        if oturum.get("dxf") and oturum["dxf"].get("durum") == "OKUNDU" and not oturum.get("birim_teyit"):
            eksik.append("$INSUNITS belirsiz/şüpheli; birim (mm/cm/m) teyidi yapılmadı")
        if not oturum.get("katman_esleme") or not oturum.get("katman_onay"):
            eksik.append("Katman eşlemesi yapılmadı/onaylanmadı")
        if eksik:
            raise HTTPException(400, "DENETİM ÖN KOŞULU EKSİK: " + "; ".join(eksik) + ".")
        _ram_kontrol()
        try:
            sonuc = rules_engine.denetle(oturum)
            try:
                sonuc = belgeler.denetime_uygula(sonuc, oturum["job_id"])
            except Exception as e:  # noqa: BLE001 - belge karşılaştırması denetimi asla durdurmamalı
                log.warning("belge_karsilastirma_hatasi job=%s tip=%s", oturum["job_id"], type(e).__name__)
                sonuc["belgeler"] = {"hata": f"Belge karşılaştırması yapılamadı ({type(e).__name__}); belgeleri elle kontrol edin."}
        finally:
            gc.collect()
        sonuc = form_onay_isaretle(sonuc, bool(oturum.get("form_onay")))
        oturum["sonuc"] = sonuc
        session_store.kaydet(oturum)
        log.info("denetle job=%s kapsam=%s ozet=%s", oturum["job_id"], sonuc["kapsam_orani"], sonuc["ozet"])
        return sonuc


@app.post("/denetle")
async def denetle(veri: JobIstek) -> dict[str, Any]:
    if not veri.job_id:
        raise HTTPException(400, "job_id gerekli. Önce İmar Durumu Formu'nu kaydedin.")
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(_denetle_sync, veri.job_id),
            timeout=config.REQUEST_TIMEOUT_SN,
        )
    except asyncio.TimeoutError:
        log.warning("denetle_timeout job=%s", veri.job_id)
        raise HTTPException(408, f"Denetim {int(config.REQUEST_TIMEOUT_SN)} saniyede tamamlanamadı.") from None


FORM_ONAY_UYARISI = "Form onayı verilmedi"


def form_onay_isaretle(sonuc: dict[str, Any], form_onay: bool) -> dict[str, Any]:
    """Form onayı yoksa raporun başına "Form onayı verilmedi" uyarısını ekler (JSON/arayüz/PDF/Excel/DXF ortak alanı)."""
    sonuc["form_onay"] = form_onay
    uyarilar = [u for u in (sonuc.get("uyarilar") or []) if not str(u).startswith(FORM_ONAY_UYARISI)]
    if form_onay:
        sonuc["form_onay_uyarisi"] = None
    else:
        metin = (f"{FORM_ONAY_UYARISI}: İmar Durumu Formu verileri kullanıcı tarafından imar durumu belgesiyle "
                 "karşılaştırılıp onaylanmadı. Form değerlerine dayanan sonuçları belgeyle karşılaştırın.")
        sonuc["form_onay_uyarisi"] = metin
        uyarilar.insert(0, metin)
    sonuc["uyarilar"] = uyarilar
    return sonuc


def _rapor_sonuc(job_id: str) -> dict[str, Any]:
    oturum = _oturum(job_id)
    if not oturum.get("sonuc"):
        raise HTTPException(400, "Bu iş için denetim yapılmadı. Önce /denetle çalıştırın.")
    sonuc = oturum["sonuc"]
    if "form_onay" not in sonuc:  # eski sürümde üretilmiş sonuçlar için
        sonuc = form_onay_isaretle(sonuc, bool(oturum.get("form_onay")))
    return sonuc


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


@app.get("/rapor/{job_id}/dxf")
def rapor_dxf(job_id: str) -> FileResponse:
    sonuc = _rapor_sonuc(job_id)
    oturum = _oturum(job_id)
    _ram_kontrol()
    dxf_veri = oturum.get("dxf", {})

    fd, yol = tempfile.mkstemp(suffix=".dxf", prefix="rapor_")
    os.close(fd)
    try:
        dxf_rapor_uret(sonuc, dxf_veri, Path(yol))
    except Exception as e:
        _sil(yol)
        log.error("dxf_rapor_hatasi job=%s tip=%s", job_id, type(e).__name__)
        raise HTTPException(500, f"DXF rapor üretilemedi ({type(e).__name__}).") from None

    return FileResponse(
        yol,
        media_type="application/dxf",
        filename=f"on_kontrol_{job_id[:8]}.dxf",
        background=BackgroundTask(_sil, yol),
    )


# ------------------------------------------------------------------ belgeler (yalnızca yerel disk)
@app.post("/is/yeni")
def is_yeni() -> dict[str, Any]:
    """Formdan önce belge yükleyip "Oku ve Forma Aktar" yapabilmek için boş iş (job_id) açar."""
    oturum = session_store.yeni()
    log.info("is_yeni job=%s", oturum["job_id"])
    return {"job_id": oturum["job_id"]}


@app.post("/belge/{job_id}/oku")  # /belge/{job_id}/{tip} rotasından ÖNCE tanımlı olmalı
def belge_oku(job_id: str, tip: Optional[str] = None, yeniden: bool = True) -> dict[str, Any]:
    oturum = _oturum(job_id)
    _ram_kontrol()
    with session_store.job_lock(oturum["job_id"]):
        try:
            sonuc = belgeler.oku(oturum["job_id"], tip=tip, yeniden=yeniden)
        except belgeler.BelgeHatasi as e:
            raise HTTPException(e.kod, str(e)) from None
        finally:
            gc.collect()
        oturum = _oturum(oturum["job_id"])
        denetim_vardi = bool(oturum.get("sonuc"))
        if denetim_vardi and yeniden:
            oturum["sonuc"] = None
            session_store.kaydet(oturum)
    log.info("belge_oku job=%s tip=%s okunan=%s alan=%s", oturum["job_id"], tip, sonuc["okunan_belge"], len(sonuc["form_onerisi"]))
    sonuc["denetim_yenilenmeli"] = denetim_vardi and yeniden
    return sonuc


@app.post("/belge/{job_id}/{tip}")
async def belge_yukle(
    job_id: str,
    tip: str,
    files: Optional[list[UploadFile]] = File(None),
    file: Optional[UploadFile] = File(None),
    parsel_alani_m2: Optional[str] = Form(None),
    emsal: Optional[str] = Form(None),
    taks: Optional[str] = Form(None),
    kat_adedi: Optional[str] = Form(None),
    on_bahce_m: Optional[str] = Form(None),
    yan_bahce_m: Optional[str] = Form(None),
    arka_bahce_m: Optional[str] = Form(None),
    yol_genisligi_m: Optional[str] = Form(None),
) -> dict[str, Any]:
    dosyalar = [f for f in (files or []) if f is not None and f.filename] + ([file] if file is not None and file.filename else [])
    try:
        belgeler.tip_dogrula(tip)
    except belgeler.BelgeHatasi as e:
        raise HTTPException(e.kod, str(e)) from None
    oturum = _oturum(job_id)
    disk_kontrol(raise_error=True)
    _ram_kontrol()
    degerler = {"parsel_alani_m2": parsel_alani_m2, "emsal": emsal, "taks": taks, "kat_adedi": kat_adedi,
                "on_bahce_m": on_bahce_m, "yan_bahce_m": yan_bahce_m, "arka_bahce_m": arka_bahce_m,
                "yol_genisligi_m": yol_genisligi_m}
    try:
        sonuc = await belgeler.kaydet(oturum["job_id"], tip, dosyalar, degerler)
    except belgeler.BelgeHatasi as e:
        raise HTTPException(e.kod, str(e)) from None
    finally:
        gc.collect()
    with session_store.job_lock(oturum["job_id"]):
        oturum = _oturum(oturum["job_id"])
        denetim_vardi = bool(oturum.get("sonuc"))
        if denetim_vardi:
            oturum["sonuc"] = None  # rapor yeni belgeleri yansıtsın diye denetim yeniden çalıştırılmalı
            session_store.kaydet(oturum)
    log.info("belge_yukle job=%s tip=%s adet=%s", oturum["job_id"], sonuc["tip"], len(sonuc["yuklenen"]))
    sonuc["denetim_yenilenmeli"] = denetim_vardi
    return sonuc


@app.delete("/belge/{job_id:uuid}/{tip}/{dosya_id}")
def belge_sil_endpoint(job_id: uuid.UUID, tip: str, dosya_id: str) -> dict[str, Any]:
    jid = str(job_id)
    with session_store.job_lock(jid):
        oturum = _oturum(jid)
        denetim_vardi = bool(oturum.get("sonuc"))
        try:
            silindi = belgeler.belge_sil(oturum["job_id"], tip, dosya_id)
        except belgeler.BelgeHatasi as e:
            raise HTTPException(e.kod, str(e)) from None
        if not silindi:
            raise HTTPException(404, "Belge bulunamadı.")
        oturum["sonuc"] = None  # silinen belge raporda kalmasın: denetim yeniden çalıştırılmalı
        session_store.kaydet(oturum)
        log.info("belge_sil job=%s tip=%s", oturum["job_id"], tip)
        return {"ok": True, "denetim_yenilenmeli": denetim_vardi}


@app.get("/belge/{job_id}")
def belge_listele(job_id: str) -> dict[str, Any]:
    if not belgeler.var_mi(job_id):
        _oturum(job_id)  # iş yoksa 404
    try:
        return belgeler.listele(job_id)
    except belgeler.BelgeHatasi as e:
        raise HTTPException(e.kod, str(e)) from None
