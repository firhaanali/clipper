from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import re
import threading
import time
from html import escape
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel
from sqlalchemy import select

from config.settings import settings
from db.models import (
    ClipView,
    EditPlan,
    Platform,
    Post,
    PostStatus,
    Render,
    Video,
    VideoStatus,
)
from db.session import get_session
from sebar.report import record_views
from sebar.specs import load_campaigns

COOKIE = "clipper_upload"
PLATFORMS = ("tiktok", "youtube", "instagram")
LABELS = {"tiktok": "TikTok", "youtube": "YouTube", "instagram": "Instagram"}
RENDER_ORDER = {
    "tiktok": ("tiktok", "youtube"),
    "youtube": ("youtube", "tiktok"),
    "instagram": ("instagram", "tiktok", "youtube"),
}
INSTAGRAM_MAX_HASHTAGS = 5
DAILY_TARGET = 3
YOUTUBE_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
INSTAGRAM_PATH = re.compile(r"^/(reel|reels|p)/[A-Za-z0-9_-]+/?$")

router = APIRouter(prefix="/upload")


LOGIN_MAX_FAILURES = 5
LOGIN_WINDOW_S = 900
_login_failures: dict[str, list[float]] = {}
_login_lock = threading.Lock()


def _reserve_login_attempt(client: str, now: float) -> bool:
    with _login_lock:
        for key in [k for k, times in _login_failures.items() if all(now - t >= LOGIN_WINDOW_S for t in times)]:
            del _login_failures[key]
        attempts = _login_failures.setdefault(client, [])
        if len(attempts) >= LOGIN_MAX_FAILURES:
            return False
        attempts.append(now)
        return True


def _release_login_attempt(client: str, now: float) -> None:
    with _login_lock:
        attempts = _login_failures.get(client, [])
        if now in attempts:
            attempts.remove(now)
        if not attempts:
            _login_failures.pop(client, None)


def _session_value() -> str:
    return hmac.new(
        settings.status_token.encode(), b"upload-page", hashlib.sha256
    ).hexdigest()


def _authed(request: Request) -> bool:
    cookie = request.cookies.get(COOKIE, "")
    return bool(settings.status_token) and hmac.compare_digest(
        cookie.encode(), _session_value().encode()
    )


def _require_auth(request: Request) -> None:
    if not _authed(request):
        raise HTTPException(
            status_code=403, detail="Sesi habis, buka /upload/login lagi."
        )


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _aware(value: dt.datetime) -> dt.datetime:
    return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)


def parse_post_url(platform: str, raw: str) -> tuple[str, str | None]:
    text = raw.strip()
    if not text.startswith(("http://", "https://")):
        text = "https://" + text
    parts = urlsplit(text)
    host = parts.netloc.lower().split(":")[0]
    path = parts.path.rstrip("/")
    if platform == "youtube":
        video_id = ""
        if host == "youtu.be":
            video_id = path.lstrip("/")
        elif host.endswith("youtube.com"):
            if path.startswith("/shorts/"):
                video_id = path.removeprefix("/shorts/")
            elif path == "/watch":
                video_id = (parse_qs(parts.query).get("v") or [""])[0]
        if not YOUTUBE_ID.match(video_id):
            raise ValueError(
                "Bukan link YouTube Shorts. Contoh: https://youtube.com/shorts/abc123XYZ_-"
            )
        return f"https://youtube.com/shorts/{video_id}", video_id
    if platform == "tiktok":
        if not (host == "tiktok.com" or host.endswith(".tiktok.com")) or not path:
            raise ValueError("Bukan link TikTok. Salin dari tombol Share → Copy link.")
        return f"https://{host}{path}", None
    if platform == "instagram":
        if host not in (
            "instagram.com",
            "www.instagram.com",
        ) or not INSTAGRAM_PATH.match(path + "/"):
            raise ValueError(
                "Bukan link Reel Instagram. Contoh: https://www.instagram.com/reel/ABC123/"
            )
        return f"https://www.instagram.com{path}/", None
    raise ValueError("Platform tidak dikenal.")


def caption_for(platform: str, plan: dict, spec) -> dict[str, str]:
    sections = plan.get("platforms") or {}
    section = (
        sections.get(platform)
        or sections.get("tiktok")
        or sections.get("youtube")
        or {}
    )
    keys = ("description", "caption") if platform == "youtube" else ("caption", "description")
    body = section.get(keys[0]) or section.get(keys[1]) or ""
    hashtags = list(section.get("hashtags") or [])
    if platform == "instagram":
        hashtags = hashtags[:INSTAGRAM_MAX_HASHTAGS]
    required = spec.required_for(platform) if spec else ""
    title = ""
    if platform == "youtube":
        title = (
            section.get("title") or (sections.get("youtube") or {}).get("title") or ""
        )
    return {
        "title": title,
        "text": "\n\n".join(
            part for part in (body, " ".join(hashtags), required) if part
        ),
        "hint": section.get("sound_hint", "") if platform == "tiktok" else "",
    }


def _pick_render(renders: list[Render], platform: str) -> Render | None:
    for name in RENDER_ORDER[platform]:
        matches = [r for r in renders if r.platform.value == name]
        if matches:
            return max(matches, key=lambda r: (r.plan_version, r.id))
    return None


def _clip(session, video_id: int) -> Video:
    video = session.get(Video, video_id)
    if (
        video is None
        or video.parent_id is None
        or video.status not in (VideoStatus.approved, VideoStatus.completed)
    ):
        raise ValueError(f"Klip {video_id} tidak ditemukan atau belum disetujui.")
    return video


def build_queue(platform: str) -> list[dict]:
    campaigns = load_campaigns()
    with get_session() as session:
        clips = session.scalars(
            select(Video)
            .where(
                Video.parent_id.is_not(None),
                Video.status.in_([VideoStatus.approved, VideoStatus.completed]),
            )
            .order_by(Video.clip_score.desc().nulls_last(), Video.id)
        ).all()
        ids = [c.id for c in clips]
        renders: dict[int, list[Render]] = {}
        for r in session.scalars(select(Render).where(Render.video_id.in_(ids))):
            renders.setdefault(r.video_id, []).append(r)
        plans = {
            (p.video_id, p.version): p.plan_json
            for p in session.scalars(select(EditPlan).where(EditPlan.video_id.in_(ids)))
        }
        posts = {
            p.video_id: p
            for p in session.scalars(
                select(Post).where(
                    Post.video_id.in_(ids), Post.platform == Platform(platform)
                )
            )
        }
        views = {
            v.video_id: v.views
            for v in session.scalars(
                select(ClipView).where(
                    ClipView.video_id.in_(ids), ClipView.platform == Platform(platform)
                )
            )
        }
        items = []
        for clip in clips:
            render = _pick_render(renders.get(clip.id, []), platform)
            if render is None or not Path(render.file_path).exists():
                continue
            post = posts.get(clip.id)
            items.append(
                {
                    "id": clip.id,
                    "campaign": clip.campaign or "-",
                    "score": clip.clip_score,
                    "duration": render.duration_s,
                    "render_id": render.id,
                    "caption": caption_for(
                        platform,
                        plans.get((clip.id, render.plan_version)) or {},
                        campaigns.get(clip.campaign or ""),
                    ),
                    "post": None
                    if post is None
                    else {
                        "url": post.url
                        or (
                            f"https://youtube.com/shorts/{post.external_id}"
                            if platform == "youtube"
                            and post.external_id
                            and post.external_id != "DRYRUN"
                            else ""
                        ),
                        "manual": post.url is not None,
                        "status": post.status.value,
                        "published_at": post.published_at or post.scheduled_at,
                    },
                    "views": views.get(clip.id),
                }
            )
        return items


def posted_today(platform: str) -> int:
    tz = ZoneInfo(settings.timezone)
    start = _now().astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    with get_session() as session:
        rows = session.scalars(
            select(Post.published_at).where(
                Post.platform == Platform(platform),
                Post.status == PostStatus.published,
                Post.published_at.is_not(None),
            )
        ).all()
    return sum(1 for when in rows if _aware(when) >= start)


def save_manual_post(video_id: int, platform: str, raw_url: str) -> str:
    url, external_id = parse_post_url(platform, raw_url)
    with get_session() as session:
        _clip(session, video_id)
        clash = session.scalar(
            select(Post).where(Post.url == url, Post.video_id != video_id)
        )
        if clash is not None:
            raise ValueError(f"Link ini sudah dipakai untuk klip {clash.video_id}.")
        post = session.scalar(
            select(Post).where(
                Post.video_id == video_id, Post.platform == Platform(platform)
            )
        )
        if post is not None and post.url is None:
            raise ValueError("Klip ini sudah diupload otomatis ke platform ini.")
        if post is None:
            render = _pick_render(
                list(
                    session.scalars(select(Render).where(Render.video_id == video_id))
                ),
                platform,
            )
            if render is None:
                raise ValueError(f"Klip {video_id} belum punya video.")
            post = Post(
                video_id=video_id,
                render_id=render.id,
                platform=Platform(platform),
                status=PostStatus.published,
                published_at=_now(),
            )
            session.add(post)
        post.url = url
        post.external_id = external_id
    return url


def _manual_post(session, video_id: int, platform: str) -> Post:
    post = session.scalar(
        select(Post).where(
            Post.video_id == video_id, Post.platform == Platform(platform)
        )
    )
    if post is None:
        raise ValueError("Belum ada link untuk klip ini.")
    return post


def delete_manual_post(video_id: int, platform: str) -> None:
    with get_session() as session:
        post = _manual_post(session, video_id, platform)
        if post.url is None:
            raise ValueError("Postingan otomatis tidak bisa dihapus dari sini.")
        session.delete(post)


def mark_submitted(video_id: int, platform: str, done: bool) -> None:
    with get_session() as session:
        post = _manual_post(session, video_id, platform)
        post.submitted_at = _now() if done else None


def build_submit_items() -> list[dict]:
    campaigns = load_campaigns()
    with get_session() as session:
        rows = session.execute(
            select(Post, Video.campaign)
            .join(Video, Video.id == Post.video_id)
            .where(Post.status == PostStatus.published)
            .order_by(Post.published_at.desc())
        ).all()
    items = []
    for post, campaign in rows:
        url = post.url
        if (
            url is None
            and post.platform == Platform.youtube
            and post.external_id
            and post.external_id != "DRYRUN"
        ):
            url = f"https://youtube.com/shorts/{post.external_id}"
        if not url:
            continue
        spec = campaigns.get(campaign or "")
        items.append(
            {
                "video_id": post.video_id,
                "platform": post.platform.value,
                "url": url,
                "campaign": campaign or "-",
                "campaign_name": spec.name if spec else (campaign or "-"),
                "whop_url": spec.whop_url if spec else "",
                "published_at": post.published_at,
                "submitted": post.submitted_at is not None,
            }
        )
    return items


CSS = """
:root{--bg:#f4f2ee;--card:#fff;--ink:#1c1b19;--muted:#6b675f;--line:#e2ded6;--accent:#0f6e56;--accent-ink:#fff;--warn:#a3341c;--chip:#ebe7df}
@media (prefers-color-scheme:dark){:root{--bg:#151514;--card:#1f1e1c;--ink:#ecebe7;--muted:#a19d94;--line:#34322e;--accent:#3fb68f;--accent-ink:#0d1a15;--warn:#f08a6c;--chip:#2a2926}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
main{max-width:640px;margin:0 auto;padding:12px 16px 48px}
h1{font-size:20px;margin:8px 0 4px}
nav{display:flex;gap:6px;overflow-x:auto;margin:12px 0}
nav a{flex:none;padding:8px 12px;border-radius:999px;background:var(--chip);color:var(--ink);text-decoration:none;font-size:14px}
nav a.on{background:var(--accent);color:var(--accent-ink);font-weight:600}
.meta{color:var(--muted);font-size:14px;margin:0 0 12px}
.clip{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px;margin:0 0 14px}
.clip header{display:flex;justify-content:space-between;gap:8px;font-size:14px;color:var(--muted);margin-bottom:8px}
.clip header b{color:var(--ink)}
video{width:100%;max-height:55vh;background:#000;border-radius:8px;display:block}
label{display:block;font-size:13px;color:var(--muted);margin:10px 0 4px}
textarea,input{width:100%;font:inherit;font-size:15px;color:var(--ink);background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:8px}
.row{display:flex;gap:8px;margin-top:6px}
.row input{flex:1}
button,.btn{flex:none;display:inline-flex;align-items:center;justify-content:center;min-height:40px;padding:0 14px;border:0;border-radius:8px;background:var(--chip);color:var(--ink);font:inherit;font-size:14px;font-weight:600;text-decoration:none;cursor:pointer}
button.primary,.btn.primary{background:var(--accent);color:var(--accent-ink)}
button.link{background:none;color:var(--warn);padding:0 4px}
.btn.full{width:100%;margin-top:8px}
.hint{font-size:13px;color:var(--muted);margin:6px 0 0}
.done{font-size:14px;margin-top:10px;word-break:break-all}
.done a{color:var(--accent)}
details{margin-top:18px}
summary{cursor:pointer;font-weight:600;margin-bottom:10px}
.item{display:flex;align-items:center;gap:10px;padding:10px 0;border-top:1px solid var(--line);font-size:14px}
.item .u{flex:1;min-width:0;word-break:break-all}
.item .u a{color:var(--ink)}
.item input[type=checkbox]{width:22px;height:22px;flex:none}
.off{position:absolute;left:-9999px}
.empty{color:var(--muted);padding:24px 0;text-align:center}
"""

JS = """
function copyFrom(id, btn){
  const el = document.getElementById(id);
  el.focus(); el.select(); el.setSelectionRange(0, el.value.length);
  let ok = false;
  try { ok = document.execCommand('copy'); } catch (e) {}
  if (!ok && navigator.clipboard) { navigator.clipboard.writeText(el.value); ok = true; }
  el.blur();
  const label = btn.textContent;
  btn.textContent = ok ? 'Tersalin' : 'Salin manual';
  setTimeout(() => { btn.textContent = label; }, 1500);
}
async function api(path, body, anchor){
  const res = await fetch(path, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  if (!res.ok) {
    let detail = 'Gagal menyimpan.';
    try { detail = (await res.json()).detail || detail; } catch (e) {}
    alert(detail);
    return false;
  }
  if (anchor) history.replaceState(null, '', '#' + anchor);
  location.reload();
  return false;
}
function savePost(ev, id, platform){
  ev.preventDefault();
  return api('/upload/api/post', {video_id: id, platform: platform, url: ev.target.url.value}, 'clip-' + id);
}
function saveViews(ev, id, platform){
  ev.preventDefault();
  return api('/upload/api/views', {video_id: id, platform: platform, views: parseInt(ev.target.views.value.replace(/\\D/g, '') || '0', 10)}, 'clip-' + id);
}
function removePost(id, platform){
  if (confirm('Hapus link klip ' + id + '?')) api('/upload/api/post/delete', {video_id: id, platform: platform}, 'clip-' + id);
}
function setSubmitted(box, id, platform){
  api('/upload/api/submitted', {video_id: id, platform: platform, done: box.checked}, null);
}
"""


def _page(title: str, body: str) -> HTMLResponse:
    return HTMLResponse(
        f"<!doctype html><html lang='id'><head><meta charset='utf-8'>"
        f"<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<meta name='robots' content='noindex'><title>{escape(title)}</title>"
        f"<style>{CSS}</style></head><body><main>{body}</main><script>{JS}</script></body></html>",
        headers={"Cache-Control": "no-store"},
    )


def _fmt_time(value: dt.datetime | None) -> str:
    if value is None:
        return ""
    return _aware(value).astimezone(ZoneInfo(settings.timezone)).strftime("%d/%m %H:%M")


def _fmt_duration(seconds: float | None) -> str:
    if not seconds:
        return ""
    s = int(round(seconds))
    return f"{s // 60}:{s % 60:02d}"


def _nav(active: str, queue_counts: dict[str, int], submit_count: int) -> str:
    links = []
    for p in PLATFORMS:
        cls = " class='on'" if p == active else ""
        links.append(
            f"<a{cls} href='/upload?p={p}'>{LABELS[p]} · {queue_counts[p]}</a>"
        )
    cls = " class='on'" if active == "setor" else ""
    links.append(f"<a{cls} href='/upload?p=setor'>Setor · {submit_count}</a>")
    return "<nav>" + "".join(links) + "</nav>"


def _clip_card(item: dict, platform: str) -> str:
    cid = item["id"]
    cap = item["caption"]
    score = f" · skor {item['score']:.0f}" if item["score"] is not None else ""
    parts = [
        f"<article class='clip' id='clip-{cid}'>",
        f"<header><span><b>Klip {cid}</b> · {escape(item['campaign'])}{score}</span><span>{_fmt_duration(item['duration'])}</span></header>",
        f"<video src='/upload/video/{item['render_id']}' preload='metadata' controls playsinline></video>",
        f"<a class='btn full' href='/upload/video/{item['render_id']}?download=1&amp;p={platform}'>Unduh video</a>",
    ]
    if platform == "youtube":
        parts.append(
            f"<label for='t-{cid}'>Judul</label><textarea id='t-{cid}' rows='2'>{escape(cap['title'])}</textarea>"
            f"<div class='row'><button type='button' onclick=\"copyFrom('t-{cid}',this)\">Salin judul</button></div>"
        )
    label = "Deskripsi" if platform == "youtube" else "Caption"
    parts.append(
        f"<label for='c-{cid}'>{label}</label><textarea id='c-{cid}' rows='5'>{escape(cap['text'])}</textarea>"
        f"<div class='row'><button type='button' onclick=\"copyFrom('c-{cid}',this)\">Salin {label.lower()}</button></div>"
    )
    if cap["hint"]:
        parts.append(f"<p class='hint'>Saran gaya lagu: {escape(cap['hint'])}</p>")
    post = item["post"]
    if post is None:
        parts.append(
            f"<form onsubmit=\"return savePost(event,{cid},'{platform}')\">"
            f"<label for='u-{cid}'>Sudah diupload? Tempel link postingannya</label>"
            f"<div class='row'><input id='u-{cid}' name='url' type='url' inputmode='url' required "
            f"placeholder='Link {LABELS[platform]}'><button class='primary'>Simpan</button></div></form>"
        )
    else:
        link = (
            f"<a href='{escape(post['url'])}' target='_blank' rel='noopener'>{escape(post['url'])}</a>"
            if post["url"]
            else "menunggu jadwal upload otomatis"
        )
        how = "manual" if post["manual"] else "otomatis"
        parts.append(
            f"<p class='done'>Diupload {how} {_fmt_time(post['published_at'])}: {link}</p>"
        )
        if post["manual"]:
            parts.append(
                f"<div class='row'><button type='button' class='link' onclick=\"removePost({cid},'{platform}')\">Hapus link</button></div>"
            )
        views = "" if item["views"] is None else str(item["views"])
        parts.append(
            f"<form onsubmit=\"return saveViews(event,{cid},'{platform}')\">"
            f"<label for='v-{cid}'>Jumlah view sekarang</label>"
            f"<div class='row'><input id='v-{cid}' name='views' inputmode='numeric' value='{views}' placeholder='0'>"
            f"<button>Simpan view</button></div></form>"
        )
    parts.append("</article>")
    return "".join(parts)


def _platform_body(platform: str, items: list[dict]) -> str:
    waiting = [i for i in items if i["post"] is None]
    done = [i for i in items if i["post"] is not None]
    today = posted_today(platform)
    body = [
        f"<p class='meta'>Hari ini {today} dari target {DAILY_TARGET} klip di {LABELS[platform]}. "
        f"Klip diurutkan dari skor tertinggi. Setelah upload, tempel link-nya agar masuk daftar setor.</p>"
    ]
    if not waiting:
        body.append("<p class='empty'>Semua klip sudah diupload ke platform ini.</p>")
    body += [_clip_card(i, platform) for i in waiting]
    if done:
        body.append(f"<details><summary>Sudah diupload ({len(done)})</summary>")
        body += [_clip_card(i, platform) for i in done]
        body.append("</details>")
    return "".join(body)


def _submit_body(items: list[dict]) -> str:
    if not items:
        return "<p class='empty'>Belum ada link postingan. Tempel link di tab platform setelah upload.</p>"
    body = [
        "<p class='meta'>Setor setiap link di halaman kampanye, lalu centang. Biarkan postingan tayang minimal 30 hari.</p>"
    ]
    campaigns: dict[str, list[dict]] = {}
    for item in items:
        campaigns.setdefault(item["campaign"], []).append(item)
    for code, rows in sorted(campaigns.items()):
        first = rows[0]
        body.append(
            f"<article class='clip'><header><b>{escape(first['campaign_name'])}</b><span>{escape(code)}</span></header>"
        )
        if first["whop_url"]:
            body.append(
                f"<a class='btn primary full' href='{escape(first['whop_url'])}' target='_blank' rel='noopener'>Buka halaman kampanye</a>"
            )
        pending = [r for r in rows if not r["submitted"]]
        done = [r for r in rows if r["submitted"]]
        body += [_submit_row(r, n) for n, r in enumerate(pending)]
        if not pending:
            body.append("<p class='empty'>Semua link sudah disetor.</p>")
        if done:
            body.append(f"<details><summary>Sudah disetor ({len(done)})</summary>")
            body += [_submit_row(r, n + len(pending)) for n, r in enumerate(done)]
            body.append("</details>")
        body.append("</article>")
    return "".join(body)


def _submit_row(row: dict, n: int) -> str:
    checked = " checked" if row["submitted"] else ""
    rid = f"s-{escape(row['campaign'])}-{n}"
    return (
        f"<div class='item'><input type='checkbox'{checked} aria-label='Sudah disetor' "
        f"onchange=\"setSubmitted(this,{row['video_id']},'{row['platform']}')\">"
        f"<div class='u'>Klip {row['video_id']} · {LABELS[row['platform']]} · {_fmt_time(row['published_at'])}<br>"
        f"<a href='{escape(row['url'])}' target='_blank' rel='noopener'>{escape(row['url'])}</a></div>"
        f"<textarea id='{rid}' class='off'>{escape(row['url'])}</textarea>"
        f"<button type='button' onclick=\"copyFrom('{rid}',this)\">Salin</button></div>"
    )


class LoginBody(BaseModel):
    token: str


class PostBody(BaseModel):
    video_id: int
    platform: str
    url: str = ""


class ViewsBody(BaseModel):
    video_id: int
    platform: str
    views: int


class SubmittedBody(BaseModel):
    video_id: int
    platform: str
    done: bool


def _check_platform(platform: str) -> None:
    if platform not in PLATFORMS:
        raise HTTPException(status_code=400, detail="Platform tidak dikenal.")


def _run(action, *args):
    try:
        return action(*args)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get("/login", response_class=HTMLResponse)
def login_page() -> HTMLResponse:
    if not settings.status_token:
        return _page(
            "Clipper",
            "<h1>Clipper</h1><p>Isi STATUS_TOKEN di .env lalu jalankan ulang server.</p>",
        )
    return _page(
        "Masuk Clipper",
        """
<h1>Antrean Upload</h1>
<p class='meta'>Masukkan STATUS_TOKEN dari file .env. Cukup sekali per perangkat.</p>
<form onsubmit="return login(event)">
<input name='token' type='password' autocomplete='current-password' required placeholder='Token'>
<div class='row'><button class='primary'>Masuk</button></div></form>
<script>
async function login(ev){
  ev.preventDefault();
  const res = await fetch('/upload/login', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({token: ev.target.token.value})});
  if (res.ok) location.href = '/upload'; else { let d = 'Token salah.'; try { d = (await res.json()).detail || d; } catch (e) {} alert(d); }
  return false;
}
</script>""",
    )


@router.post("/login")
def login(request: Request, body: LoginBody) -> Response:
    client = request.client.host if request.client else "-"
    now = time.monotonic()
    if not _reserve_login_attempt(client, now):
        raise HTTPException(status_code=429, detail="Terlalu banyak percobaan. Coba lagi 15 menit lagi.")
    expected = settings.status_token
    if not expected or not hmac.compare_digest(body.token.strip().encode(), expected.encode()):
        raise HTTPException(status_code=403, detail="Token salah.")
    _release_login_attempt(client, now)
    response = Response(status_code=204)
    response.set_cookie(
        COOKIE,
        _session_value(),
        max_age=30 * 86400,
        httponly=True,
        secure=True,
        samesite="strict",
        path="/upload",
    )
    return response


@router.get("", response_class=HTMLResponse)
def upload_page(request: Request, p: str = "tiktok") -> Response:
    if not _authed(request):
        return RedirectResponse("/upload/login", status_code=303)
    active = p if p in PLATFORMS or p == "setor" else "tiktok"
    queues = {platform: build_queue(platform) for platform in PLATFORMS}
    counts = {
        platform: sum(1 for i in items if i["post"] is None)
        for platform, items in queues.items()
    }
    submit_items = build_submit_items()
    pending = sum(1 for i in submit_items if not i["submitted"])
    body = "<h1>Antrean Upload</h1>" + _nav(active, counts, pending)
    body += (
        _submit_body(submit_items)
        if active == "setor"
        else _platform_body(active, queues[active])
    )
    return _page("Antrean Upload", body)


@router.get("/video/{render_id}")
def video_file(
    request: Request, render_id: int, download: int = 0, p: str = ""
) -> FileResponse:
    _require_auth(request)
    with get_session() as session:
        render = session.get(Render, render_id)
    if render is None or not Path(render.file_path).exists():
        raise HTTPException(status_code=404, detail="Video tidak ditemukan.")
    if not download:
        return FileResponse(render.file_path, media_type="video/mp4")
    name = (
        f"{p if p in PLATFORMS else render.platform.value}-clip-{render.video_id}.mp4"
    )
    return FileResponse(render.file_path, media_type="video/mp4", filename=name)


@router.post("/api/post")
def api_save_post(request: Request, body: PostBody) -> dict:
    _require_auth(request)
    _check_platform(body.platform)
    return {"url": _run(save_manual_post, body.video_id, body.platform, body.url)}


@router.post("/api/post/delete")
def api_delete_post(request: Request, body: PostBody) -> dict:
    _require_auth(request)
    _check_platform(body.platform)
    _run(delete_manual_post, body.video_id, body.platform)
    return {"ok": True}


@router.post("/api/views")
def api_views(request: Request, body: ViewsBody) -> dict:
    _require_auth(request)
    _check_platform(body.platform)
    message = record_views(body.video_id, body.platform, body.views)
    if not message.startswith("Tercatat"):
        raise HTTPException(status_code=400, detail=message)
    return {"message": message}


@router.post("/api/submitted")
def api_submitted(request: Request, body: SubmittedBody) -> dict:
    _require_auth(request)
    _check_platform(body.platform)
    _run(mark_submitted, body.video_id, body.platform, body.done)
    return {"ok": True}
