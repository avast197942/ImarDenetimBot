"""DXF Görsel Tespit Raporu Üretici - Hatch + Ölçü + Etiket dahil."""
from __future__ import annotations
from pathlib import Path
from typing import Any
import ezdxf
from ezdxf.enums import TextEntityAlignment

RENKLER = {
    "UYGUN": 3,           # Yeşil
    "HATA": 1,            # Kırmızı
    "MANUEL KONTROL": 2,  # Sarı
}

def dxf_rapor_uret(sonuc: dict[str, Any], dxf_veri: dict[str, Any], hedef: Path) -> str:
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()

    # Katmanlar
    for tip, aci in RENKLER.items():
        doc.layers.new(f"IMAR_{tip.replace(' ', '_')}", dxfattribs={"color": aci})
    doc.layers.new("IMAR_LEJAND", dxfattribs={"color": 7})
    doc.layers.new("IMAR_OLCU", dxfattribs={"color": 5})
    doc.layers.new("IMAR_ETIKET", dxfattribs={"color": 7})
    doc.layers.new("ORIJINAL", dxfattribs={"color": 8})

    # Handle → sonuç
    handle_map = {}
    for s in sonuc.get("sonuclar", []):
        h = s.get("handle")
        if h and str(h) not in ("-", "") and "," not in str(h):
            handle_map[str(h)] = s

    # Geometrileri çiz + hatch + etiket
    for katman_ad, veri in dxf_veri.get("katmanlar", {}).items():
        for oge in veri.get("ogeler", []):
            h = str(oge.get("handle", ""))
            s = handle_map.get(h)
            if not s:
                layer = "ORIJINAL"
                color = 8
            else:
                tip = s["sonuc"]
                layer = f"IMAR_{tip.replace(' ', '_')}"
                color = RENKLER.get(tip, 8)

            attrs = {"layer": layer, "color": color}
            coords = oge.get("coords", [])

            try:
                if oge.get("kind") == "polygon" and len(coords) >= 3:
                    pl = msp.add_lwpolyline(coords, close=True, dxfattribs=attrs)
                    if s and s["sonuc"] in ("UYGUN", "HATA"):
                        hatch = msp.add_hatch(color=color, dxfattribs={"layer": layer})
                        hatch.paths.add_polyline_path(coords, is_closed=True)
                        hatch.dxf.pattern_name = "SOLID"
                        hatch.dxf.solid_fill = 1

                    if s:
                        cx = sum(p[0] for p in coords) / len(coords)
                        cy = sum(p[1] for p in coords) / len(coords)
                        metin = f"{s['kural']}: {s.get('olculen','')}"
                        msp.add_text(metin, dxfattribs={
                            "layer": "IMAR_ETIKET", "height": 0.8, "color": 7
                        }).set_placement((cx, cy), align=TextEntityAlignment.MIDDLE_CENTER)

                elif oge.get("kind") == "line" and len(coords) >= 2:
                    msp.add_line(coords[0], coords[1], dxfattribs=attrs)
                    if s:
                        mx = (coords[0][0] + coords[1][0]) / 2
                        my = (coords[0][1] + coords[1][1]) / 2
                        msp.add_text(f"{s['kural']}", dxfattribs={
                            "layer": "IMAR_OLCU", "height": 0.6, "color": 5
                        }).set_placement((mx, my + 0.5))

            except Exception:
                continue

    # Lejand
    x, y = 20.0, 20.0
    msp.add_text("ÖN KONTROL GÖRSEL RAPOR", dxfattribs={
        "layer": "IMAR_LEJAND", "height": 1.8, "color": 7
    }).set_placement((x, y))
    y -= 3.5
    if sonuc.get("form_onay_uyarisi"):
        doc.layers.new("IMAR_UYARI", dxfattribs={"color": 30})
        msp.add_text("UYARI: Form onayı verilmedi", dxfattribs={
            "layer": "IMAR_UYARI", "height": 1.4, "color": 30
        }).set_placement((x, y))
        y -= 2.6
        msp.add_text("İmar Durumu Formu belgeyle karşılaştırılıp onaylanmadı; form değerlerine dayanan sonuçları kontrol edin.",
                     dxfattribs={"layer": "IMAR_UYARI", "height": 0.8, "color": 30}).set_placement((x, y))
        y -= 3.0
    for tip, renk in RENKLER.items():
        msp.add_text(f"■ {tip}", dxfattribs={
            "layer": "IMAR_LEJAND", "height": 1.0, "color": renk
        }).set_placement((x, y))
        y -= 2.2

    y -= 2
    ozet = sonuc.get("ozet", {})
    msp.add_text(f"Toplam kural: {sum(ozet.values())}", dxfattribs={
        "layer": "IMAR_LEJAND", "height": 1.0, "color": 7
    }).set_placement((x, y))

    hedef.parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(str(hedef))
    return str(hedef)
