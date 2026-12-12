#!/usr/bin/env python3
"""Reference integration: APM alarm webhook  ->  JVMind integration API.

这是一个**最小参考实现**，演示如何把 APM 的告警接到 JVMind 的无头分析接口
（``POST /api/integrations/analyze``）。仅用标准库，可直接复制进你自己的服务。

两种用法：

1. 一次性分析（CLI）::

       python scripts/skywalking_bridge.py analyze \\
           --type heapdump --url "https://oss.example.com/app.hprof?Expires=..." \\
           --jvmind http://127.0.0.1:8000

2. Webhook 服务（把 SkyWalking OAP 的 alarm webhook 指到 ``/webhook``）::

       JVMIND_BASE_URL=http://127.0.0.1:8000 \\
           python scripts/skywalking_bridge.py serve --port 8099

   SkyWalking 告警默认不带 dump 地址，因此约定：在告警 ``tags`` 里带上预签名
   URL，键名任选其一（见 ``DEFAULT_TAG_MAP``），例如::

       {"events": [{"name": "OOM", "tags": [
           {"key": "heapdump_url", "value": "https://.../app.hprof?..."},
           {"key": "callback",     "value": "https://your-apm/ingest"}
       ]}]}

   收到告警后：从 tags 取 URL → 调 JVMind → （heapdump）轮询到 DONE/FAILED →
   可选把结果 POST 回 ``callback``。Webhook 先回 202，再在后台线程处理，避免
   阻塞 OAP。

   Grafana 也走同一个 ``/webhook``：Grafana unified-alert 默认 payload 里
   ``alerts[].labels/annotations``（或 ``commonLabels/commonAnnotations``）带上
   ``jvmind_artifact_url`` + ``jvmind_type``（或 ``*_url`` 键），bridge 会自动提取。

   若告警本身不带 URL（Grafana / SkyWalking 的常见情况），可设
   ``ARTIFACT_RESOLVER_URL``：bridge 会 POST 整个告警到该地址，由后者按
   service/instance/时间查出 dump 并返回 ``{type,url,callback?}``。

环境变量：

    JVMIND_BASE_URL        JVMind 地址（serve 模式）
    ARTIFACT_RESOLVER_URL  告警→工件 URL 的解析服务（可选）
    POLL_INTERVAL          轮询间隔秒，默认 2
    POLL_TIMEOUT           轮询总超时秒，默认 3600
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# URL key -> inferred artifact type. Covers SkyWalking alarm tags and Grafana
# labels/annotations (e.g. an alert labelled ``gc_log_url``).
DEFAULT_TAG_MAP = {
    "heapdump_url": "heapdump",
    "hprof_url": "heapdump",
    "gc_log_url": "gc",
    "gc_url": "gc",
    "jstack_url": "jstack",
    "thread_dump_url": "jstack",
}

# Grafana-style explicit keys. If ``jvmind_artifact_url`` is present, the type
# comes from ``jvmind_type`` (or is inferred from the URL).
_ARTIFACT_URL_KEY = "jvmind_artifact_url"
_ARTIFACT_TYPE_KEY = "jvmind_type"
_CALLBACK_KEYS = ("jvmind_callback", "callback")
_LANG_KEYS = ("jvmind_lang", "lang")
_SESSION_KEYS = ("jvmind_session_id", "session_id")

_TERMINAL = {"DONE", "FAILED", "CANCELLED"}


# ---------------------------------------------------------------- payload


def _events(payload: dict) -> list:
    for key in ("events", "messages"):
        value = payload.get(key)
        if isinstance(value, list):
            return value
    return []


def _tags_to_map(event: dict) -> dict:
    tags = event.get("tags")
    out: dict = {}
    if isinstance(tags, list):
        for tag in tags:
            if isinstance(tag, dict) and "key" in tag:
                out[str(tag["key"])] = tag.get("value")
    elif isinstance(tags, dict):
        out.update({str(k): v for k, v in tags.items()})
    return out


def _first(mapping: dict, keys: tuple) -> object | None:
    for key in keys:
        value = mapping.get(key)
        if value not in (None, ""):
            return value
    return None


def _infer_type(url: str) -> str:
    u = url.lower()
    if ".hprof" in u or "heapdump" in u:
        return "heapdump"
    if ".jstack" in u or ".tdump" in u or "thread" in u:
        return "jstack"
    if any(ext in u for ext in (".log", ".gc", ".txt")):
        return "gc"
    return "heapdump"


def _artifact_from_mapping(mapping: dict, tag_map: dict) -> dict | None:
    """Build ``{type,url,...}`` from a labels/annotations/tags dict."""
    if not isinstance(mapping, dict):
        return None
    explicit_type = mapping.get(_ARTIFACT_TYPE_KEY)
    explicit_url = mapping.get(_ARTIFACT_URL_KEY)
    url = None
    kind = None
    if explicit_url not in (None, ""):
        url = explicit_url
        kind = str(explicit_type).lower() if explicit_type else _infer_type(str(url))
    else:
        for key, inferred in tag_map.items():
            candidate = mapping.get(key)
            if candidate not in (None, ""):
                url = candidate
                kind = str(explicit_type).lower() if explicit_type else inferred
                break
    if url is None:
        return None
    return {
        "type": kind,
        "url": str(url),
        "callback": str(_first(mapping, _CALLBACK_KEYS) or ""),
        "lang": str(_first(mapping, _LANG_KEYS) or ""),
        "session_id": str(_first(mapping, _SESSION_KEYS) or ""),
    }


def _alertmanager_dicts(payload: dict):
    """Yield merged label/annotation dicts from an Alertmanager-style payload.

    Covers Grafana unified-alert and SigNoz webhook payloads (SigNoz uses
    Alertmanager), i.e. ``alerts[].labels/annotations`` plus
    ``commonLabels``/``commonAnnotations``.
    """
    alerts = payload.get("alerts")
    if isinstance(alerts, list):
        for alert in alerts:
            if not isinstance(alert, dict):
                continue
            merged: dict = {}
            if isinstance(alert.get("annotations"), dict):
                merged.update(alert["annotations"])
            if isinstance(alert.get("labels"), dict):
                merged.update(alert["labels"])
            yield merged
    merged: dict = {}
    for key in ("commonAnnotations", "commonLabels"):
        if isinstance(payload.get(key), dict):
            merged.update(payload[key])
    if merged:
        yield merged


def extract_artifact(payload: dict, tag_map: dict | None = None) -> dict | None:
    """Normalise a webhook payload into ``{type, url, callback, ...}``.

    Supports:
      * generic ``{"type","url"}``;
      * Alertmanager-style payloads (Grafana unified-alert, SigNoz webhook) via
        ``alerts[].labels/annotations`` / ``commonLabels``/``commonAnnotations``
        using ``jvmind_artifact_url`` / ``jvmind_type`` or the ``*_url`` keys;
      * SkyWalking alarm payloads (``events``/``messages`` with ``tags``).
    """
    if payload.get("type") and payload.get("url"):
        return {
            "type": str(payload["type"]).lower(),
            "url": payload["url"],
            "callback": payload.get("callback") or "",
            "lang": payload.get("lang") or "",
            "session_id": payload.get("session_id") or "",
        }

    mapping = {**DEFAULT_TAG_MAP, **(tag_map or {})}

    for candidate in _alertmanager_dicts(payload):
        artifact = _artifact_from_mapping(candidate, mapping)
        if artifact:
            return artifact

    for event in _events(payload):
        if isinstance(event, dict):
            artifact = _artifact_from_mapping(_tags_to_map(event), mapping)
            if artifact:
                return artifact
    return None


def resolve_artifact(payload: dict, resolver_url: str) -> dict | None:
    """Ask an external resolver to map a payload to ``{type,url,...}``.

    Used when the alert itself carries no artifact URL (the common case for
    Grafana / SkyWalking). The resolver should return a dict with ``url`` and
    optionally ``type`` / ``callback``.
    """
    if not resolver_url:
        return None
    try:
        data = _post_json(resolver_url, payload)
    except Exception as exc:  # noqa: BLE001 - resolver is best-effort
        print(f"[bridge] resolver failed: {exc}", file=sys.stderr)
        return None
    if not isinstance(data, dict) or not data.get("url"):
        return None
    return {
        "type": str(data.get("type") or _infer_type(str(data["url"]))).lower(),
        "url": str(data["url"]),
        "callback": str(data.get("callback") or ""),
        "lang": str(data.get("lang") or ""),
        "session_id": str(data.get("session_id") or ""),
    }



# ------------------------------------------------------------------ http


def _post_json(url: str, payload: dict, timeout: float = 30.0) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "User-Agent": "JVMind-Bridge/1.0"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _post_raw(url: str, payload: dict, timeout: float = 30.0) -> int:
    """POST JSON and return the status code without parsing the response body.

    Used for result delivery: an ingest endpoint may reply 204 / empty / text,
    and parsing it as JSON would fail spuriously.
    """
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "User-Agent": "JVMind-Bridge/1.0"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status


def _get_json(url: str, timeout: float = 30.0) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "JVMind-Bridge/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def analyze_via_http(
    jvmind_base: str,
    artifact: dict,
    poll_interval: float | None = None,
    poll_timeout: float | None = None,
) -> dict:
    """Call JVMind; poll heapdump jobs until terminal. Returns the result JSON."""
    base = jvmind_base.rstrip("/")
    body = {"type": artifact["type"], "url": artifact["url"]}
    for field in ("lang", "session_id"):
        if artifact.get(field):
            body[field] = artifact[field]

    result = _post_json(f"{base}/api/integrations/analyze", body)
    if result.get("type") != "heapdump" or not result.get("poll_url"):
        return result

    interval = 2.0 if poll_interval is None else poll_interval
    timeout = 3600.0 if poll_timeout is None else poll_timeout
    deadline = time.time() + timeout
    while time.time() < deadline:
        status = _get_json(f"{base}{result['poll_url']}")
        if str(status.get("status", "")).upper() in _TERMINAL:
            return status
        time.sleep(interval)
    timed_out = dict(result)
    timed_out["poll_timed_out"] = True
    return timed_out


def deliver(callback: str, payload: dict) -> None:
    """POST the result back to the caller's ingest endpoint (best-effort)."""
    if not callback:
        return
    try:
        _post_raw(callback, payload)
    except Exception as exc:  # noqa: BLE001 - best-effort delivery
        print(f"[bridge] callback delivery failed: {exc}", file=sys.stderr)


def handle_payload(
    payload: dict,
    jvmind_base: str,
    tag_map: dict | None = None,
    resolver_url: str | None = None,
    poll_interval: float | None = None,
    poll_timeout: float | None = None,
) -> dict | None:
    artifact = extract_artifact(payload, tag_map)
    if not artifact and resolver_url:
        artifact = resolve_artifact(payload, resolver_url)
    if not artifact:
        print(
            "[bridge] no artifact URL found in payload (and no resolver hit)",
            file=sys.stderr,
        )
        return None
    result = analyze_via_http(jvmind_base, artifact, poll_interval, poll_timeout)
    deliver(artifact.get("callback", ""), result)
    return result


# ---------------------------------------------------------------- server


def _make_handler(jvmind_base: str, tag_map: dict | None, resolver_url: str | None = None):
    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # stdlib method name
            if self.path.rstrip("/") not in ("", "/webhook"):
                self.send_error(404)
                return
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8") or "{}")
            except Exception:  # noqa: BLE001 - reject malformed webhook bodies
                self.send_error(400, "invalid JSON")
                return
            # Ack fast so the APM webhook doesn't block; process in background.
            self.send_response(202)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"accepted": true}')
            threading.Thread(
                target=handle_payload,
                args=(payload, jvmind_base),
                kwargs={"tag_map": tag_map, "resolver_url": resolver_url},
                daemon=True,
            ).start()

        def log_message(self, *args):  # silence access log
            pass

    return _Handler


def serve(
    jvmind_base: str,
    port: int,
    host: str = "127.0.0.1",
    resolver_url: str | None = None,
):
    httpd = ThreadingHTTPServer(
        (host, port), _make_handler(jvmind_base, None, resolver_url)
    )
    resolver = f" (resolver: {resolver_url})" if resolver_url else ""
    print(f"[bridge] listening on http://{host}:{port}/webhook -> {jvmind_base}{resolver}")
    httpd.serve_forever()


# ------------------------------------------------------------------- cli


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SkyWalking/APM -> JVMind bridge")
    sub = parser.add_subparsers(dest="cmd", required=True)

    analyze_p = sub.add_parser("analyze", help="one-shot analyze a presigned URL")
    analyze_p.add_argument("--type", required=True, choices=["gc", "jstack", "heapdump"])
    analyze_p.add_argument("--url", required=True)
    analyze_p.add_argument("--callback", default="")
    analyze_p.add_argument("--jvmind", default=os.getenv("JVMIND_BASE_URL", "http://127.0.0.1:8000"))
    analyze_p.add_argument("--poll-interval", type=float, default=None)
    analyze_p.add_argument("--poll-timeout", type=float, default=None)

    serve_p = sub.add_parser("serve", help="run webhook server")
    serve_p.add_argument("--port", type=int, default=8099)
    serve_p.add_argument("--host", default="127.0.0.1")
    serve_p.add_argument("--jvmind", default=os.getenv("JVMIND_BASE_URL", "http://127.0.0.1:8000"))
    serve_p.add_argument(
        "--resolver",
        default=os.getenv("ARTIFACT_RESOLVER_URL", ""),
        help="optional URL that maps an alarm payload to {type,url}",
    )

    args = parser.parse_args(argv)

    if args.cmd == "analyze":
        artifact = {
            "type": args.type,
            "url": args.url,
            "callback": args.callback,
        }
        result = analyze_via_http(
            args.jvmind, artifact, args.poll_interval, args.poll_timeout
        )
        deliver(args.callback, result)
        json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
        return 0

    serve(args.jvmind, args.port, args.host, args.resolver)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
