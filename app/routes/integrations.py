"""Headless integration API — for external callers (APM / ISV, CI, cron).

设计目标：

* **工件进、JSON 出**。调用方传入预签名 URL（OSS/S3）或原始文本，服务端解析
  后返回结构化统计。多 GB 的 heap dump 不必塞进请求体。
* **无会话依赖**。CE 是单用户本地部署，能访问本端口的就是本地用户；若对外
  暴露请自行加反向代理/防火墙。
* **SSRF 防护**。仅允许 http(s)，默认拒绝内网/回环/链路本地/云元数据地址；
  内网 OSS 场景可用 ``INTEGRATION_URL_ALLOW_PRIVATE=1`` 放开。

端点：

    POST /api/integrations/analyze
        body: {"type": "gc" | "jstack" | "heapdump",
               "url": "https://...",        # 预签名 URL（优先）
               "content": "...",           # 或直接传文本（仅 gc/jstack）
               "lang": "zh" | "en"}
        gc/jstack -> 200 {"ok": true, "type": ..., "bytes": ..., "stats": {...}}
        heapdump   -> 200 {"ok": true, "type": "heapdump", "report_id": ...,
                           "status": "QUEUED", "poll_url": ...}
                     直接把预签名 URL 流式落到存储并建 QUEUED 任务，由 worker 解析。
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import shutil
import socket
import urllib.error
import urllib.parse
import urllib.request
import uuid as _uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.core import helpers
from app.routes._stats_slim import slim_gc_stats
from app.routes.heapdump_upload import (
    _PARSE_ARGS_ALLOWLIST,
    _detect_hprof_kind,
    _dump_dir,
    _sanitize_filename,
)
from react_agent.gc_analyzer import analyze as gc_analyze
from react_agent.jstack_analyzer import (
    compute_stats as jstack_compute_stats,
)
from react_agent.jstack_analyzer import (
    parse_jstack,
)

router = APIRouter(tags=["integrations"])
_logger = logging.getLogger(__name__)

_MAX_BYTES = int(os.getenv("INTEGRATION_MAX_BYTES", str(128 * 1024 * 1024)))
_HEAPDUMP_MAX_BYTES = int(
    os.getenv("INTEGRATION_HEAPDUMP_MAX_BYTES", str(8 * 1024 * 1024 * 1024))
)
_ALLOW_PRIVATE = os.getenv("INTEGRATION_URL_ALLOW_PRIVATE", "0") == "1"
_FETCH_TIMEOUT = float(os.getenv("INTEGRATION_FETCH_TIMEOUT", "30"))
_USER_AGENT = "JVMind-Integration/1.0"
_BLOCKED_HOSTS = {"metadata.google.internal", "metadata"}
_VALID_TYPES = ("gc", "jstack", "heapdump")


class AnalyzeRequest(BaseModel):
    type: str = Field(..., description="gc | jstack | heapdump")
    url: str | None = Field(default=None, description="Pre-signed http(s) URL")
    content: str | None = Field(default=None, description="Raw text (gc/jstack)")
    lang: str | None = Field(default=None, description="zh | en (informational)")
    session_id: str | None = Field(
        default=None, description="Owner session for heapdump reports (optional)"
    )
    parse_args: dict | None = Field(
        default=None, description="heapdump parse args (discard_ratio/keep_unreachable)"
    )


def _check_url(url: str) -> None:
    """Validate scheme and host; reject SSRF targets unless private URLs allowed."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise HTTPException(400, "url 必须是 http(s) / url must be http(s)")
    host = parsed.hostname
    if not host:
        raise HTTPException(400, "url 缺少主机名 / url missing host")
    if host.lower() in _BLOCKED_HOSTS:
        raise HTTPException(400, "url 主机被拒绝 / url host blocked")
    if _ALLOW_PRIVATE:
        return
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        raise HTTPException(400, f"无法解析主机 / cannot resolve host: {host}")
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            raise HTTPException(
                400,
                "url 指向内网地址，被拒绝（设 INTEGRATION_URL_ALLOW_PRIVATE=1 允许）"
                " / url resolves to a private address, blocked "
                "(set INTEGRATION_URL_ALLOW_PRIVATE=1 to allow)",
            )


def _fetch_text(url: str, max_bytes: int) -> str:
    """Download ``url`` bounded by ``max_bytes`` and decode as UTF-8."""
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=_FETCH_TIMEOUT) as resp:
            data = resp.read(max_bytes + 1)
    except urllib.error.HTTPError as e:
        raise HTTPException(502, f"下载失败 HTTP {e.code} / download failed HTTP {e.code}")
    except Exception as e:  # noqa: BLE001 - surface any download error as 502
        raise HTTPException(502, f"下载失败 / download failed: {e}")
    if len(data) > max_bytes:
        raise HTTPException(
            413, f"文件超过上限 {max_bytes} 字节 / file exceeds {max_bytes} bytes"
        )
    return data.decode("utf-8", errors="replace")


def _resolve_text(req: AnalyzeRequest) -> tuple[str, int]:
    """Return ``(text, byte_len)`` from inline ``content`` or a fetched ``url``."""
    if req.content is not None:
        raw = req.content.encode("utf-8")
        if len(raw) > _MAX_BYTES:
            raise HTTPException(
                413,
                f"文件超过上限 {_MAX_BYTES} 字节 / file exceeds {_MAX_BYTES} bytes",
            )
        return req.content, len(raw)
    if not req.url:
        raise HTTPException(400, "需要 url 或 content / provide url or content")
    _check_url(req.url)
    text = _fetch_text(req.url, _MAX_BYTES)
    return text, len(text.encode("utf-8"))


def _download_hprof(url: str, dest: Path, max_bytes: int) -> tuple[str, int]:
    """Stream ``url`` to ``dest`` and return ``(kind, size)``.

    Writes incrementally so multi-GB dumps never sit in memory. ``kind`` is
    detected from the first 32 bytes (plain hprof magic or gzip magic).
    """
    request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    head = b""
    total = 0
    try:
        with urllib.request.urlopen(request, timeout=_FETCH_TIMEOUT) as resp, open(
            dest, "wb"
        ) as out:
            while True:
                buf = resp.read(1 << 20)
                if not buf:
                    break
                if len(head) < 32:
                    head += buf[: 32 - len(head)]
                total += len(buf)
                if total > max_bytes:
                    raise HTTPException(
                        413,
                        f"heap dump 超过上限 {max_bytes} 字节 / "
                        f"heap dump exceeds {max_bytes} bytes",
                    )
                out.write(buf)
    except urllib.error.HTTPError as e:
        raise HTTPException(502, f"下载失败 HTTP {e.code} / download failed HTTP {e.code}")
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001 - surface any download error as 502
        raise HTTPException(502, f"下载失败 / download failed: {e}")
    if total == 0:
        raise HTTPException(400, "下载内容为空 / empty download")
    return _detect_hprof_kind(head), total


def _integration_session_id(user_id: str, requested: str | None) -> str:
    """Use the caller's session if given, else reuse/create a dedicated one."""
    agent = helpers._get_agent(user_id)
    if requested:
        helpers._check_session_owner(requested, user_id)
        return requested
    for session in agent.memory.list_sessions():
        if session.get("title") == "Integrations":
            return session["id"]
    return agent.memory.create_session("Integrations")


async def _analyze_heapdump(req: AnalyzeRequest, request: Request):
    if not req.url:
        raise HTTPException(400, "heapdump 需要 url / heapdump requires url")
    if req.content:
        raise HTTPException(400, "heapdump 只接受 url / heapdump accepts url only")
    await asyncio.to_thread(_check_url, req.url)

    user_id = helpers._get_current_user(request)
    session_id = _integration_session_id(user_id, req.session_id)

    parse_args: dict = {}
    if isinstance(req.parse_args, dict):
        parse_args = {
            k: v for k, v in req.parse_args.items() if k in _PARSE_ARGS_ALLOWLIST
        }

    base = os.path.basename(urllib.parse.urlparse(req.url).path) or "heapdump.hprof"
    filename = _sanitize_filename(urllib.parse.unquote(base))

    report_id = "hd_" + _uuid.uuid4().hex[:12]
    dump_dir = _dump_dir(report_id)
    dump_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = dump_dir / ".app.merging"
    try:
        kind, size = await asyncio.to_thread(
            _download_hprof, req.url, tmp_path, _HEAPDUMP_MAX_BYTES
        )
        final_name = "app.hprof.gz" if kind == "gzip" else "app.hprof"
        os.replace(tmp_path, dump_dir / final_name)

        agent = helpers._get_agent(user_id)
        rid = agent.memory.add_heapdump_report(
            session_id,
            {
                "id": report_id,
                "filename": filename,
                "size": size,
                "dump_dir": str(dump_dir.resolve()),
                "parse_args": {
                    **parse_args,
                    "hprof_kind": kind,
                    "hprof_file": final_name,
                },
            },
        )
    except HTTPException:
        shutil.rmtree(dump_dir, ignore_errors=True)
        raise
    except Exception as e:  # map unexpected storage/DB errors to 500
        shutil.rmtree(dump_dir, ignore_errors=True)
        _logger.exception("integration heapdump failed")
        raise HTTPException(500, f"heapdump 入库失败 / heapdump ingest failed: {e}")

    return {
        "ok": True,
        "type": "heapdump",
        "report_id": rid,
        "session_id": session_id,
        "filename": filename,
        "size": size,
        "status": "QUEUED",
        "poll_url": f"/api/heapdump-reports/{rid}",
        "progress_url": f"/api/heapdump-reports/{rid}/progress",
    }


@router.post("/api/integrations/analyze")
async def analyze(req: AnalyzeRequest, request: Request):
    kind = (req.type or "").strip().lower()
    if kind not in _VALID_TYPES:
        raise HTTPException(400, "type 必须是 gc | jstack | heapdump / invalid type")
    if kind == "heapdump":
        return await _analyze_heapdump(req, request)

    text, byte_len = await asyncio.to_thread(_resolve_text, req)

    if kind == "gc":
        try:
            stats = await asyncio.to_thread(gc_analyze, text)
        except Exception as e:  # noqa: BLE001 - map any parse failure to 400
            raise HTTPException(400, f"GC 日志解析失败 / GC parse failed: {e}")
        if not stats.get("events_total"):
            raise HTTPException(422, "未解析出 GC 事件 / no GC events parsed")
        return {
            "ok": True,
            "type": "gc",
            "lang": req.lang,
            "bytes": byte_len,
            "stats": slim_gc_stats(stats),
        }

    def _parse_and_stats(payload: str):
        return jstack_compute_stats(parse_jstack(payload))

    try:
        stats = await asyncio.to_thread(_parse_and_stats, text)
    except Exception as e:  # noqa: BLE001 - map any parse failure to 400
        raise HTTPException(400, f"jstack 解析失败 / jstack parse failed: {e}")
    if not stats.get("total_threads"):
        raise HTTPException(422, "未解析出线程 / no threads parsed")
    return {
        "ok": True,
        "type": "jstack",
        "lang": req.lang,
        "bytes": byte_len,
        "stats": stats,
    }
