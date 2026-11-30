# ImarDenetimBot — Mimari Proje Ön Kontrol Sistemi (v5.9.2)

Yerel çalışan bir mimari proje ön kontrol uygulamasıdır. Konya Büyükşehir Belediyesi İmar Yönetmeliği (RG 17.04.2026) ve 166 sayılı Meclis Kararı çerçevesinde DXF formatındaki projelerde temel imar kurallarını (TAKS, emsal, bahçe mesafeleri, çıkmalar vb.) otomatik olarak denetler; imar durumu, plankote ve tapu belgelerini okuyarak çizimle karşılaştırır ve görsel ile PDF/Excel rapor üretir.

Uygulama yalnızca yerel ortamda (`127.0.0.1`) çalışır ve resmî bir onay veya denetim aracı değildir.

Bu yazılım ticari bir ürün değildir. Kişisel geliştirme ve eğitim amaçlı hazırlanmıştır. Herhangi bir garanti verilmemektedir. Kullanımından doğabilecek her türlü sorumluluk kullanıcıya aittir.

## Çalıştırma
- `baslat.cmd` → sunucuyu gizli pencerede başlatır ve tarayıcıda `http://127.0.0.1:8000` açar.
- `durdur.cmd` → yalnızca bu klasörün sanal ortamıyla çalışan sunucuyu durdurur.
- Elle: `.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1`

## İş akışı
Form (kaydet) → DXF incele (birim teyidi) → Katman eşleme (onay) → (isteğe bağlı belgeler) → Denetle → Rapor (HTML/PDF/Excel/DXF görsel)

`/denetle` form kaydı (`nizam` + `kullanim` dolu), DXF onayı, birim teyidi ve katman eşlemesi tamamlanmadan çalışmaz.
Form onayı artık denetimi engellemez; onay verilmemişse raporun başına "Form onayı verilmedi" uyarısı eklenir.
`parsel_alani_m2`, `yol_genisligi_m`, `proje_kat_adedi` ve `basvuru_tarihi` alanları opsiyoneldir (boş bırakılabilir).
Eksik alanlara bağlı kurallar `MANUEL KONTROL` olur. Başvuru tarihi boşsa yürürlük belirlenemediğinden tüm kurallar `MANUEL KONTROL` olur.

## Belgeler ve OCR
Ana arayüzde dört belge sekmesi vardır: İmar Durumu Belgesi, Plankote, Tapu Bilgileri, LİHKAP.
PDF, JPG, JPEG, PNG, WEBP ve TIFF yüklenebilir; dosyalar `data/belgeler/{job_id}/` altında yalnızca yerel diskte tutulur, dışarı gönderilmez.
Yükleme sonrası "Oku ve Forma Aktar" okunan değerleri forma yazar; emin olunmayan değerler boş bırakılır ve kullanıcı düzeltebilir.
PDF'lerde önce doğrudan metin çıkarılır (pymupdf / pdfplumber); taranmış PDF ve görsellerde Tesseract (tur+eng) kullanılır.
DXF ölçümleri ile belge bilgileri arasında bariz uyuşmazlık varsa ilgili kural `MANUEL KONTROL` olur ve "Belge ile DXF uyuşmuyor" notu düşülür.

## DXF boyut limiti
- 20 MB üzeri: yalnızca uyarı, yükleme engellenmez.
- 50 MB üzeri: yükleme reddedilir (HTTP 413).
- 8 GB RAM için bellek eşiği kontrolü devam eder.

## Kurallar
- `kurallar.taslak.json`: kullanıcının verdiği K01–K16 tablosu (aynen). Durum: ONAY_BEKLIYOR.
- `kurallar.json`: yalnızca arayüzdeki "Kural Onayı" bölümünden satır satır onayla oluşturulur.
  Yokken tüm kurallar MANUEL KONTROL döner. Bu dosya git'e eklenmez (yalnızca yerelde kalır).
- `mevzuat.json`: bağlı mevzuat kayıtları. Kayıt GÜNCEL değilse bağlı kural MANUEL KONTROL olur.
  Otomatik yaşlanma yoktur.
- Başvuru tarihi 17.04.2026 öncesi veya inşaat başlamışsa tüm kurallar MANUEL KONTROL.

## Sonuç sınıfları
Yalnızca `UYGUN`, `HATA`, `MANUEL KONTROL`. Sınırın ±%1'i / ±0.02 m tolerans bandı içi MANUEL KONTROL.

## Güvenlik ve bellek
- Yalnızca 127.0.0.1, tek worker. Yüklenen DXF ayrıştırma biter bitmez silinir.
- Belgeler yalnızca yerel diskte tutulur; dış servise gönderilmez.
- RAM eşiği: ≤4 GB RAM'de %75, üstünde %80 (`IMAR_RAM_ESIK` ile değiştirilebilir). Eşik aşılırsa yeni iş reddedilir.
- OCR aynı anda yalnızca 1 belge işler; iş bitince bellek temizlenir.
- Loglara (`logs/app.log`) kişisel veri ve dosya adı yazılmaz; yalnızca iş no ve sayısal özet.

## PDF fontu
Önce `C:\Windows\Fonts\arial.ttf`; yoksa proje içi `fonts/DejaVuSans.ttf` (lisans: `fonts/DejaVu-LICENSE.txt`).
İkili font dosyaları bu depoya eklenmez; ayrıntı: `fonts/BENIOKU.txt`.

## Testler
`.venv\Scripts\python.exe -m pytest` (T1–T11 + belge, OCR, form ve DXF rapor testleri, sentetik DXF ile).
Gerçek (anonimleştirilmiş) DXF testi kullanıcı tarafından yapılmalıdır.
