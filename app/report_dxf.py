"""DXF Görsel Tespit Raporu Üretici - Hatch + Ölçü + Etiket + Ölçekli Lejand."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import ezdxf
from ezdxf.bbox import extents
from ezdxf.enums import TextEntityAlignment

RENKLER = {
    "UYGUN": 3,           # Yeşil
    "HATA": 1,            # Kırmızı
    "MANUEL KONTROL": 2,  # Sarı
}
ONCELIK = {"HATA": 3, "MANUEL KONTROL": 2, "UYGUN": 1}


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

    # Handle → sonuç (çoklu handle + HATA > MANUEL KONTROL > UYGUN önceliği)
    handle_map: dict[str, dict[str, Any]] = {}
    for s in sonuc.get("sonuclar", []):
        for h in str(s.get("handle", "")).split(","):
            h = h.strip()
            if not h or h == "-":
                continue
            mevcut = handle_map.get(h)
            if not mevcut or ONCELIK.get(s.get("sonuc", ""), 0) > ONCELIK.get(mevcut.get("sonuc", ""), 0):
                handle_map[h] = s

    # 1. Önce yalnızca geometri + hatch çiz, etiketleri listeye al
    etiketler: list[tuple[str, tuple[float, float], str]] = []
    for _katman_ad, veri in dxf_veri.get("katmanlar", {}).items():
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
                    msp.add_lwpolyline(coords, close=True, dxfattribs=attrs)
                    if s and s["sonuc"] in ("UYGUN", "HATA"):
                        hatch = msp.add_hatch(color=color, dxfattribs={"layer": layer})
                        hatch.paths.add_polyline_path(coords, is_closed=True)
                        hatch.dxf.pattern_name = "SOLID"
                        hatch.dxf.solid_fill = 1

                    if s:
                        cx = sum(p[0] for p in coords) / len(coords)
                        cy = sum(p[1] for p in coords) / len(coords)
                        metin = f"{s['kural']}: {s.get('olculen', '')}"
                        etiketler.append(("polygon", (cx, cy), metin))

                elif oge.get("kind") == "line" and len(coords) >= 2:
                    msp.add_line(coords[0], coords[1], dxfattribs=attrs)
                    if s:
                        mx = (coords[0][0] + coords[1][0]) / 2
                        my = (coords[0][1] + coords[1][1]) / 2
                        etiketler.append(("line", (mx, my), str(s["kural"])))

            except Exception:
                continue

    # 2. Çizim bittikten sonra extents al ve ölçek hesapla
    try:
        ext = extents(msp)
        if ext is not None and ext.has_data:
            minx, miny = ext.extmin.x, ext.extmin.y
            maxx, maxy = ext.extmax.x, ext.extmax.y
            genislik = maxx - minx
            yukseklik = maxy - miny
            x = maxx - genislik * 0.28
            y = maxy - yukseklik * 0.04
            text_h = max(0.4, min(genislik, yukseklik) * 0.007)
        else:
            x, y, text_h = 20.0, 20.0, 1.0
    except Exception:
        x, y, text_h = 20.0, 20.0, 1.0

    satir = text_h * 1.6

    # 3. Etiketleri text_h ile çiz
    for tur, konum, metin in etiketler:
        if tur == "polygon":
            msp.add_text(metin, dxfattribs={
                "layer": "IMAR_ETIKET", "height": text_h * 0.9, "color": 7
            }).set_placement(konum, align=TextEntityAlignment.MIDDLE_CENTER)
        else:
            msp.add_text(metin, dxfattribs={
                "layer": "IMAR_OLCU", "height": text_h * 0.7, "color": 5
            }).set_placement((konum[0], konum[1] + text_h * 0.5))

    # 4. Lejandı text_h ile çiz
    msp.add_text("ÖN KONTROL GÖRSEL RAPOR", dxfattribs={
        "layer": "IMAR_LEJAND", "height": text_h * 1.3, "color": 7
    }).set_placement((x, y))
    y -= satir * 1.4
    if sonuc.get("form_onay_uyarisi"):
        doc.layers.new("IMAR_UYARI", dxfattribs={"color": 30})
        msp.add_text("UYARI: Form onayı verilmedi", dxfattribs={
            "layer": "IMAR_UYARI", "height": text_h * 1.1, "color": 30
        }).set_placement((x, y))
        y -= satir * 1.2
        msp.add_text(
            "İmar Durumu Formu belgeyle karşılaştırılıp onaylanmadı; form değerlerine dayanan sonuçları kontrol edin.",
            dxfattribs={"layer": "IMAR_UYARI", "height": text_h * 0.75, "color": 30},
        ).set_placement((x, y))
        y -= satir * 1.3
    for tip, renk in RENKLER.items():
        msp.add_text(f"■ {tip}", dxfattribs={
            "layer": "IMAR_LEJAND", "height": text_h, "color": renk
        }).set_placement((x, y))
        y -= satir

    y -= satir * 0.6
    ozet = sonuc.get("ozet", {})
    msp.add_text(f"Toplam kural: {sum(ozet.values())}", dxfattribs={
        "layer": "IMAR_LEJAND", "height": text_h, "color": 7
    }).set_placement((x, y))

    hedef.parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(str(hedef))
    return str(hedef)
