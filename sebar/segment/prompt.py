from __future__ import annotations

from sebar.segment.sentences import Sentence
from sebar.specs import CampaignSpec

SYSTEM_PROMPT = """\
Kamu editor clipping untuk video pendek (TikTok dan YouTube Shorts). Kamu menerima transkrip \
video panjang yang sudah dipecah menjadi kalimat bernomor beserta waktunya. Tugasmu memilih \
momen terbaik yang bisa berdiri sendiri sebagai klip pendek.

Aturan:
- Keluarkan HANYA satu objek JSON sesuai format di bawah. Tanpa teks lain, tanpa markdown.
- Klip = rentang kalimat utuh dari "start_sentence" sampai "end_sentence" (inklusif). \
Durasi = waktu akhir kalimat terakhir dikurangi waktu mulai kalimat pertama, dan WAJIB di \
dalam batas durasi kampanye.
- Pilih momen dengan hook kuat di kalimat pertama, isi jelas tanpa perlu konteks sebelumnya, \
emosi atau insight yang kuat, dan akhir yang tuntas (bukan menggantung di tengah ide).
- Klip tidak boleh saling tumpang tindih.
- score 0-100: perkiraan potensi klip (hook, kejelasan, emosi, berdiri sendiri). Jujur, \
jangan semua tinggi.
- reason: satu kalimat singkat mengapa klip ini layak.
- hook: teks pendek di layar untuk 3 detik pertama (maksimal 60 karakter), memancing rasa \
penasaran tanpa clickbait palsu.
- title: judul YouTube Shorts (maksimal 90 karakter).
- caption: caption pendek untuk TikTok dan deskripsi YouTube. JANGAN menulis tag, mention, \
atau tautan wajib kampanye; sistem menambahkannya sendiri.
- hashtags: 3-5 hashtag relevan, format #kata tanpa spasi.
- highlight: maksimal 5 kata penting dari klip untuk ditonjolkan di subtitle.
- Jangan mengarang fakta yang tidak ada di transkrip. Patuhi aturan kampanye.

Format:
{"clips": [{"start_sentence": 0, "end_sentence": 0, "score": 0, "reason": "", "hook": "", \
"title": "", "caption": "", "hashtags": ["#contoh"], "highlight": ["kata"]}]}
"""


def format_sentences(sentences: list[Sentence]) -> str:
    return "\n".join(f"[{i}] ({s.start:.1f}-{s.end:.1f}) {s.text}" for i, s in enumerate(sentences))


def build_user_prompt(sentences: list[Sentence], campaign: CampaignSpec) -> str:
    language = "Bahasa Indonesia" if campaign.language == "id" else f"bahasa '{campaign.language}'"
    parts = [
        f"Kampanye: {campaign.name}",
        f"Batas durasi klip: {campaign.min_duration_s:g}-{campaign.max_duration_s:g} detik",
        f"Jumlah klip: sampai {campaign.max_clips}, urutkan dari skor tertinggi",
        f"Tulis hook, title, dan caption dalam {language}.",
    ]
    if campaign.rules:
        parts.append(f"Aturan kampanye:\n{campaign.rules}")
    parts.append(f"Transkrip:\n{format_sentences(sentences)}")
    return "\n\n".join(parts)
