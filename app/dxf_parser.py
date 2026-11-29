"""ezdxf ile güvenli DXF okuma: try-except + recover, $INSUNITS tespiti, katman/öğe çıkarma.

Çıktı ham koordinatlardır (çizim birimi). Metreye çeviri yalnızca kullanıcı birim teyidinden
sonra kurallar motorunda yapılır.
"""
from __future__ import annotations

import gc
import logging
from pathlib import Path
from typing import Any

import ezdxf
from ezdxf import recover
from ezdxf.lldxf.const import DXFError, DXFStructureError

from . import config

log = logging.getLogger("imar.dxf")

FLATTEN_DIST = 0.01
GEOMETRI_TIPLERI = {"LWPOLYLINE", "POLYLINE", "LINE", "ARC", "CIRCLE", "ELLIPSE", "SPLINE", "HATCH", "SOLID"}
BILGI_TIPLERI = {"TEXT", "MTEXT", "DIMENSION", "POINT", "ATTDEF", "ATTRIB", "LEADER", "MLEADER", "VIEWPORT", "XLINE", "RAY"}
MAX_BLOK_DERINLIK = 3


class DxfOkumaHatasi(Exception):
    """DXF okunamadığında yükseltilir; mesaj kullanıcıya gösterilebilir."""


def dxf_oku(dosya: Path) -> tuple[Any, list[str]]:
    """Önce normal okuma, olmazsa recover. Her hata yakalanır."""
    notlar: list[str] = []
    try:
        doc = ezdxf.readfile(str(dosya))
        return doc, notlar
    except IOError as exc:
        raise DxfOkumaHatasi(f"Dosya açılamadı veya DXF değil: {type(exc).__name__}") from None
    except (DXFStructureError, DXFError, Exception) as exc:  # noqa: BLE001 - uygulama çökmemeli
        notlar.append(f"Normal okuma başarısız ({type(exc).__name__}); kurtarma (recover) modu denendi.")
    try:
        doc, auditor = recover.readfile(str(dosya))
    except (IOError, DXFStructureError, DXFError, Exception) as exc:  # noqa: BLE001
        raise DxfOkumaHatasi(
            f"DXF dosyası bozuk veya okunamıyor ({type(exc).__name__}). Dosyayı CAD programında "
            "'DXF olarak kaydet' ile yeniden oluşturup sadeleştirilmiş halini yükleyin."
        ) from None
    if auditor.has_errors:
        notlar.append(f"Kurtarma modunda {len(auditor.errors)} yapısal hata bulundu; sonuçlar MANUEL doğrulanmalı.")
    if auditor.has_fixes:
        notlar.append(f"Kurtarma modunda {len(auditor.fixes)} düzeltme uygulandı.")
    return doc, notlar


def _xy(points) -> list[list[float]]:
    out: list[list[float]] = []
    for p in points:
        x, y = float(p[0]), float(p[1])
        if out and abs(out[-1][0] - x) < 1e-9 and abs(out[-1][1] - y) < 1e-9:
            continue
        out.append([round(x, 6), round(y, 6)])
    return out


def _entity_geometri(e) -> list[dict[str, Any]]:
    """Desteklenen öğeyi bir veya daha fazla geometri kaydına çevirir. Desteklenmiyorsa [] döner."""
    t = e.dxftype()
    if t == "HATCH":
        kayitlar = []
        for bp in e.paths:
            try:
                p = ezdxf.path.from_hatch_boundary_path(bp, ocs=e.ocs(), elevation=e.dxf.elevation.z)
                pts = _xy(p.flattening(FLATTEN_DIST, segments=16))
            except Exception:  # noqa: BLE001
                continue
            if len(pts) >= 3:
                kayitlar.append({"kind": "polygon", "coords": pts})
        return kayitlar
    if t == "SOLID":
        pts = _xy([e.dxf.vtx0, e.dxf.vtx1, e.dxf.vtx3, e.dxf.vtx2])
        return [{"kind": "polygon", "coords": pts}] if len(pts) >= 3 else []
    if t == "POLYLINE" and not (e.is_2d_polyline or e.is_3d_polyline):
        return []
    p = ezdxf.path.make_path(e)
    pts = _xy(p.flattening(FLATTEN_DIST, segments=16))
    kapali = False
    if t == "LWPOLYLINE":
        kapali = bool(e.closed)
    elif t == "POLYLINE":
        kapali = bool(e.is_closed)
    elif t in ("CIRCLE",):
        kapali = True
    elif t == "ELLIPSE":
        kapali = abs((e.dxf.end_param - e.dxf.start_param) - 6.283185307179586) < 1e-6
    elif t == "SPLINE":
        kapali = bool(e.closed)
    if len(pts) >= 2 and abs(pts[0][0] - pts[-1][0]) < 1e-6 and abs(pts[0][1] - pts[-1][1]) < 1e-6 and len(pts) >= 4:
        kapali = True
    if kapali and len(pts) >= 3:
        return [{"kind": "polygon", "coords": pts}]
    if len(pts) >= 2:
        return [{"kind": "line", "coords": pts}]
    return []


def _isle(e, katman_override: str | None, sonuc: dict[str, Any], derinlik: int) -> None:
    sonuc["sayac"] += 1
    if sonuc["sayac"] > config.MAX_ENTITY:
        raise DxfOkumaHatasi(
            f"DXF {config.MAX_ENTITY} öğeden fazla içeriyor. Sadeleştirilmiş DXF (yalnızca vaziyet/kat planı katmanları) yükleyin."
        )
    t = e.dxftype()
    katman = e.dxf.get("layer", "0")
    if katman_override and katman == "0":
        katman = katman_override
    handle = e.dxf.get("handle", "?")
    katmanlar = sonuc["katmanlar"]
    k = katmanlar.setdefault(katman, {"ad": katman, "oge_sayisi": 0, "tipler": {}, "ogeler": []})
    k["oge_sayisi"] += 1
    k["tipler"][t] = k["tipler"].get(t, 0) + 1

    if t == "INSERT":
        try:
            ins = e.dxf.insert
            k["ogeler"].append({
                "handle": handle, "type": t, "kind": "insert",
                "coords": [[round(float(ins[0]), 6), round(float(ins[1]), 6)]],
                "blok": e.dxf.get("name", ""),
            })
        except Exception:  # noqa: BLE001
            sonuc["okunamayan"].append({"handle": handle, "type": t, "katman": katman, "neden": "Blok ekleme noktası okunamadı"})
        if derinlik < MAX_BLOK_DERINLIK:
            try:
                for ve in e.virtual_entities():
                    _isle(ve, katman, sonuc, derinlik + 1)
            except DxfOkumaHatasi:
                raise
            except Exception:  # noqa: BLE001
                sonuc["okunamayan"].append({"handle": handle, "type": t, "katman": katman, "neden": "Blok içeriği çözülemedi"})
        else:
            sonuc["okunamayan"].append({"handle": handle, "type": t, "katman": katman, "neden": "İç içe blok derinliği aşıldı"})
        return
    if t in BILGI_TIPLERI:
        sonuc["atlanan_bilgi"] += 1
        if t in ("TEXT", "MTEXT"):
            try:
                metin = e.plain_text() if t == "MTEXT" else e.dxf.text
                ins = e.dxf.insert
                k["ogeler"].append({
                    "handle": handle, "type": t, "kind": "text",
                    "coords": [[round(float(ins[0]), 6), round(float(ins[1]), 6)]],
                    "text": str(metin)[:200],
                })
            except Exception:  # noqa: BLE001
                pass
        return
    if t in GEOMETRI_TIPLERI:
        try:
            geos = _entity_geometri(e)
        except Exception as exc:  # noqa: BLE001
            sonuc["okunamayan"].append({"handle": handle, "type": t, "katman": katman, "neden": f"Geometri çözülemedi ({type(exc).__name__})"})
            return
        if not geos:
            sonuc["okunamayan"].append({"handle": handle, "type": t, "katman": katman, "neden": "Geometri boş veya desteklenmeyen alt tür"})
            return
        for g in geos:
            g.update({"handle": handle, "type": t})
            k["ogeler"].append(g)
        return
    sonuc["okunamayan"].append({"handle": handle, "type": t, "katman": katman, "neden": "Desteklenmeyen öğe tipi"})


def _kapsam(katmanlar: dict[str, Any]) -> tuple[float, float] | None:
    xs: list[float] = []
    ys: list[float] = []
    for k in katmanlar.values():
        for o in k["ogeler"]:
            if o["kind"] in ("polygon", "line"):
                for x, y in o["coords"]:
                    xs.append(x)
                    ys.append(y)
    if not xs:
        return None
    return (max(xs) - min(xs), max(ys) - min(ys))


def birim_degerlendir(insunits: int, katmanlar: dict[str, Any]) -> dict[str, Any]:
    """$INSUNITS belirsiz (0/desteklenmeyen) veya geometriyle çelişiyorsa teyit ister."""
    birim = config.INSUNITS_MAP.get(insunits)
    kapsam = _kapsam(katmanlar)
    supheli = False
    neden = ""
    if birim is None:
        neden = f"$INSUNITS={insunits} (belirsiz veya mm/cm/m dışı birim)."
    elif kapsam:
        en_buyuk_m = max(kapsam) * config.BIRIMLER[birim]
        if en_buyuk_m < 2.0 or en_buyuk_m > 5000.0:
            supheli = True
            neden = (f"$INSUNITS={insunits} ({birim}) ama çizim kapsamı bu birimle {en_buyuk_m:.2f} m çıkıyor; "
                     "birim şüpheli.")
    elif kapsam is None:
        supheli = True
        neden = "Çizimde ölçülebilir geometri bulunamadı; birim doğrulanamıyor."
    return {
        "insunits": insunits,
        "tespit_edilen_birim": birim,
        "supheli": supheli,
        "birim_teyidi_gerekli": birim is None or supheli,
        "neden": neden,
        "kapsam_cizim_birimi": [round(kapsam[0], 3), round(kapsam[1], 3)] if kapsam else None,
    }


def dxf_incele(dosya: Path) -> dict[str, Any]:
    """DXF'i okur ve katman/öğe/birim özetini döndürür. Okuma hatasında DxfOkumaHatasi yükseltir."""
    doc, notlar = dxf_oku(dosya)
    try:
        try:
            insunits = int(doc.header.get("$INSUNITS", 0) or 0)
        except (TypeError, ValueError):
            insunits = 0
            notlar.append("$INSUNITS başlık değeri okunamadı.")
        sonuc: dict[str, Any] = {"katmanlar": {}, "okunamayan": [], "atlanan_bilgi": 0, "sayac": 0}
        for layer in doc.layers:
            sonuc["katmanlar"].setdefault(layer.dxf.name, {"ad": layer.dxf.name, "oge_sayisi": 0, "tipler": {}, "ogeler": []})
        msp = doc.modelspace()
        for e in msp:
            try:
                _isle(e, None, sonuc, 0)
            except DxfOkumaHatasi:
                raise
            except Exception as exc:  # noqa: BLE001
                sonuc["okunamayan"].append({
                    "handle": e.dxf.get("handle", "?"), "type": e.dxftype(),
                    "katman": e.dxf.get("layer", "?"), "neden": f"Öğe işlenemedi ({type(exc).__name__})",
                })
        birim = birim_degerlendir(insunits, sonuc["katmanlar"])
        return {
            "dxf_surumu": doc.dxfversion,
            "notlar": notlar,
            "birim": birim,
            "katmanlar": sonuc["katmanlar"],
            "okunamayan": sonuc["okunamayan"],
            "atlanan_bilgi_ogesi": sonuc["atlanan_bilgi"],
            "toplam_oge": sonuc["sayac"],
        }
    finally:
        del doc
        gc.collect()


def katman_ozeti(incele: dict[str, Any]) -> list[dict[str, Any]]:
    """Arayüz için ağır koordinatlar olmadan katman listesi."""
    return [
        {"ad": k["ad"], "oge_sayisi": k["oge_sayisi"], "tipler": k["tipler"]}
        for k in sorted(incele["katmanlar"].values(), key=lambda x: x["ad"].lower())
    ]
