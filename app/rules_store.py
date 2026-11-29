"""kurallar.taslak.json / kurallar.json / mevzuat.json yönetimi.

- kurallar.json yalnızca kullanıcının arayüzden satır satır onayıyla oluşturulur.
- Mevzuat kayıtlarının durumu yalnızca kullanıcı tarafından değiştirilir; otomatik yaşlanma yoktur.
"""
from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import config

_lock = threading.RLock()
TSI = timezone(timedelta(hours=3))
GUNCEL = "GÜNCEL"
MEVZUAT_DURUMLARI = (GUNCEL, "GÜNCEL DEĞİL", "ONAY_BEKLIYOR")

# Kural "kaynak" metnindeki anahtar -> mevzuat kayıt kimliği
KAYNAK_ESLEME = {"KONYA": "KONYA_IY_2026", "166": "MECLIS_166_2026", "PAİY": "PAIY_2017"}


def simdi_tsi() -> str:
    return datetime.now(TSI).strftime("%d.%m.%Y %H:%M TSİ")


def _p(ad: str) -> Path:
    return Path(config.RULES_DIR) / ad


def _oku(ad: str) -> dict[str, Any] | None:
    p = _p(ad)
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def _yaz(ad: str, data: dict[str, Any]) -> None:
    p = _p(ad)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


def sha256(ad: str) -> str | None:
    p = _p(ad)
    if not p.exists():
        return None
    return hashlib.sha256(p.read_bytes()).hexdigest()


def aktif_kurallar() -> dict[str, Any]:
    """Onaylı kurallar.json varsa onu, yoksa taslağı döndürür (onay durumu ile)."""
    with _lock:
        onayli = _oku(config.ONAYLI_DOSYA)
        if onayli is not None:
            return {"dosya": config.ONAYLI_DOSYA, "onayli": True, "sha256": sha256(config.ONAYLI_DOSYA), "icerik": onayli}
        taslak = _oku(config.TASLAK_DOSYA)
        if taslak is None:
            raise FileNotFoundError("Kural dosyası bulunamadı (kurallar.taslak.json veya kurallar.json).")
        return {"dosya": config.TASLAK_DOSYA, "onayli": False, "sha256": sha256(config.TASLAK_DOSYA), "icerik": taslak}


def taslak() -> dict[str, Any]:
    t = _oku(config.TASLAK_DOSYA)
    if t is None:
        raise FileNotFoundError("kurallar.taslak.json bulunamadı.")
    return t


def kurallari_onayla(onaylanan_kodlar: list[str], mevzuat_teyit: bool) -> dict[str, Any]:
    """Kullanıcının satır satır işaretlediği kurallarla kurallar.json oluşturur.

    Onaylanmayan kurallar dosyaya 'durum': 'MANUEL' olarak yazılır (otomatik değerlendirilmez).
    """
    with _lock:
        t = taslak()
        kodlar = {k["kod"] for k in t["kurallar"]}
        bilinmeyen = [k for k in onaylanan_kodlar if k not in kodlar]
        if bilinmeyen:
            raise ValueError(f"Taslakta olmayan kural kodları: {', '.join(bilinmeyen)}")
        yeni = json.loads(json.dumps(t))
        yeni.pop("durum_onay", None)
        for k in yeni["kurallar"]:
            if k["kod"] in onaylanan_kodlar:
                k["kullanici_onayi"] = True
            else:
                k["kullanici_onayi"] = False
                k["durum"] = "MANUEL"
        yeni["onay"] = {
            "durum": "KULLANICI_ONAYLI",
            "tarih": simdi_tsi(),
            "onaylanan_kodlar": sorted(onaylanan_kodlar),
            "taslak_sha256": sha256(config.TASLAK_DOSYA),
        }
        _yaz(config.ONAYLI_DOSYA, yeni)
        if mevzuat_teyit:
            m = mevzuat()
            for kayit in m["kayitlar"]:
                kayit["durum"] = GUNCEL
                kayit["teyit_tarihi"] = simdi_tsi()
                kayit["teyit_eden"] = "kullanıcı (arayüz onayı)"
            _yaz(config.MEVZUAT_DOSYA, m)
        return aktif_kurallar()


def onayi_geri_al() -> None:
    with _lock:
        p = _p(config.ONAYLI_DOSYA)
        if p.exists():
            p.unlink()


def mevzuat() -> dict[str, Any]:
    with _lock:
        m = _oku(config.MEVZUAT_DOSYA)
        if m is None:
            raise FileNotFoundError("mevzuat.json bulunamadı.")
        return m


def mevzuat_durum_degistir(kayit_id: str, durum: str) -> dict[str, Any]:
    if durum not in MEVZUAT_DURUMLARI:
        raise ValueError(f"Geçersiz durum. İzin verilen: {', '.join(MEVZUAT_DURUMLARI)}")
    with _lock:
        m = mevzuat()
        for kayit in m["kayitlar"]:
            if kayit["id"] == kayit_id:
                kayit["durum"] = durum
                kayit["teyit_tarihi"] = simdi_tsi()
                kayit["teyit_eden"] = "kullanıcı (arayüz)"
                _yaz(config.MEVZUAT_DOSYA, m)
                return m
        raise ValueError(f"Mevzuat kaydı bulunamadı: {kayit_id}")


def kural_mevzuat_kayitlari(kaynak: str) -> list[str]:
    return [kid for anahtar, kid in KAYNAK_ESLEME.items() if anahtar in kaynak]


def kural_mevzuat_guncel_mi(kaynak: str) -> tuple[bool, list[str]]:
    """Kuralın bağlı olduğu tüm mevzuat kayıtları GÜNCEL mi? (güncel_mi, güncel olmayanlar)"""
    m = {k["id"]: k for k in mevzuat()["kayitlar"]}
    ids = kural_mevzuat_kayitlari(kaynak)
    if not ids:
        return False, ["(bağlı mevzuat kaydı yok)"]
    eksik = [i for i in ids if m.get(i, {}).get("durum") != GUNCEL]
    return not eksik, eksik
