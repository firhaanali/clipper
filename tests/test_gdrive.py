from __future__ import annotations

import pytest

from config.settings import settings
from sebar.publish import gdrive


class Files:
    def __init__(self):
        self.store: dict[str, dict] = {}
        self.updated: list[str] = []
        self.queries: list[str] = []
        self._result = None

    def list(self, q, fields, pageSize):
        self.queries.append(q)
        name = q.split("name = '", 1)[1].split("' and", 1)[0].replace("\\'", "'")
        hits = [{"id": fid} for fid, f in self.store.items() if f["name"] == name]
        self._result = {"files": hits[:1]}
        return self

    def create(self, body, fields, media_body=None):
        fid = f"id{len(self.store) + 1}"
        self.store[fid] = body
        self._result = {"id": fid}
        return self

    def update(self, fileId, media_body):
        self.updated.append(fileId)
        self._result = {}
        return self

    def execute(self):
        return self._result


class Service:
    def __init__(self):
        self.f = Files()

    def files(self):
        return self.f


@pytest.fixture()
def service(monkeypatch):
    svc = Service()
    monkeypatch.setattr(gdrive, "_service", lambda: svc)
    monkeypatch.setattr(settings, "pack_drive_folder", "Clipper Paket")
    gdrive.folder_id.cache_clear()
    yield svc
    gdrive.folder_id.cache_clear()


def test_folder_is_created_once_and_files_are_not_duplicated(service, tmp_path, monkeypatch):
    monkeypatch.setattr(gdrive, "MediaFileUpload", lambda *a, **k: None)
    clip = tmp_path / "v1.mp4"
    clip.write_bytes(b"x")

    first = gdrive.upload_file(clip, "tiktok-POD-clip-2-v1.mp4", "video/mp4")
    gdrive.folder_id.cache_clear()
    again = gdrive.upload_file(clip, "tiktok-POD-clip-2-v1.mp4", "video/mp4")

    assert first == again
    folders = [f for f in service.f.store.values() if f.get("mimeType") == gdrive.FOLDER_MIME]
    assert len(folders) == 1 and folders[0]["name"] == "Clipper Paket"
    assert len(service.f.store) == 2


def test_report_text_is_updated_in_place(service):
    first = gdrive.put_text("Laporan Clipper.txt", "a")
    second = gdrive.put_text("Laporan Clipper.txt", "b")
    assert first == second and service.f.updated == [first]


def test_names_with_quotes_are_escaped(service):
    gdrive.put_text("Klip 'lucu'.txt", "a")
    assert any("Klip \\'lucu\\'.txt" in q for q in service.f.queries)
