"""WebDAV sink: folders deleted in Nextcloud while the worker runs are recreated.

Real case: an event folder was deleted by hand (two days merged into one folder);
the next photos for it failed with HTTP 404 on every retry, because the sink still
had the folder cached as existing.
"""

from __future__ import annotations

from types import SimpleNamespace
from urllib.parse import unquote

from gruppix.service import Service
from gruppix.sinks import WebDavSink


class FakeNextcloud:
    """Just enough WebDAV: MKCOL creates (405 if present), PUT needs the parent."""

    def __init__(self):
        self.dirs: set[str] = set()
        self.files: set[str] = set()

    def _path(self, url: str) -> str:
        return unquote(url.split("/remote.php/dav/files/bot/", 1)[1]).strip("/")

    def request(self, method, url, **_):
        path = self._path(url)
        assert method == "MKCOL"
        parent = path.rsplit("/", 1)[0] if "/" in path else ""
        if parent and parent not in self.dirs:
            return SimpleNamespace(status_code=409)
        if path in self.dirs:
            return SimpleNamespace(status_code=405)
        self.dirs.add(path)
        return SimpleNamespace(status_code=201)

    def put(self, url, data=None, **_):
        path = self._path(url)
        parent = path.rsplit("/", 1)[0]
        if parent not in self.dirs:
            return SimpleNamespace(status_code=404)
        self.files.add(path)
        return SimpleNamespace(status_code=201)

    def delete_tree(self, prefix: str) -> None:
        self.dirs = {d for d in self.dirs if d != prefix and not d.startswith(prefix + "/")}
        self.files = {f for f in self.files if not f.startswith(prefix + "/")}


def _sink(server: FakeNextcloud) -> WebDavSink:
    sink = WebDavSink("https://cloud.example/remote.php/dav/files/bot", "bot", "pw")
    sink._session = server
    return sink


def test_deleted_event_folder_is_recreated_and_reported(tmp_path):
    server, photo = FakeNextcloud(), tmp_path / "a.jpg"
    photo.write_bytes(b"jpeg")
    sink = _sink(server)
    sink.put(photo, "Fotos/2026/2026-11-29 Theater/1.jpg")
    assert sink.take_recreated() == []                      # first creation is no notice

    server.delete_tree("Fotos/2026/2026-11-29 Theater")    # merged by hand into Saturday
    sink.put(photo, "Fotos/2026/2026-11-29 Theater/2.jpg")
    assert "Fotos/2026/2026-11-29 Theater/2.jpg" in server.files
    assert sink.take_recreated() == ["Fotos/2026/2026-11-29 Theater"]
    assert sink.take_recreated() == []                      # reported once

    sink.put(photo, "Fotos/2026/2026-11-29 Theater/3.jpg")  # now cached again: no new notice
    assert sink.take_recreated() == []


def test_recreated_folders_trigger_one_notice(cfg):
    svc = Service(cfg)
    sent = []
    svc.notifier._send_alert = lambda kind, title, message: sent.append((kind, title, message))
    svc.nextcloud = SimpleNamespace(take_recreated=lambda: ["Fotos/2026/2026-11-29 Theater"])
    svc._report_recreated_folders()
    kind, title, message = sent[0]
    assert (kind, title) == ("info", "Ordner neu angelegt")
    assert "2026-11-29 Theater" in message and "von Hand" in message

    svc.nextcloud = SimpleNamespace(take_recreated=lambda: [])
    svc._report_recreated_folders()
    assert len(sent) == 1
