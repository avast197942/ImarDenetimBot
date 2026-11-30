"""Uygulama ayarları. Yollar modül özniteliği olarak tutulur; testler bunları değiştirebilir."""
from __future__ import annotations

import os
from pathlib import Path

import psutil

VERSION = "5.9.2"
APP_TITLE = "MİMARİ PROJE ÖN KONTROL SİSTEMİ"
REPORT_TITLE = "MİMARİ PROJE ÖN KONTROL RAPORU"

BASE_DIR = Path(__file__).resolve().parent.parent
RULES_DIR = BASE_DIR
UPLOAD_DIR = BASE_DIR / "uploads"
JOBS_DIR = BASE_DIR / "temp_jobs"
LOG_DIR = BASE_DIR / "logs"
FONT_DIR = BASE_DIR / "fonts"
STATIC_DIR = Path(__file__).resolve().parent / "static"
BELGE_DIR = BASE_DIR / "data" / "belgeler"  # yüklenen belgeler yalnızca yerel diskte

TASLAK_DOSYA = "kurallar.taslak.json"
ONAYLI_DOSYA = "kurallar.json"
MEVZUAT_DOSYA = "mevzuat.json"

HOST = "127.0.0.1"
PORT = 8000

# Bellek: <=4 GB RAM ise %75, daha büyükse %80 eşiği. IMAR_RAM_ESIK ile değiştirilebilir.
TOTAL_RAM_GB = round(psutil.virtual_memory().total / (1024 ** 3), 2)
DEFAULT_RAM_ESIK = 75.0 if TOTAL_RAM_GB <= 4.0 else 80.0
RAM_ESIK = float(os.environ.get("IMAR_RAM_ESIK", DEFAULT_RAM_ESIK))

# DXF boyutu: 20 MB üzeri yalnızca uyarı (yükleme engellenmez), 50 MB üzeri reddedilir (HTTP 413).
DXF_UYARI_MB = 20.0
DXF_MAX_MB = 50.0
# Belge (İmar Durumu / Plankote / Tapu / LİHKAP) yükleme sınırları
BELGE_MAX_MB = 25.0
BELGE_MAX_ADET = 20
MAX_ENTITY = 200_000
JOB_TTL_SAAT = 24
DISK_MIN_GB = float(os.environ.get("IMAR_DISK_MIN_GB", 1.0))
REQUEST_TIMEOUT_SN = float(os.environ.get("IMAR_TIMEOUT_SN", 120.0))

# Tolerans bandı: sınırın ±%1'i veya ±0.02 m (hangisi büyükse) içinde ise MANUEL KONTROL.
TOL_ORAN = 0.01
TOL_METRE = 0.02

YURURLUK_TARIHI = "2026-04-17"

YASAL_UYARI = (
    "BU BİR ÖN KONTROL RAPORUDUR. RESMÎ ONAY YERİNE GEÇMEZ. Sonuçlar yalnızca kullanıcının "
    "eşlediği katmanlar, teyit ettiği birim ve beyan ettiği imar durumu verileriyle üretilmiştir. "
    "Son karar her zaman yetkili kontrol mimarındadır."
)
OTOMASYON_UYARISI = (
    "OTOMASYON YANLILIĞI UYARISI: Bu aracın 'UYGUN' sonucu, kuralın sağlandığının kanıtı değildir. "
    "Otomatik sonuçlara aşırı güvenmeyin; her sonucu projenin kendisiyle karşılaştırarak doğrulayın. "
    "MANUEL KONTROL olarak işaretlenen her madde mutlaka elle incelenmelidir."
)

SONUC_UYGUN = "UYGUN"
SONUC_HATA = "HATA"
SONUC_MANUEL = "MANUEL KONTROL"
SONUCLAR = (SONUC_UYGUN, SONUC_HATA, SONUC_MANUEL)

ROLLER = [
    "parsel_siniri",
    "bina_oturumu",
    "yol_siniri",
    "cikma",
    "emsal_alani",
    "otopark",
    "bagimsiz_bolum",
    "kapici_dairesi",
    "asma_kat",
    "bodrum",
    "kuranglez",
    "kademe",
    "kat_yuksekligi",
]

BIRIMLER = {"mm": 0.001, "cm": 0.01, "m": 1.0}
INSUNITS_MAP = {4: "mm", 5: "cm", 6: "m"}


def ram_durumu() -> dict:
    vm = psutil.virtual_memory()
    return {
        "toplam_gb": round(vm.total / (1024 ** 3), 2),
        "kullanilan_yuzde": vm.percent,
        "esik_yuzde": RAM_ESIK,
        "asildi": vm.percent >= RAM_ESIK,
    }
