from __future__ import annotations

import hmac
import json
from pathlib import Path
import re
from typing import Any

from fastapi import APIRouter, Header, HTTPException
import httpx

from config.settings import settings
from sebar.approval.decide import decide

router = APIRouter()

_CALLBACK_RE = re.compile(r"^[ar]:\d+:\d+$")


def approver_ids() -> set[int]:
    ids: set[int] = set()
    if not settings.telegram_bot_token:
        return ids
    for item in settings.telegram_approver_chat_ids.split(","):
        s = item.strip()
        if s:
            try:
                ids.add(int(s))
            except ValueError:
                pass
    return ids


def _sanitize_error(exc: Exception) -> RuntimeError:
    token = settings.telegram_bot_token
    msg = str(exc).replace(token, "[REDACTED]") if token else str(exc)
    return RuntimeError(msg)


def send_message(
    chat_id: int, text: str, reply_markup: dict[str, Any] | None = None
) -> None:
    url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage"
    payload: dict[str, Any] = {"chat_id": chat_id, "text": text}
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    try:
        response = httpx.post(url, json=payload, timeout=10.0)
        response.raise_for_status()
    except Exception as e:
        raise _sanitize_error(e) from None


def send_video(
    chat_id: int,
    path: Path | str,
    caption: str,
    reply_markup: dict[str, Any] | None = None,
    *,
    width: int | None = None,
    height: int | None = None,
    duration_s: float | None = None,
) -> int:
    url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendVideo"
    p = Path(path)
    data: dict[str, Any] = {
        "chat_id": str(chat_id),
        "caption": caption,
        "supports_streaming": "true",
    }
    if width and height:
        data["width"] = str(width)
        data["height"] = str(height)
    if duration_s:
        data["duration"] = str(round(duration_s))
    if reply_markup is not None:
        data["reply_markup"] = json.dumps(reply_markup)

    try:
        with open(p, "rb") as f:
            files = {"video": (p.name, f, "video/mp4")}
            response = httpx.post(url, data=data, files=files, timeout=60.0)
            response.raise_for_status()
    except Exception as e:
        raise _sanitize_error(e) from None

    res_json = response.json()
    return int(res_json["result"]["message_id"])


def answer_callback(callback_id: str, text: str) -> None:
    url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/answerCallbackQuery"
    payload = {
        "callback_query_id": callback_id,
        "text": text,
    }
    try:
        response = httpx.post(url, json=payload, timeout=10.0)
        response.raise_for_status()
    except Exception as e:
        raise _sanitize_error(e) from None


def edit_caption(chat_id: int, message_id: int, caption: str) -> None:
    url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/editMessageCaption"
    payload: dict[str, Any] = {
        "chat_id": chat_id,
        "message_id": message_id,
        "caption": caption,
        "reply_markup": {"inline_keyboard": []},
    }
    try:
        response = httpx.post(url, json=payload, timeout=10.0)
        response.raise_for_status()
    except httpx.HTTPStatusError as e:
        if e.response is not None and "no caption" in e.response.text.lower():
            text_url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/editMessageText"
            text_payload: dict[str, Any] = {
                "chat_id": chat_id,
                "message_id": message_id,
                "text": caption,
                "reply_markup": {"inline_keyboard": []},
            }
            try:
                res2 = httpx.post(text_url, json=text_payload, timeout=10.0)
                res2.raise_for_status()
                return
            except Exception as e2:
                raise _sanitize_error(e2) from None
        raise _sanitize_error(e) from None
    except Exception as e:
        raise _sanitize_error(e) from None


def get_updates(offset: int | None, timeout_s: int = 30) -> list[dict[str, Any]]:
    url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/getUpdates"
    params: dict[str, Any] = {"timeout": timeout_s, "allowed_updates": json.dumps(["message", "callback_query"])}
    if offset is not None:
        params["offset"] = offset
    try:
        response = httpx.get(url, params=params, timeout=timeout_s + 10.0)
        response.raise_for_status()
    except Exception as e:
        raise _sanitize_error(e) from None
    return response.json()["result"]


@router.post("/telegram/webhook")
def webhook(
    update: dict, x_telegram_bot_api_secret_token: str = Header(default="")
):
    secret = settings.telegram_webhook_secret
    if not secret or not hmac.compare_digest(
        x_telegram_bot_api_secret_token.encode(), secret.encode()
    ):
        raise HTTPException(status_code=403)

    handle_update(update)
    return {"ok": True}


def handle_update(update: dict) -> None:
    approvers = approver_ids()

    message = update.get("message") or {}
    chat_id = (message.get("chat") or {}).get("id")
    text = (message.get("text") or "").strip()
    if chat_id in approvers and text == "/ping":
        send_message(chat_id, "pong")
    elif chat_id in approvers and text.startswith("/views"):
        from sebar.report import record_views

        parts = text.split()
        if len(parts) == 4 and parts[1].isdigit() and parts[3].replace(".", "").isdigit():
            send_message(chat_id, record_views(int(parts[1]), parts[2].lower(), int(parts[3].replace(".", ""))))
        else:
            send_message(chat_id, "Format: /views <id_klip> <tiktok|youtube|instagram> <angka>")
    elif chat_id in approvers and text == "/report":
        from sebar.report import build_report

        send_message(chat_id, build_report()[:4000])

    cb = update.get("callback_query")
    if cb:
        from_id = (cb.get("from") or {}).get("id")
        cb_msg = cb.get("message") or {}
        cb_chat_id = (cb_msg.get("chat") or {}).get("id")

        if from_id in approvers and cb_chat_id in approvers:
            data = cb.get("data") or ""
            if _CALLBACK_RE.match(data):
                action, vid_str, ver_str = data.split(":")
                video_id = int(vid_str)
                plan_version = int(ver_str)
                approved = action == "a"

                outcome = decide(
                    video_id,
                    plan_version,
                    approved=approved,
                    decided_by=str(from_id),
                )

                cb_id = cb.get("id") or ""
                if outcome == "ok":
                    status_text = "Disetujui" if approved else "Ditolak"
                    answer_callback(cb_id, status_text)
                    msg_id = cb_msg.get("message_id")
                    if msg_id and cb_chat_id:
                        old_caption = (
                            cb_msg.get("caption") or cb_msg.get("text") or ""
                        )
                        mark = "✅ Disetujui" if approved else "❌ Ditolak"
                        new_caption = (
                            f"{old_caption}\n\n{mark}"
                            if old_caption
                            else mark
                        )
                        edit_caption(cb_chat_id, msg_id, new_caption)
                elif outcome == "already_decided":
                    answer_callback(cb_id, "Sudah diproses")
                elif outcome == "stale":
                    answer_callback(cb_id, "Versi sudah kedaluwarsa")
