"""openpyxl ile Excel çıktısı: Kural Sonuclari, Form, Mevzuat sayfaları."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from . import config, rules_store
from .report_pdf import FORM_ETIKET, _deger

RENK = {"UYGUN": "DCF5DC", "HATA": "FAD7D7", "MANUEL KONTROL": "FFF3CD"}


def _genislik(ws, gen: dict[str, int]) -> None:
    for kol, w in gen.items():
        ws.column_dimensions[kol].width = w


def excel_uret(sonuc: dict[str, Any], hedef: Path) -> str:
    wb = Workbook()
    ws = wb.active
    ws.title = "Kural Sonuclari"
    ws.append([config.REPORT_TITLE])
    ws.append(["BU BİR ÖN KONTROL RAPORUDUR. RESMÎ ONAY YERİNE GEÇMEZ."])
    ws.append([config.OTOMASYON_UYARISI])
    ws.append([f"Kapsam oranı: %{sonuc['kapsam_orani']:.1f}", f"Kurallar: {sonuc['kurallar_dosya']}",
               f"Onaylı: {'Evet' if sonuc['kurallar_onayli'] else 'Hayır'}", f"SHA-256: {sonuc['kurallar_sha256']}", sonuc["tarih"]])
    ws["A1"].font = Font(bold=True, size=14)
    ws["A2"].font = Font(bold=True, color="FFFFFF")
    ws["A2"].fill = PatternFill("solid", fgColor="C81414")
    ws.append([])
    basliklar = ["Kural", "Ad", "Kaynak", "Ölçülen", "Sınır", "Sonuç", "Katman", "Handle", "Not"]
    ws.append(basliklar)
    for c in ws[ws.max_row]:
        c.font = Font(bold=True)
        c.fill = PatternFill("solid", fgColor="DDDDDD")
    for s in sonuc["sonuclar"]:
        ws.append([s["kural"], s["ad"], s["kaynak"], str(s["olculen"]), str(s["sinir"]), s["sonuc"], s["katman"], s["handle"], s["not"]])
        ws.cell(row=ws.max_row, column=6).fill = PatternFill("solid", fgColor=RENK[s["sonuc"]])
        for c in ws[ws.max_row]:
            c.alignment = Alignment(wrap_text=True, vertical="top")
    ws.append([])
    ws.append(["Okunamayan / Belirsiz Öğeler"])
    ws.cell(row=ws.max_row, column=1).font = Font(bold=True)
    for b in sonuc["belirsiz"] or ["(yok)"]:
        ws.append([b])
    if sonuc.get("form_onay_uyarisi"):
        ws.insert_rows(1, amount=1)
        ws["A1"] = str(sonuc["form_onay_uyarisi"])
        ws["A1"].font = Font(bold=True, color="000000", size=12)
        ws["A1"].fill = PatternFill("solid", fgColor="FF8C00")
    _genislik(ws, {"A": 8, "B": 26, "C": 30, "D": 18, "E": 30, "F": 16, "G": 18, "H": 14, "I": 80})

    wf = wb.create_sheet("Form")
    wf.append(["Alan", "Değer"])
    for c in wf[1]:
        c.font = Font(bold=True)
    form = sonuc.get("form") or {}
    for k, etiket in FORM_ETIKET.items():
        if k in form:
            wf.append([etiket, _deger(form.get(k))])
    for i, x in enumerate(form.get("bagimsiz_bolumler") or [], 1):
        wf.append([f"Bağımsız bölüm {i}", f"{x.get('tur', '-')}: {x.get('alan_m2', '-')} m²"])
    for k, v in (sonuc.get("hesap_ozeti") or {}).items():
        wf.append([f"Hesap: {k}", _deger(v)])
    _genislik(wf, {"A": 32, "B": 50})

    wm = wb.create_sheet("Mevzuat")
    wm.append(["Kimlik", "Ad", "Künye", "Durum", "Teyit tarihi", "Teyit eden"])
    for c in wm[1]:
        c.font = Font(bold=True)
    for k in rules_store.mevzuat()["kayitlar"]:
        wm.append([k["id"], k["ad"], k["kunye"], k["durum"], _deger(k.get("teyit_tarihi")), _deger(k.get("teyit_eden"))])
    wm.append([])
    wm.append(["Not: Mevzuat durumu yalnızca kullanıcı tarafından değiştirilir; otomatik yaşlanma yoktur."])
    _genislik(wm, {"A": 18, "B": 45, "C": 22, "D": 16, "E": 22, "F": 24})

    hedef.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(hedef))
    wb.close()
    return str(hedef)
