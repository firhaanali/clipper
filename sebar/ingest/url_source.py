from __future__ import annotations

import hashlib
import urllib.parse
from pathlib import Path

import httpx

SOURCE_PREFIX = "url:"
TIMEOUT = httpx.Timeout(60.0, read=300.0)


def source_key(url: str) -> str:
    return SOURCE_PREFIX + hashlib.sha1(url.strip().encode()).hexdigest()


def direct_url(url: str) -> str:
    parsed = urllib.parse.urlsplit(url.strip())
    if not parsed.netloc.endswith("dropbox.com"):
        return url.strip()
    query = [(k, v) for k, v in urllib.parse.parse_qsl(parsed.query) if k != "dl"]
    query.append(("dl", "1"))
    return urllib.parse.urlunsplit(parsed._replace(query=urllib.parse.urlencode(query)))


def file_name(url: str) -> str:
    name = Path(urllib.parse.unquote(urllib.parse.urlsplit(url).path)).name
    return name if Path(name).suffix else "video.mp4"


def download(url: str, dest: Path) -> Path:
    part = dest.with_name(dest.name + ".part")
    with httpx.stream(
        "GET", direct_url(url), follow_redirects=True, timeout=TIMEOUT
    ) as resp:
        resp.raise_for_status()
        content_type = resp.headers.get("content-type", "")
        if content_type.startswith("text/"):
            raise RuntimeError(
                f"{file_name(url)} is not a direct file link ({content_type})"
            )
        with open(part, "wb") as f:
            f.writelines(resp.iter_bytes(1 << 20))
    part.replace(dest)
    return dest
