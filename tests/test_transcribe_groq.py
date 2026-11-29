from __future__ import annotations

import httpx
import pytest

from config.settings import settings
from sebar.analysis import transcribe as tr
from sebar.engine import PermanentError


def _response(status, payload=None, headers=None):
    return httpx.Response(status, json=payload or {}, headers=headers or {}, request=httpx.Request("POST", tr.GROQ_URL))


@pytest.fixture()
def groq(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "transcribe_provider", "groq")
    monkeypatch.setattr(settings, "groq_api_key", "gsk_dummy")
    monkeypatch.setattr(tr, "_duration", lambda path: 1500.0)
    extracted = []

    def fake_extract(src, dest, offset, length):
        extracted.append((offset, length))
        dest.write_bytes(b"mp3")

    monkeypatch.setattr(tr, "_extract_audio", fake_extract)
    monkeypatch.setattr(tr.time, "sleep", lambda s: None)
    src = tmp_path / "in.mp4"
    src.write_bytes(b"video")
    return src, extracted


def test_chunks_are_offset_onto_the_source_timeline(groq, monkeypatch):
    src, extracted = groq
    sent = []

    def fake_post(url, **kw):
        sent.append(kw["data"])
        return _response(
            200,
            {
                "language": "indonesian",
                "segments": [{"start": 1.0, "end": 2.0, "text": " halo semua "}],
                "words": [{"word": "halo", "start": 1.0, "end": 1.4}, {"word": "semua", "start": 1.5, "end": 2.0}],
            },
        )

    monkeypatch.setattr(tr.httpx, "post", fake_post)
    result = tr.transcribe(src, language="id")

    assert extracted == [(0, 1200), (1200, 300.0)]
    assert sent[0]["language"] == "id" and sent[0]["timestamp_granularities[]"] == ["word", "segment"]
    assert result.language == "id" and result.duration_s == 1500.0
    assert [w["start"] for w in result.words] == [1.0, 1.5, 1201.0, 1201.5]
    assert "00:20:01,000 --> 00:20:02,000\nhalo semua" in result.srt
    assert result.srt.startswith("1\n00:00:01,000 --> 00:00:02,000\nhalo semua\n\n2\n")


def test_rate_limit_is_retried(groq, monkeypatch):
    src, _ = groq
    responses = [_response(429, headers={"retry-after": "3"}), _response(200, {"segments": [], "words": []})] * 2
    monkeypatch.setattr(tr.httpx, "post", lambda url, **kw: responses.pop(0))
    assert tr.transcribe(src).words == []
    assert responses == []


def test_bad_key_is_permanent(groq, monkeypatch):
    src, _ = groq
    monkeypatch.setattr(tr.httpx, "post", lambda url, **kw: _response(401, {"error": "invalid key"}))
    with pytest.raises(PermanentError, match="401"):
        tr.transcribe(src)


def test_missing_key_is_permanent(groq, monkeypatch):
    src, _ = groq
    monkeypatch.setattr(settings, "groq_api_key", "")
    with pytest.raises(PermanentError, match="GROQ_API_KEY"):
        tr.transcribe(src)


def test_unknown_provider_is_permanent(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "transcribe_provider", "cloud")
    with pytest.raises(PermanentError):
        tr.transcribe(tmp_path / "x.mp4")
