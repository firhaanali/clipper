# PRD — Clipper: Pemotong Klip untuk Kampanye CPM

Draf 2 · 2026-11-26 · Pemilik: Firhan

## Ringkasan

Pemilik mengikuti kampanye clipping (dibayar per 1.000 view terverifikasi). Sistem mengambil video panjang yang disediakan kampanye, mencari momen terbaik, memotongnya menjadi klip vertikal bersubtitle, lalu meminta persetujuan di Telegram. Unggahan ke TikTok dan YouTube Shorts dilakukan **manual** di tahap awal.

Keputusan 2026-11-26: pemilik memilih membangun MVP sekarang, paralel dengan validasi Tahap 0. Arah proyek: salinan Sebar terpisah di folder ini (sama seperti affiliate). MVP Tahap 1–4 sudah dibangun, termasuk input view dan laporan (F9, F10). Rancangan awal ada di [DESIGN-CLIPPER.md](DESIGN-CLIPPER.md).

## Perubahan dari draf 1

| Hal | Draf 1 | Draf 2 | Alasan |
| --- | --- | --- | --- |
| Urutan kerja | Langsung bangun | Validasi manual 2–4 minggu dulu | Penghasilan ditentukan view, bukan tooling |
| Unggah | API YouTube dan TikTok | Manual untuk keduanya di MVP | API YouTube dari proyek belum diaudit mengunci video privat; audit TikTok sulit untuk alat pribadi |
| Pelacak view | Fitur Medium | Ditunda, tergantung cara kampanye memverifikasi view | Platform kampanye biasanya sudah melacak view dan payout |
| Reframe | Deteksi wajah umum | Satu pembicara dulu, multi-pembicara ditunda | Deteksi pembicara aktif jauh lebih rumit |
| Arah proyek | Proyek baru | Diputuskan setelah validasi: mode di Sebar atau proyek terpisah | Bertentangan dengan rekomendasi DESIGN.md bagian 9 |
| Estimasi | 1 sesi per tahap | MVP sekitar 2–4 minggu kerja efektif | Perkiraan lama terlalu optimis |

## Tujuan, non-tujuan, metrik

| Jenis | Isi |
| --- | --- |
| Tujuan | Membuktikan kampanye CPM menghasilkan view yang layak sebelum membangun |
| Tujuan | Dari satu video panjang, hasilkan 5–10 kandidat klip siap tinjau |
| Tujuan | Klip memenuhi aturan kampanye (durasi, caption, tautan, kredit) |
| Non-tujuan | Memotong konten tanpa izin kampanye atau pemilik |
| Non-tujuan | Memalsukan view atau mengelola akun massal untuk spam |
| Non-tujuan | Memilih lagu trending otomatis |
| Non-tujuan (MVP) | Unggah otomatis via API, pelacak view, reframe multi-pembicara |
| Metrik validasi | Rata-rata view per klip dan pendapatan per jam kerja selama Tahap 0 |
| Metrik | Minimal 50% kandidat teratas lolos tinjau pemilik |
| Metrik | Waktu dari video panjang sampai kandidat siap kurang dari 30 menit untuk video 1 jam (Whisper di GPU atau Apple Silicon) |
| Metrik | Nol klip melanggar aturan kampanye, dijaga lewat tinjauan manual |

## Gerbang keputusan (akhir Tahap 0)

| Hasil validasi | Keputusan |
| --- | --- |
| Pendapatan per jam di bawah target pemilik | Hentikan, atau tetap pakai alat jadi (Opus Clip) tanpa membangun |
| Layak, dan Sebar sudah stabil | Bangun clipper sebagai mode atau profil di inti Sebar |
| Layak, tetapi Sebar belum siap | Bangun MVP terpisah yang sempit, rencanakan penggabungan nanti |
| Bottleneck ada di memilih dan mengedit klip | Bangun Tahap 1–3 |
| Bottleneck ada di distribusi atau akun | Jangan bangun; fokus ke akun dan niche |

## Pengguna

| Pengguna | Kebutuhan |
| --- | --- |
| Pemilik (clipper) | Menaruh video sumber, meninjau kandidat, mengunggah klip yang disetujui |

## Alur MVP

| Langkah | Isi |
| --- | --- |
| 1 | Video panjang masuk folder Drive per kampanye |
| 2 | Transkrip Whisper dengan penanda waktu per kata |
| 3 | LLM menilai segmen (hook, kejelasan, emosi, berdiri sendiri) dan mengusulkan kandidat |
| 4 | Potong di batas kalimat, reframe 9:16 (wajah satu pembicara atau titik tengah) |
| 5 | Subtitle gaya clipper, QC otomatis |
| 6 | Telegram: kandidat berisi video (dikompres di bawah 50 MB atau tautan), skor, alasan, tombol setujui atau tolak |
| 7 | Klip yang disetujui beserta caption sesuai format kampanye siap diunggah manual |

## Kebutuhan fungsional

| ID | Kebutuhan | Prioritas | Tahap |
| --- | --- | --- | --- |
| F1 | Daftar kampanye (nama, aturan, durasi, format caption, tarif per 1.000 view) di konfigurasi | High | MVP |
| F2 | Ingest per kampanye dari Drive | High | MVP |
| F3 | Segmenter dan pemilih klip dengan skor dan alasan | High | MVP |
| F4 | Pemotongan di batas kalimat, durasi 20–60 detik sesuai kampanye | High | MVP |
| F5 | Reframe 9:16 untuk satu pembicara, fallback titik tengah | Medium | MVP |
| F6 | Subtitle dan QC otomatis | High | MVP |
| F7 | Persetujuan Telegram per klip | High | MVP |
| F8 | Paket unggah manual: file klip dan caption siap salin | High | MVP |
| F11 | Pencegahan duplikat: satu klip tidak disiapkan atau diunggah dua kali ke platform yang sama | High | MVP |
| F12 | Unggah YouTube Shorts via API setelah lolos audit kepatuhan Google | Medium | Lanjutan |
| F13 | Reframe multi-pembicara (deteksi pembicara aktif) | Low | Lanjutan |
| F9 | Pelacak view (hanya jika kampanye tidak menyediakan) | Low | Lanjutan |
| F10 | Laporan mingguan: klip, view, estimasi komisi per kampanye | Low | Lanjutan |
| F14 | Unggah TikTok via Content Posting API setelah audit | Low | Lanjutan, mungkin tidak pernah |

## Kebutuhan non-fungsional

| Hal | Syarat |
| --- | --- |
| Hak cipta | Hanya sumber dari kampanye yang mengizinkan clipping, catat kampanye di tiap klip, waspadai musik di video sumber |
| Batas frekuensi | Maksimal 1–3 klip per hari per akun |
| Akun | Hindari banyak akun di perangkat atau IP yang sama tanpa membaca aturan platform |
| Keamanan | Rahasia hanya di `.env` |
| Idempoten | Setiap langkah aman diulang |
| Biaya | LLM hanya menilai transkrip (teks), bukan video |
| Performa | Whisper jalan di GPU atau Apple Silicon; deteksi wajah pada sampel 2–5 fps |

## Komponen

| Komponen | Sumber | Catatan |
| --- | --- | --- |
| Engine langkah, Celery, ingest Drive, Whisper, FFmpeg, QC, LLM, Telegram | Sebar (jika arah "mode di Sebar") | Kode Sebar belum diperiksa, kesiapannya perlu dicek dulu |
| Segmenter | Baru | Inti nilai proyek |
| Reframe satu pembicara | Baru | MediaPipe atau sejenis |
| Konfigurasi kampanye | Baru | |
| Publisher YouTube | Sebar | Tetap butuh audit API agar video tidak terkunci privat |

## Tahapan

| Tahap | Isi | Perkiraan |
| --- | --- | --- |
| 0 | Pilih 1–2 kampanye, baca syarat, buat klip dengan alat jadi atau manual, unggah manual, catat view dan jam kerja | 2–4 minggu |
| Gerbang | Putuskan lanjut atau berhenti, dan pilih arah proyek | — |
| 1 | Kerangka (mode di Sebar atau proyek terpisah), konfigurasi kampanye, ingest, transkrip | 3–5 hari |
| 2 | Segmenter dan pemilih klip, diuji pada data dan klip dari Tahap 0 | 1–2 minggu |
| 3 | Reframe satu pembicara, subtitle, QC | 3–5 hari |
| 4 | Persetujuan Telegram dan paket unggah manual | 2–3 hari |
| Paralel | Ajukan audit kepatuhan YouTube API sejak Tahap 1 | Tergantung Google |
| 5 | Fitur lanjutan (F9, F10, F12, F13, F14) sesuai kebutuhan nyata | — |

## Risiko

| Risiko | Priority | Penanganan |
| --- | --- | --- |
| Penghasilan tidak menutup waktu (median sekitar $1 per 1.000 view, sebaran view timpang) | High | Validasi di Tahap 0 sebelum membangun |
| Video YouTube via API terkunci privat | High | Unggah manual, ajukan audit sejak awal |
| Audit API TikTok ditolak | Medium | Unggah manual permanen |
| Anggaran kampanye habis sebelum klip tayang | Medium | Utamakan kecepatan posting, bukan otomasi penuh |
| Pelanggaran hak cipta, termasuk musik | Medium | Hanya kampanye resmi, catat sumber |
| Kampanye menolak klip | Medium | Ikuti format caption dan tautan, tinjau manual |
| Akun banyak dianggap pelanggaran | Medium | Mulai dengan satu akun per platform |
| Klip terpotong di tengah konteks | Low | Potong di batas kalimat, tinjau manual |

## Pertanyaan terbuka

| No | Pertanyaan | Mempengaruhi |
| --- | --- | --- |
| 1 | Kampanye CPM mana dan platform pembayarannya | Tahap 0, F1 |
| 2 | Bahasa video sumber (Indonesia atau Inggris) dan bahasa subtitle | Model Whisper, F6 |
| 3 | Satu akun atau beberapa akun untuk clipper | Risiko akun |
| 4 | Cara kampanye memverifikasi view (tautan akun, tag, kode) | Perlu tidaknya F9 dan F10 |
| 5 | Target pendapatan per jam kerja yang dianggap layak | Gerbang keputusan |
| 6 | Status kesiapan Sebar | Arah proyek |
