"""job_id bazlı izole oturum yönetimi (bellek + geçici JSON). Kişisel veri loglanmaz."""
from __future__ import annotations

import json
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from . import config

_lock = threading.RLock()
_cache: dict[str, dict[str, Any]] = {}
_job_locks: dict[str, threading.RLock] = {}
_locks_lock = threading.Lock()


def job_lock(job_id: str) -> threading.RLock:
    """Aynı job_id için eşzamanlı istekleri sıraya koyan RLock döndürür."""
    key = str(job_id).lower()
    with _locks_lock:
        if key not in _job_locks:
            _job_locks[key] = threading.RLock()
        return _job_locks[key]


def job_lock_temizle(job_id: str) -> None:
    with _locks_lock:
        _job_locks.pop(str(job_id).lower(), None)


class JobNotFound(KeyError):
    pass


def _jobs_dir() -> Path:
    d = Path(config.JOBS_DIR)
    d.mkdir(parents=True, exist_ok=True)
    return d


def gecerli_job_id(job_id: str | None) -> bool:
    if not job_id:
        return False
    try:
        return str(uuid.UUID(str(job_id), version=4)) == str(job_id).lower()
    except (ValueError, AttributeError, TypeError):
        return False


def _path(job_id: str) -> Path:
    if not gecerli_job_id(job_id):
        raise JobNotFound(job_id)
    return _jobs_dir() / f"{job_id.lower()}.json"


def _bos_oturum(job_id: str) -> dict[str, Any]:
    return {
        "job_id": job_id,
        "olusturma": time.time(),
        "guncelleme": time.time(),
        "form": None,
        "form_onay": False,
        "dxf": None,
        "dxf_onay": False,
        "birim": None,
        "birim_teyit": False,
        "katman_esleme": {},
        "katman_onay": False,
        "sonuc": None,
    }


def yeni() -> dict[str, Any]:
    job_id = str(uuid.uuid4())
    data = _bos_oturum(job_id)
    kaydet(data)
    return data


def var_mi(job_id: str | None) -> bool:
    if not gecerli_job_id(job_id):
        return False
    with _lock:
        return job_id.lower() in _cache or _path(job_id).exists()


def getir(job_id: str | None) -> dict[str, Any]:
    if not gecerli_job_id(job_id):
        raise JobNotFound(str(job_id))
    jid = job_id.lower()
    with _lock:
        if jid in _cache:
            return json.loads(json.dumps(_cache[jid]))
        p = _path(jid)
        if not p.exists():
            raise JobNotFound(jid)
        data = json.loads(p.read_text(encoding="utf-8"))
        _cache[jid] = data
        return json.loads(json.dumps(data))


def kaydet(data: dict[str, Any]) -> None:
    jid = data["job_id"].lower()
    data["guncelleme"] = time.time()
    with _lock:
        _cache[jid] = json.loads(json.dumps(data))
        p = _path(jid)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)


def guncelle(job_id: str, **alanlar: Any) -> dict[str, Any]:
    with _lock:
        data = getir(job_id)
        data.update(alanlar)
        kaydet(data)
        return data


def sil(job_id: str) -> None:
    with _lock:
        _cache.pop(job_id.lower(), None)
        p = _path(job_id)
        if p.exists():
            p.unlink()
    job_lock_temizle(job_id)


def eski_isleri_temizle() -> int:
    """JOB_TTL_SAAT'ten eski oturumları, ilişkili belge klasörlerini ve sahipsiz yüklemeleri siler."""
    sinir = time.time() - config.JOB_TTL_SAAT * 3600
    silinen = 0
    with _lock:
        for p in _jobs_dir().glob("*.json"):
            try:
                if p.stat().st_mtime < sinir:
                    _cache.pop(p.stem, None)
                    p.unlink()
                    belge_kl = Path(config.BELGE_DIR) / p.stem
                    if belge_kl.exists() and belge_kl.is_dir():
                        shutil.rmtree(belge_kl, ignore_errors=True)
                    job_lock_temizle(p.stem)
                    silinen += 1
            except OSError:
                continue
        up = Path(config.UPLOAD_DIR)
        if up.exists():
            for f in up.iterdir():
                try:
                    if f.is_file():
                        f.unlink()
                except OSError:
                    continue
    return silinen


def bellegi_bosalt() -> None:
    with _lock:
        _cache.clear()
