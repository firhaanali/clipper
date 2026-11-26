from __future__ import annotations

from pathlib import Path

from sqlalchemy import select

from config.logging_config import get_logger
from config.settings import BASE_DIR
from db.models import Asset, AssetType
from db.session import get_session

log = get_logger(__name__)

ASSETS_DIR = BASE_DIR / "assets"
MUSIC_EXTENSIONS = {".mp3", ".m4a", ".wav"}


def _discover(root: Path) -> dict[str, tuple[AssetType, str, str | None]]:
    found: dict[str, tuple[AssetType, str, str | None]] = {}
    for f in sorted((root / "luts").glob("*.cube")):
        found[f.relative_to(BASE_DIR).as_posix()] = (AssetType.lut, f.stem, None)
    for f in sorted((root / "music").glob("*/*")):
        if f.suffix.lower() not in MUSIC_EXTENSIONS:
            continue
        sidecar = f.with_name(f.name + ".license.txt")
        lines = sidecar.read_text().strip().splitlines() if sidecar.is_file() else []
        found[f.relative_to(BASE_DIR).as_posix()] = (
            AssetType.music, f.parent.name, lines[0][:300] if lines else None,
        )
    return found


def sync_assets(root: Path | None = None) -> dict[str, int]:
    found = _discover(root or ASSETS_DIR)
    inserted = updated = removed = 0
    with get_session() as session:
        rows = session.scalars(
            select(Asset).where(Asset.type.in_([AssetType.lut, AssetType.music]))
        ).all()
        by_path = {a.path: a for a in rows}
        for path, (kind, tag, license_ref) in found.items():
            row = by_path.pop(path, None)
            if row is None:
                session.add(Asset(type=kind, tags=[tag], path=path, license_ref=license_ref))
                inserted += 1
            elif (row.type, row.tags, row.license_ref) != (kind, [tag], license_ref):
                row.type, row.tags, row.license_ref = kind, [tag], license_ref
                updated += 1
        for stale in by_path.values():
            session.delete(stale)
            removed += 1
    if removed:
        log.warning("Removed %d asset row(s) whose file is no longer under assets/", removed)
    return {"inserted": inserted, "updated": updated, "removed": removed}


if __name__ == "__main__":
    print(sync_assets())
