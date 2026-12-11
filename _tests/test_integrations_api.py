"""Tests for the headless integration API (``/api/integrations/analyze``)."""
from __future__ import annotations

import functools
import http.server
import threading
from pathlib import Path

_FIXTURES = Path(__file__).parent
_GC_LOG = _FIXTURES / "gc-jdk8-g1-full.log"
_JSTACK = _FIXTURES / "sample_jstack.txt"

_ENDPOINT = "/api/integrations/analyze"


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):  # silence test-server access logs
        pass


def _serve_dir(directory: Path):
    handler = functools.partial(_QuietHandler, directory=str(directory))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, httpd.server_address[1]


def test_gc_content_returns_slim_stats(client):
    r = client.post(
        _ENDPOINT,
        json={"type": "gc", "content": _GC_LOG.read_text(encoding="utf-8")},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["type"] == "gc"
    assert body["bytes"] > 0
    assert body["stats"]["collector"] == "G1"
    assert body["stats"]["events_total"] >= 11
    # The per-event list must be stripped from the wire payload.
    assert "events" not in body["stats"]


def test_jstack_content_returns_stats(client):
    r = client.post(
        _ENDPOINT,
        json={"type": "jstack", "content": _JSTACK.read_text(encoding="utf-8")},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["type"] == "jstack"
    assert body["stats"]["total_threads"] > 0


def test_gc_url_fetches_and_parses(client, monkeypatch, tmp_path):
    from app.routes import integrations

    monkeypatch.setattr(integrations, "_ALLOW_PRIVATE", True)
    (tmp_path / "sample.log").write_text(
        _GC_LOG.read_text(encoding="utf-8"), encoding="utf-8"
    )
    httpd, port = _serve_dir(tmp_path)
    try:
        r = client.post(
            _ENDPOINT,
            json={"type": "gc", "url": f"http://127.0.0.1:{port}/sample.log"},
        )
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["stats"]["collector"] == "G1"
    assert body["bytes"] > 0


def test_invalid_type_rejected(client):
    r = client.post(_ENDPOINT, json={"type": "nginx", "content": "x"})
    assert r.status_code == 400


def test_missing_url_and_content_rejected(client):
    r = client.post(_ENDPOINT, json={"type": "gc"})
    assert r.status_code == 400


def test_heapdump_requires_url(client):
    r = client.post(_ENDPOINT, json={"type": "heapdump"})
    assert r.status_code == 400


def test_heapdump_url_ingest_creates_queued_report(auth_client, monkeypatch, tmp_path):
    from app.routes import heapdump_upload, integrations

    client, _user = auth_client
    monkeypatch.setattr(integrations, "_ALLOW_PRIVATE", True)
    monkeypatch.setattr(heapdump_upload, "_STORAGE_ROOT", tmp_path)

    src = tmp_path / "src"
    src.mkdir()
    (src / "app.hprof").write_bytes(b"JAVA PROFILE 1.0.2\x00" + b"\x00" * 64)

    httpd, port = _serve_dir(src)
    try:
        r = client.post(
            _ENDPOINT,
            json={
                "type": "heapdump",
                "url": f"http://127.0.0.1:{port}/app.hprof",
            },
        )
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["type"] == "heapdump"
    assert body["status"] == "QUEUED"
    rid = body["report_id"]
    assert rid.startswith("hd_")

    detail = client.get(f"/api/heapdump-reports/{rid}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["status"] == "QUEUED"


def test_ssrf_blocks_loopback_by_default(client, monkeypatch):
    from app.routes import integrations

    monkeypatch.setattr(integrations, "_ALLOW_PRIVATE", False)
    r = client.post(
        _ENDPOINT,
        json={"type": "gc", "url": "http://127.0.0.1:9/x.log"},
    )
    assert r.status_code == 400


def test_rejects_non_http_scheme(client):
    r = client.post(
        _ENDPOINT,
        json={"type": "gc", "url": "file:///etc/passwd"},
    )
    assert r.status_code == 400
