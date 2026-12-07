from __future__ import annotations

import hmac
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException

from config.settings import settings
from db.models import PostStatus
from sebar.approval.telegram import router as telegram_router
from sebar.status import get_posts, get_summary, get_video_detail, get_videos
from sebar.upload_page import router as upload_router

app = FastAPI(title="Sebar")
app.include_router(telegram_router)
app.include_router(upload_router)


def verify_status_token(authorization: str = Header(default="")) -> None:
    expected = settings.status_token
    if not expected:
        raise HTTPException(status_code=403, detail="Forbidden")
    scheme, sep, token = authorization.partition(" ")
    if not sep or scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(status_code=403, detail="Forbidden")
    if not hmac.compare_digest(
        token.strip().encode("utf-8"), expected.encode("utf-8")
    ):
        raise HTTPException(status_code=403, detail="Forbidden")


status_router = APIRouter(prefix="/status", dependencies=[Depends(verify_status_token)])


@status_router.get("/summary")
def summary() -> dict[str, Any]:
    return get_summary()


@status_router.get("/videos")
def list_videos(limit: int = 50) -> list[dict[str, Any]]:
    return get_videos(limit=limit)


@status_router.get("/videos/{id}")
def video_detail(id: int) -> dict[str, Any]:
    detail = get_video_detail(id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Video not found")
    return detail


@status_router.get("/posts")
def list_posts(status: PostStatus, limit: int = 50) -> list[dict[str, Any]]:
    return get_posts(status=status, limit=limit)


app.include_router(status_router)


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "dry_run": settings.dry_run}
