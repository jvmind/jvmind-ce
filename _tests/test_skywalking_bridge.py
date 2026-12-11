"""Tests for scripts/skywalking_bridge.py (reference APM integration)."""
from __future__ import annotations

import functools
import http.server
import importlib.util
import threading
from pathlib import Path

_FIXTURES = Path(__file__).parent
_GC_LOG = _FIXTURES / "gc-jdk8-g1-full.log"
_BRIDGE_PATH = Path(__file__).parent.parent / "scripts" / "skywalking_bridge.py"

_spec = importlib.util.spec_from_file_location("skywalking_bridge", _BRIDGE_PATH)
bridge = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bridge)


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def _serve_dir(directory: Path):
    handler = functools.partial(_QuietHandler, directory=str(directory))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, httpd.server_address[1]


def test_extract_generic_payload():
    artifact = bridge.extract_artifact({"type": "heapdump", "url": "https://x/a.hprof"})
    assert artifact == {
        "type": "heapdump",
        "url": "https://x/a.hprof",
        "callback": "",
        "lang": "",
        "session_id": "",
    }


def test_extract_skywalking_alarm_tags():
    payload = {
        "events": [
            {
                "name": "OOM",
                "tags": [
                    {"key": "level", "value": "WARNING"},
                    {"key": "heapdump_url", "value": "https://x/app.hprof?Expires=1"},
                    {"key": "callback", "value": "https://apm/ingest"},
                ],
            }
        ]
    }
    artifact = bridge.extract_artifact(payload)
    assert artifact["type"] == "heapdump"
    assert artifact["url"] == "https://x/app.hprof?Expires=1"
    assert artifact["callback"] == "https://apm/ingest"


def test_extract_returns_none_without_url():
    assert bridge.extract_artifact({"events": [{"name": "CPU"}]}) is None


def test_analyze_via_http_gc(live_server, monkeypatch, tmp_path):
    from app.routes import integrations

    monkeypatch.setattr(integrations, "_ALLOW_PRIVATE", True)
    (tmp_path / "sample.log").write_text(
        _GC_LOG.read_text(encoding="utf-8"), encoding="utf-8"
    )
    httpd, port = _serve_dir(tmp_path)
    try:
        result = bridge.analyze_via_http(
            live_server,
            {
                "type": "gc",
                "url": f"http://127.0.0.1:{port}/sample.log",
                "callback": "",
                "lang": "",
                "session_id": "",
            },
        )
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert result["ok"] is True
    assert result["type"] == "gc"
    assert result["stats"]["collector"] == "G1"


def test_deliver_tolerates_non_json_response(capsys):
    received = {}

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            received["body"] = self.rfile.read(n)
            self.send_response(204)
            self.end_headers()

        def log_message(self, *args):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        bridge.deliver(
            f"http://127.0.0.1:{httpd.server_address[1]}/ingest",
            {"ok": True},
        )
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert received["body"] == b'{"ok": true}'
    assert "callback delivery failed" not in capsys.readouterr().err
