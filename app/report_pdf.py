"""fpdf2 ile Türkçe PDF ön kontrol raporu. Font: önce Windows Arial, yoksa proje içi DejaVuSans."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fpdf import FPDF
from fpdf.fonts import FontFace

from . import config

WIN_FONTS = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
SISTEM_DEJAVU_DIZINLERI = (
    Path("/usr/share/fonts/truetype/dejavu"),
    Path("/usr/share/fonts/TTF"),
    Path("/usr/share/fonts/dejavu"),
    Path("/Library/Fonts"),
)


def font_sec() -> dict[str, Any]:
    """Kullanılacak TTF fontlarını döndürür. Önce Windows Arial, yoksa proje içi veya sistem DejaVuSans."""
    arial, arialbd = WIN_FONTS / "arial.ttf", WIN_FONTS / "arialbd.ttf"
    if os.environ.get("IMAR_FONT_ZORLA") != "dejavu" and arial.exists():
        return {"ad": "Arial", "regular": str(arial), "bold": str(arialbd if arialbd.exists() else arial)}
    for dizin in (Path(config.FONT_DIR), *SISTEM_DEJAVU_DIZINLERI):
        dj = dizin / "DejaVuSans.ttf"
        djb = dizin / "DejaVuSans-Bold.ttf"
        if dj.exists():
            return {"ad": "DejaVuSans", "regular": str(dj), "bold": str(djb if djb.exists() else dj)}
    raise FileNotFoundError("Ne Windows Arial ne de DejaVuSans.ttf bulundu; Türkçe PDF üretilemez.")


class Rapor(FPDF):
    def __init__(self, alt_bilgi: str, font: dict[str, Any]):
        super().__init__(orientation="P", unit="mm", format="A4")
        self.alt_bilgi = alt_bilgi
        self.add_font("TR", "", font["regular"])
        self.add_font("TR", "B", font["bold"])
        self.set_auto_page_break(auto=True, margin=22)
        self.set_margins(12, 12, 12)

    def footer(self):
        self.set_y(-18)
        self.set_font("TR", "", 6.5)
        self.set_text_color(90, 90, 90)
        self.multi_cell(0, 3, self.alt_bilgi, align="C")
        self.set_y(-6)
        self.cell(0, 3, f"Sayfa {self.page_no()}/{{nb}}", align="R")
        self.set_text_color(0, 0, 0)


def _baslik(pdf: Rapor, metin: str) -> None:
    pdf.ln(2)
    pdf.set_font("TR", "B", 11)
    pdf.set_fill_color(225, 230, 240)
    pdf.cell(0, 7, metin, fill=True, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(1)
    pdf.set_font("TR", "", 8.5)


def _metin(pdf: Rapor, metin: str, h: float = 4.5) -> None:
    pdf.set_font("TR", "", 8.5)
    pdf.multi_cell(0, h, metin, new_x="LMARGIN", new_y="NEXT")


FORM_ETIKET = {
    "ada_parsel": "Ada / Parsel", "parsel_alani_m2": "Parsel alanı (m²)", "yol_genisligi_m": "Yol genişliği (m)",
    "nizam": "Nizam", "kullanim": "Kullanım", "emsal": "Emsal (KAKS)", "taks": "TAKS",
    "on_bahce_m": "Ön bahçe (m)", "yan_bahce_m": "Yan bahçe (m)", "arka_bahce_m": "Arka bahçe (m)",
    "plan_kat_adedi": "Plan kat adedi", "proje_kat_adedi": "Proje kat adedi", "bina_yuksekligi_m": "Bina yüksekliği (m)",
    "basvuru_tarihi": "Başvuru tarihi", "insaat_basladi": "İnşaat başladı mı", "toplam_emsal_alani_m2": "Toplam emsal alanı (m²)",
    "zemin_kat_yuksekligi_m": "Zemin kat yüksekliği (m)", "normal_kat_yuksekligi_m": "Normal kat yüksekliği (m)",
    "bodrum_kat_yuksekligi_m": "Bodrum kat yüksekliği (m)", "asma_kat_var": "Asma kat var mı",
    "asma_kat_ic_yukseklik_m": "Asma kat iç yüksekliği (m)", "kademe_var": "Kademe var mı",
    "kademe_cephe_m": "Kademe cephe (m)", "kademe_yuksekligi_m": "Kademe yüksekliği (m)",
    "kapici_dairesi": "Kapıcı dairesi", "otopark_sayisi_beyan": "Otopark sayısı (beyan)",
}


def _deger(v: Any) -> str:
    if isinstance(v, bool):
        return "Evet" if v else "Hayır"
    if v is None or v == "":
        return "-"
    return str(v)


def pdf_uret(sonuc: dict[str, Any], hedef: Path) -> dict[str, Any]:
    font = font_sec()
    alt = (f"{config.YASAL_UYARI}  |  Kurallar: {sonuc['kurallar_dosya']} v{sonuc.get('kurallar_versiyon')} "
           f"({'KULLANICI ONAYLI' if sonuc['kurallar_onayli'] else 'TASLAK - ONAY BEKLİYOR'}) SHA-256: {sonuc['kurallar_sha256']}  |  {sonuc['tarih']}")
    pdf = Rapor(alt, font)
    pdf.alias_nb_pages()
    pdf.add_page()

    # 1. Başlık
    pdf.set_font("TR", "B", 15)
    pdf.cell(0, 9, config.REPORT_TITLE, align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("TR", "", 8)
    pdf.cell(0, 4.5, f"İş No: {sonuc['job_id']}   Tarih: {sonuc['tarih']}   Uygulama sürümü: {config.VERSION}",
             align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)

    # 1b. Form onayı verilmediyse raporun başında belirgin uyarı
    if sonuc.get("form_onay_uyarisi"):
        pdf.set_fill_color(255, 140, 0)
        pdf.set_text_color(0, 0, 0)
        pdf.set_font("TR", "B", 12)
        pdf.multi_cell(0, 7, "DİKKAT: FORM ONAYI VERİLMEDİ", border=1, align="C", fill=True, new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("TR", "", 8.5)
        pdf.multi_cell(0, 4.5, str(sonuc["form_onay_uyarisi"]), border=1, fill=True, new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(0, 0, 0)
        pdf.ln(2)

    # 2. Kırmızı uyarı kutusu + otomasyon yanlılığı
    pdf.set_fill_color(200, 20, 20)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font("TR", "B", 11)
    pdf.multi_cell(0, 7, "BU BİR ÖN KONTROL RAPORUDUR. RESMÎ ONAY YERİNE GEÇMEZ.", border=1, align="C", fill=True,
                   new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("TR", "", 8)
    pdf.multi_cell(0, 4.2, config.OTOMASYON_UYARISI, border=1, fill=True, new_x="LMARGIN", new_y="NEXT")
    pdf.set_text_color(0, 0, 0)
    pdf.ln(2)

    # 3. Kapsam oranı
    _baslik(pdf, "Kapsam Oranı")
    oz = sonuc["ozet"]
    _metin(pdf, f"Otomatik değerlendirilen kural oranı: %{sonuc['kapsam_orani']:.1f}  "
                f"(UYGUN: {oz.get('UYGUN', 0)}, HATA: {oz.get('HATA', 0)}, MANUEL KONTROL: {oz.get('MANUEL KONTROL', 0)})")
    if not sonuc["kurallar_onayli"]:
        _metin(pdf, "kurallar.json kullanıcı tarafından henüz onaylanmadı; tüm kurallar MANUEL KONTROL olarak işaretlendi.")
    if sonuc["yururluk"]["tum_manuel"]:
        _metin(pdf, "Yürürlük: " + sonuc["yururluk"]["neden"])

    # 4. Okunamayan / belirsiz öğeler
    _baslik(pdf, "Okunamayan / Belirsiz Öğeler")
    if sonuc["belirsiz"]:
        for i, b in enumerate(sonuc["belirsiz"][:200], 1):
            _metin(pdf, f"{i}. {b}", 4)
        if len(sonuc["belirsiz"]) > 200:
            _metin(pdf, f"... ve {len(sonuc['belirsiz']) - 200} öğe daha (Excel çıktısına bakın).")
    else:
        _metin(pdf, "Okunamayan veya belirsiz öğe kaydedilmedi.")

    # 5. Form dökümü + hesap özeti
    _baslik(pdf, "İmar Durumu Formu Dökümü ve Hesap Özeti")
    form = sonuc.get("form") or {}
    with pdf.table(col_widths=(60, 126), text_align=("LEFT", "LEFT"), line_height=4.5,
                   headings_style=FontFace(emphasis="BOLD", fill_color=(235, 235, 235))) as t:
        r = t.row()
        r.cell("Alan")
        r.cell("Değer")
        for k, etiket in FORM_ETIKET.items():
            if k in form:
                r = t.row()
                r.cell(etiket)
                r.cell(_deger(form.get(k)))
        bb = form.get("bagimsiz_bolumler") or []
        if bb:
            r = t.row()
            r.cell("Bağımsız bölümler (beyan)")
            r.cell("; ".join(f"{x.get('tur', '-')}: {x.get('alan_m2', '-')} m²" for x in bb)[:900])
        for k, v in (sonuc.get("hesap_ozeti") or {}).items():
            r = t.row()
            r.cell(f"Hesap: {k}")
            r.cell(_deger(v))
    pdf.ln(2)

    # 6. Kural sonuç tablosu
    _baslik(pdf, "Kural Sonuç Tablosu")
    pdf.set_font("TR", "", 7)
    renk = {"UYGUN": (220, 245, 220), "HATA": (250, 215, 215), "MANUEL KONTROL": (255, 243, 205)}
    with pdf.table(col_widths=(22, 30, 34, 22, 78), text_align="LEFT", line_height=3.6,
                   headings_style=FontFace(emphasis="BOLD", fill_color=(220, 220, 220))) as t:
        r = t.row()
        for h in ("Kural", "Ölçülen", "Sınır", "Sonuç", "Not"):
            r.cell(h)
        for s in sonuc["sonuclar"]:
            r = t.row()
            r.cell(f"{s['kural']} {s['ad']}")
            r.cell(str(s["olculen"]))
            r.cell(str(s["sinir"]))
            r.cell(s["sonuc"], style=FontFace(emphasis="BOLD", fill_color=renk[s["sonuc"]]))
            r.cell(f"{s['not']}\nKaynak: {s['kaynak']} | Katman: {s['katman']} | Handle: {s['handle']}")
    pdf.ln(2)

    # 7. MANUEL listesi
    _baslik(pdf, "MANUEL KONTROL Listesi")
    if sonuc["manuel_liste"]:
        for s in sonuc["manuel_liste"]:
            _metin(pdf, f"- {s['kural']} {s['ad']}: {s['not']}", 4)
    else:
        _metin(pdf, "MANUEL KONTROL gerektiren kural yok. (Otomasyon yanlılığı uyarısını dikkate alın.)")

    # 8. Yasal uyarı (alt bilgi her sayfada ayrıca var)
    _baslik(pdf, "Yasal Uyarı")
    _metin(pdf, config.YASAL_UYARI)
    _metin(pdf, f"Kural dosyası: {sonuc['kurallar_dosya']} | Sürüm: {sonuc.get('kurallar_versiyon')} | SHA-256: {sonuc['kurallar_sha256']} | Tarih: {sonuc['tarih']}")

    hedef.parent.mkdir(parents=True, exist_ok=True)
    pdf.output(str(hedef))
    return {"dosya": str(hedef), "font": font["ad"]}
