# Rancangan Proyek Clipper (draf 1)

Proyek pribadi, terpisah dari Sebar. Tujuan: memotong video panjang menjadi klip pendek lalu mengunggahnya untuk mendapat komisi.

## 1. Tentukan dulu model komisinya

| Model | Cara dapat uang | Sumber video | Catatan |
| --- | --- | --- | --- |
| A. Kampanye clipping (CPM) | Dibayar per 1.000 view terverifikasi | Disediakan pemilik kampanye | Median tarif sekitar $1 per 1.000 view, dipotong fee platform |
| B. Afiliasi TikTok Shop | Komisi per penjualan lewat keranjang kuning | Video buatan sendiri atau yang diizinkan | Perlu akun afiliasi dan aturan konten Shop |
| C. Iklan afiliasi (ads dari seller) | Komisi tambahan kalau seller memakai videomu sebagai iklan | Sama dengan B | Diatur lewat pengaturan Creator Center |

Rancangan ini membuat satu mesin yang bisa melayani A dan B/C. Bedanya hanya di sumber video dan caption.

Sumber: [Whop Content Rewards (dokumentasi)](https://docs.whop.com/manage-your-business/growth-marketing/content-rewards), [Content Rewards: tarif per 1.000 view](https://contentrewards.com/articles/how-brands-pay-creators-per-1000-views), [Vyro vs Whop](https://www.opus.pro/blog/vyro-vs-whop), [TikTok: video afiliasi untuk Shop Ads](https://ads.tiktok.com/resources/help/article/how-to-authorize-affiliate-videos-for-shop-ads). Angka tarif berasal dari blog pihak ketiga yang sebagian menjual alat clipping, jadi anggap perkiraan kasar. Program Content Rewards juga berpindah pengelola, jadi baca syarat terbarunya langsung.

## 2. Yang bisa dipakai ulang dari Sebar

| Modul Sebar | Dipakai untuk |
| --- | --- |
| Engine langkah, state machine, Celery | Alur kerja yang sama |
| Ingest Drive | Folder sumber video panjang |
| Whisper transkrip | Mencari momen menarik berdasarkan ucapan |
| FFmpeg graph, overlay PNG, QC | Render 9:16, subtitle, loudnorm |
| Adapter LLM | Memilih potongan dan menulis caption |
| Telegram approval | Persetujuan sebelum unggah |
| Publisher YouTube dan Instagram | Unggah Shorts dan Reels |

## 3. Yang baru

| Modul | Fungsi |
| --- | --- |
| Segmenter | Pecah transkrip jadi kandidat klip 20–60 detik. LLM memberi skor hook, kejelasan, dan emosi |
| Pemotongan tanpa merusak konteks | Mulai dan selesai di batas kalimat, bukan di tengah kata |
| Reframe | Cropping wajah pembicara ke 9:16 (deteksi wajah atau titik tengah) |
| Pelacak performa | Ambil jumlah view per klip dari API platform untuk laporan komisi |
| Publisher TikTok | Content Posting API, perlu audit aplikasi, tidak ada di Sebar |

## 4. Alur

| Langkah | Keterangan |
| --- | --- |
| 1 | Video panjang masuk folder Drive |
| 2 | Transkrip dengan Whisper |
| 3 | LLM mengusulkan 5–10 kandidat klip dengan skor |
| 4 | Render kandidat teratas (subtitle, crop 9:16) |
| 5 | QC otomatis |
| 6 | Persetujuan Telegram (setujui atau tolak per klip) |
| 7 | Jadwal unggah ke platform |
| 8 | Pelacak view, laporan mingguan |

## 5. Risiko yang harus dijawab sebelum membangun

| Risiko | Mengapa penting | Tindakan |
| --- | --- | --- |
| Hak cipta | Memotong konten orang lain tanpa izin bisa kena klaim dan akun ditutup | Hanya pakai sumber dari kampanye resmi atau konten milik sendiri |
| Aturan akun | Posting massal otomatis bisa dianggap spam | Batasi 1–3 klip per hari per akun |
| Audit API TikTok | Aplikasi belum diaudit hanya bisa unggah ke akun privat | Rencanakan audit sejak awal, atau unggah manual di tahap awal |
| Verifikasi view | Kampanye hanya membayar view yang terverifikasi | Ikuti format caption dan tautan yang diminta kampanye |
| Penghasilan tidak pasti | Tarif median sekitar $1 per 1.000 view | Hitung dulu target view dan biaya sebelum investasi waktu |

## 6. Tahapan pembangunan

| Tahap | Isi | Perkiraan |
| --- | --- | --- |
| 0 | Pilih model A atau B, baca syarat program, siapkan akun | Kamu |
| 1 | Salin kerangka Sebar, buang modul khusus produk (harga, SKU, lower third) | 1 sesi |
| 2 | Segmenter dan pemilihan klip dengan LLM, diuji pada 3 video contoh | 2 sesi |
| 3 | Reframe wajah dan subtitle gaya clipper | 1–2 sesi |
| 4 | Persetujuan Telegram per klip dan jadwal unggah | 1 sesi |
| 5 | Pelacak view dan laporan | 1 sesi |
| 6 | Publisher TikTok (setelah audit) | Tergantung audit |

## 7. Pertanyaan untukmu

| No | Pertanyaan |
| --- | --- |
| 1 | Pilih model A (kampanye CPM) atau B/C (afiliasi TikTok Shop)? |
| 2 | Platform tujuan: TikTok, Shorts, Reels? |
| 3 | Sumber video: konten kampanye atau milik sendiri? |
| 4 | Satu akun atau beberapa? |

## 8. Keputusan owner (2026-11-26)

| Hal | Keputusan |
| --- | --- |
| Model komisi clipper | A: kampanye CPM |
| Platform clipper | TikTok dan YouTube Shorts |
| Mode tambahan | Konten affiliate sendiri (beli produk, review, tanpa editor manual) |
| Akun | Banyak akun dengan peran berbeda: brand, clipper, affiliate |

## 9. Satu inti, banyak profil

| Konsep | Isi |
| --- | --- |
| Profil | Satu akun per platform dengan mode (`brand`, `clipper`, `affiliate`), niche, gaya edit, daftar musik, aturan hashtag, jam tayang |
| Mode brand | Sebar yang sekarang (SKU, harga dari tabel produk) |
| Mode affiliate | Video review sendiri, lower third produk, tautan afiliasi, pengungkapan afiliasi di caption |
| Mode clipper | Segmenter klip dari video panjang kampanye, format caption sesuai kampanye |
| Inti bersama | Ingest, transkrip, rencana edit oleh LLM, render FFmpeg, QC, Telegram, penjadwalan, publisher |

Rekomendasi: jangan buat tiga proyek. Selesaikan Sebar, lalu tambahkan konsep profil ke inti yang sama. Clipper dan affiliate menjadi mode baru, bukan kode salinan.
