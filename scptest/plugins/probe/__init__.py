# -*- coding: utf-8 -*-
"""
通用多协议接口探测插件（零第三方依赖、与任何具体设备解耦）：
  - probe.endpoint     — 单点接口探测（支持 http / https / tcp / udp / modbus_tcp）
  - probe.port_scan    — 端口与可选 Banner 探测（支持范围表达与并发）
  - probe.scan_export  — 按配置批量探测多协议接口，并导出标准 JSON 到项目「接口库」
"""
from __future__ import annotations

import concurrent.futures
import datetime as _dt
import json
import re
import socket
import ssl
import struct
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from ...core.assertions import default_root_dir, eval_condition
from ...core.contracts import Attachment, Metric, StepPlugin, StepResult
from ...core.registry import PluginRegistry

SUPPORTED_PROTOCOLS = ("http", "https", "tcp", "udp", "modbus_tcp")


def _conn_defaults(ctx: Any, params: dict[str, Any]) -> tuple[str, str]:
    host = str(params.get("host") or "").strip()
    source_ip = str(params.get("source_ip") or "").strip()
    res_obj = ctx.resources.get(str(params.get("resource") or "default")) if ctx else None
    if not res_obj and ctx and len(ctx.resources) == 1:
        res_obj = next(iter(ctx.resources.values()))
    if res_obj is not None:
        if not host:
            host = str(getattr(res_obj, "host", "") or "")
        if not source_ip:
            source_ip = str(getattr(res_obj, "source_ip", "") or "")
    return host, source_ip


def _encode_payload(payload: Any, fmt: str = "text", encoding: str = "utf-8") -> bytes:
    if payload is None or payload == "":
        return b""
    if isinstance(payload, (dict, list)):
        return json.dumps(payload, ensure_ascii=False).encode(encoding, errors="replace")
    text = str(payload)
    if fmt.strip().lower() == "hex":
        cleaned = re.sub(r"[\s:_-]+", "", text)
        return bytes.fromhex(cleaned) if cleaned else b""
    if "\\" in text:
        try:
            return text.encode("utf-8").decode("unicode_escape").encode("latin1")
        except Exception:
            pass
    return text.encode(encoding, errors="replace")


def _decode_preview(raw: bytes, encoding: str = "utf-8", fmt: str = "text", limit: int = 240) -> str:
    if not raw:
        return ""
    if fmt.strip().lower() == "hex":
        return raw.hex()[:limit]
    try:
        return raw.decode(encoding, errors="replace").strip()[:limit]
    except LookupError:
        return raw.decode("utf-8", errors="replace").strip()[:limit]


def _parse_ports(raw: Any) -> list[int]:
    ports: list[int] = []
    if isinstance(raw, list):
        items = raw
    else:
        items = [x.strip() for x in re.split(r"[,;\s]+", str(raw or "")) if x.strip()]
    for item in items:
        s = str(item).strip()
        if not s:
            continue
        if "-" in s:
            parts = s.split("-", 1)
            lo, hi = int(parts[0].strip()), int(parts[1].strip())
            if lo > hi:
                lo, hi = hi, lo
            for p in range(max(1, lo), min(65535, hi) + 1):
                if p not in ports:
                    ports.append(p)
        else:
            p = int(s)
            if 1 <= p <= 65535 and p not in ports:
                ports.append(p)
    return ports


def _safe_tag(val: str) -> str:
    return re.sub(r"[^0-9A-Za-z._\-\u4e00-\u9fa5]+", "_", str(val or "")).strip("_") or "probe"


def _probe_http(cfg: dict[str, Any], default_host: str, timeout_s: float) -> dict[str, Any]:
    proto = str(cfg.get("protocol") or "http").lower()
    url = str(cfg.get("url") or "").strip()
    if not url:
        host = str(cfg.get("host") or default_host).strip()
        if not host:
            return {"ok": False, "passed": False, "error": "缺少 host 或 url", "latency_ms": 0.0}
        port = int(cfg.get("port") or (443 if proto == "https" else 80))
        path = str(cfg.get("path") or "/")
        if not path.startswith("/"):
            path = "/" + path
        url = f"{proto}://{host}:{port}{path}"
    method = str(cfg.get("method") or "GET").upper()
    headers = dict(cfg.get("headers") or {})
    encoding = str(cfg.get("encoding") or "utf-8")
    body = cfg.get("body")
    data: bytes | None = None
    if body is not None and body != "":
        if isinstance(body, (dict, list)):
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers.setdefault("Content-Type", "application/json")
        else:
            data = str(body).encode(encoding, errors="replace")

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    ctx_ssl = None
    if url.lower().startswith("https://") and not bool(cfg.get("verify_tls", True)):
        ctx_ssl = ssl.create_default_context()
        ctx_ssl.check_hostname = False
        ctx_ssl.verify_mode = ssl.CERT_NONE

    t0 = time.perf_counter()
    status_code = 0
    raw = b""
    err = ""
    try:
        with urllib.request.urlopen(req, timeout=timeout_s, context=ctx_ssl) as resp:
            status_code = int(getattr(resp, "status", 200))
            raw = resp.read(65536)
    except urllib.error.HTTPError as exc:
        status_code = int(exc.code)
        try:
            raw = exc.read(65536)
        except Exception:
            raw = b""
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    preview = _decode_preview(raw, encoding=encoding, fmt="text")

    exp_status_raw = cfg.get("expect_status")
    allowed_status: list[int] = []
    if isinstance(exp_status_raw, list):
        allowed_status = [int(x) for x in exp_status_raw]
    elif exp_status_raw not in (None, ""):
        allowed_status = [int(exp_status_raw)]

    if err:
        return {
            "ok": False,
            "passed": False,
            "protocol": proto,
            "target": url,
            "method": method,
            "status_code": status_code,
            "bytes_len": len(raw),
            "latency_ms": latency_ms,
            "preview": preview,
            "error": err,
        }
    status_ok = (status_code in allowed_status) if allowed_status else (200 <= status_code < 400)
    passed = status_ok
    if not status_ok:
        err = f"HTTP 状态码 {status_code} 不在期望范围 {allowed_status or '2xx-3xx'}"
    if passed and cfg.get("expect_op"):
        op_ok, op_msg = eval_condition(str(cfg["expect_op"]), cfg.get("expected", ""), preview)
        if not op_ok:
            passed = False
            err = op_msg
    return {
        "ok": True,
        "passed": passed,
        "protocol": proto,
        "target": url,
        "method": method,
        "status_code": status_code,
        "bytes_len": len(raw),
        "latency_ms": latency_ms,
        "preview": preview,
        "error": err,
    }


def _probe_tcp(cfg: dict[str, Any], default_host: str, default_src_ip: str, timeout_s: float) -> dict[str, Any]:
    host = str(cfg.get("host") or default_host).strip()
    if not host:
        return {"ok": False, "passed": False, "protocol": "tcp", "error": "缺少 host", "latency_ms": 0.0}
    port = int(cfg.get("port") or 0)
    if not (1 <= port <= 65535):
        return {"ok": False, "passed": False, "protocol": "tcp", "error": f"非法端口: {port}", "latency_ms": 0.0}
    src_ip = str(cfg.get("source_ip") or default_src_ip).strip()
    fmt = str(cfg.get("format") or "text")
    encoding = str(cfg.get("encoding") or "utf-8")
    tx = _encode_payload(cfg.get("payload"), fmt=fmt, encoding=encoding)
    expect_no_reply = bool(cfg.get("expect_no_reply", False))

    t0 = time.perf_counter()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout_s)
    rx = b""
    err = ""
    connected = False
    try:
        if src_ip:
            sock.bind((src_ip, 0))
        sock.connect((host, port))
        connected = True
        if tx:
            sock.sendall(tx)
            try:
                rx = sock.recv(4096)
            except socket.timeout:
                if not expect_no_reply:
                    err = "等待应答超时"
        elif cfg.get("read_banner", False):
            try:
                rx = sock.recv(1024)
            except socket.timeout:
                rx = b""
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
    finally:
        sock.close()
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    preview = _decode_preview(rx, encoding=encoding, fmt=fmt)

    if not connected:
        return {
            "ok": False,
            "passed": False,
            "protocol": "tcp",
            "target": f"tcp://{host}:{port}",
            "bytes_len": 0,
            "latency_ms": latency_ms,
            "preview": "",
            "error": err or "连接失败",
        }
    if expect_no_reply:
        passed = len(rx) == 0
        if not passed:
            err = f"期望无应答但收到 {len(rx)} 字节"
    elif err:
        passed = False
    else:
        passed = True
        if cfg.get("expect_op"):
            op_ok, op_msg = eval_condition(str(cfg["expect_op"]), cfg.get("expected", ""), preview)
            if not op_ok:
                passed = False
                err = op_msg
    return {
        "ok": True,
        "passed": passed,
        "protocol": "tcp",
        "target": f"tcp://{host}:{port}",
        "bytes_len": len(rx),
        "latency_ms": latency_ms,
        "preview": preview,
        "error": err,
    }


def _probe_udp(cfg: dict[str, Any], default_host: str, default_src_ip: str, timeout_s: float) -> dict[str, Any]:
    host = str(cfg.get("host") or default_host).strip()
    if not host:
        return {"ok": False, "passed": False, "protocol": "udp", "error": "缺少 host", "latency_ms": 0.0}
    port = int(cfg.get("port") or 0)
    if not (1 <= port <= 65535):
        return {"ok": False, "passed": False, "protocol": "udp", "error": f"非法端口: {port}", "latency_ms": 0.0}
    src_ip = str(cfg.get("source_ip") or default_src_ip).strip()
    fmt = str(cfg.get("format") or "text")
    encoding = str(cfg.get("encoding") or "utf-8")
    tx = _encode_payload(cfg.get("payload"), fmt=fmt, encoding=encoding)
    expect_no_reply = bool(cfg.get("expect_no_reply", False))

    t0 = time.perf_counter()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout_s)
    rx = b""
    err = ""
    try:
        if src_ip:
            sock.bind((src_ip, 0))
        sock.sendto(tx, (host, port))
        try:
            rx, _ = sock.recvfrom(4096)
        except socket.timeout:
            if not expect_no_reply:
                err = "等待 UDP 应答超时"
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
    finally:
        sock.close()
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    preview = _decode_preview(rx, encoding=encoding, fmt=fmt)

    if expect_no_reply:
        passed = len(rx) == 0 and (not err or "超时" in err)
        if passed:
            err = ""
    elif err:
        passed = False
    else:
        passed = True
        if cfg.get("expect_op"):
            op_ok, op_msg = eval_condition(str(cfg["expect_op"]), cfg.get("expected", ""), preview)
            if not op_ok:
                passed = False
                err = op_msg
    return {
        "ok": not (err and "超时" not in err and not expect_no_reply),
        "passed": passed,
        "protocol": "udp",
        "target": f"udp://{host}:{port}",
        "bytes_len": len(rx),
        "latency_ms": latency_ms,
        "preview": preview,
        "error": err,
    }


def _probe_modbus_tcp(cfg: dict[str, Any], default_host: str, default_src_ip: str, timeout_s: float) -> dict[str, Any]:
    host = str(cfg.get("host") or default_host).strip()
    if not host:
        return {"ok": False, "passed": False, "protocol": "modbus_tcp", "error": "缺少 host", "latency_ms": 0.0}
    port = int(cfg.get("port") or 502)
    src_ip = str(cfg.get("source_ip") or default_src_ip).strip()
    unit_id = int(cfg.get("unit_id", 1)) & 0xFF
    fc = int(cfg.get("function_code", 3)) & 0xFF
    addr = int(cfg.get("address", 0)) & 0xFFFF
    qty = max(1, int(cfg.get("quantity", 1))) & 0xFFFF
    pdu = struct.pack(">BHH", fc, addr, qty)
    mbap = struct.pack(">HHHB", 1, 0, len(pdu) + 1, unit_id)
    frame = mbap + pdu

    t0 = time.perf_counter()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout_s)
    rx = b""
    err = ""
    try:
        if src_ip:
            sock.bind((src_ip, 0))
        sock.connect((host, port))
        sock.sendall(frame)
        rx = sock.recv(512)
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
    finally:
        sock.close()
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    if err or len(rx) < 9:
        return {
            "ok": False,
            "passed": False,
            "protocol": "modbus_tcp",
            "target": f"modbus://{host}:{port}/u{unit_id}/fc{fc}@{addr}",
            "bytes_len": len(rx),
            "latency_ms": latency_ms,
            "preview": rx.hex(),
            "error": err or f"应答过短 ({len(rx)} 字节)",
        }
    rx_fc = rx[7]
    if rx_fc == (fc | 0x80):
        exc_code = rx[8]
        return {
            "ok": True,
            "passed": False,
            "protocol": "modbus_tcp",
            "target": f"modbus://{host}:{port}/u{unit_id}/fc{fc}@{addr}",
            "bytes_len": len(rx),
            "latency_ms": latency_ms,
            "preview": f"exception=0x{exc_code:02X}",
            "error": f"Modbus 异常码 0x{exc_code:02X}",
        }
    preview = rx[8:].hex()
    passed = rx_fc == fc
    if passed and cfg.get("expect_op"):
        op_ok, op_msg = eval_condition(str(cfg["expect_op"]), cfg.get("expected", ""), preview)
        if not op_ok:
            passed = False
            err = op_msg
    return {
        "ok": True,
        "passed": passed,
        "protocol": "modbus_tcp",
        "target": f"modbus://{host}:{port}/u{unit_id}/fc{fc}@{addr}",
        "bytes_len": len(rx),
        "latency_ms": latency_ms,
        "preview": preview,
        "error": err or ("" if passed else f"功能码不匹配: 期望 {fc}, 实际 {rx_fc}"),
    }


def run_single_probe(cfg: dict[str, Any], default_host: str = "", default_src_ip: str = "", default_timeout_s: float = 3.0) -> dict[str, Any]:
    proto = str(cfg.get("protocol") or "").strip().lower()
    if not proto and str(cfg.get("url") or "").lower().startswith(("http://", "https://")):
        proto = str(cfg["url"]).split(":", 1)[0].lower()
    if not proto:
        proto = "tcp"
    if proto not in SUPPORTED_PROTOCOLS:
        return {"ok": False, "passed": False, "protocol": proto, "error": f"不支持的协议: {proto}（支持: {', '.join(SUPPORTED_PROTOCOLS)}）", "latency_ms": 0.0}
    timeout_s = max(0.1, float(cfg.get("timeout_s", default_timeout_s)))
    if proto in ("http", "https"):
        return _probe_http({**cfg, "protocol": proto}, default_host=default_host, timeout_s=timeout_s)
    if proto == "tcp":
        return _probe_tcp(cfg, default_host=default_host, default_src_ip=default_src_ip, timeout_s=timeout_s)
    if proto == "udp":
        return _probe_udp(cfg, default_host=default_host, default_src_ip=default_src_ip, timeout_s=timeout_s)
    return _probe_modbus_tcp(cfg, default_host=default_host, default_src_ip=default_src_ip, timeout_s=timeout_s)


class ProbeEndpointStep(StepPlugin):
    action = "probe.endpoint"
    group = "通用接口探测"
    label = "单点多协议接口探测"
    description = "按配置协议（http / https / tcp / udp / modbus_tcp）探测单个接口连通性、延迟与响应断言。"
    color = "#0f766e"
    lane = "channel"
    params_schema = {
        "type": "object",
        "properties": {
            "protocol": {"type": "string", "title": "协议类型", "enum": list(SUPPORTED_PROTOCOLS), "default": "http"},
            "url": {"type": "string", "title": "完整 URL（HTTP/HTTPS 可选）", "default": ""},
            "host": {"type": "string", "title": "目标 IP / 主机名（留空取默认资源）", "default": ""},
            "port": {"type": "integer", "title": "目标端口（留空按协议默认）"},
            "path": {"type": "string", "title": "HTTP 路径", "default": "/"},
            "method": {"type": "string", "title": "HTTP 方法", "enum": ["GET", "POST", "HEAD", "OPTIONS", "PUT", "DELETE"], "default": "GET"},
            "headers": {"type": "object", "title": "HTTP 请求头（可选）", "default": {}},
            "body": {"title": "HTTP 请求体（可选）"},
            "verify_tls": {"type": "boolean", "title": "校验证书 (HTTPS)", "default": True},
            "expect_status": {"title": "期望 HTTP 状态码（数字或数组，可选）"},
            "payload": {"title": "TCP/UDP 发送内容（可选）", "default": ""},
            "format": {"type": "string", "title": "报文格式", "enum": ["text", "hex"], "default": "text"},
            "encoding": {"type": "string", "title": "文本编码", "default": "utf-8"},
            "read_banner": {"type": "boolean", "title": "TCP 空载荷时读取 Banner", "default": False},
            "expect_no_reply": {"type": "boolean", "title": "期望无应答", "default": False},
            "unit_id": {"type": "integer", "title": "Modbus 站号", "default": 1},
            "function_code": {"type": "integer", "title": "Modbus 功能码", "default": 3},
            "address": {"type": "integer", "title": "Modbus 起始地址", "default": 0},
            "quantity": {"type": "integer", "title": "Modbus 寄存器数量", "default": 1},
            "expect_op": {"type": "string", "title": "响应断言符（可选）", "enum": ["", "eq", "neq", "contains", "not_contains", "regex", "not_empty", "empty"], "default": ""},
            "expected": {"title": "期望值（可选）", "default": ""},
            "source_ip": {"type": "string", "title": "绑定源网卡 IP（可选）", "default": ""},
            "timeout_s": {"type": "number", "title": "超时(秒)", "default": 3.0},
        },
        "required": ["protocol"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        d_host, d_src = _conn_defaults(ctx, params)
        res = run_single_probe(params, default_host=d_host, default_src_ip=d_src, default_timeout_s=float(params.get("timeout_s", 3.0)))
        actual = f"{res.get('target', '')} · {res.get('latency_ms', 0)}ms"
        if res.get("status_code"):
            actual += f" · HTTP {res['status_code']}"
        elif res.get("preview"):
            actual += f" · {res['preview'][:80]}"
        return StepResult(
            ok=bool(res.get("ok")),
            passed=bool(res.get("passed")),
            actual=actual,
            error=str(res.get("error") or ""),
            duration_ms=float(res.get("latency_ms", 0.0)),
            output_var=res,
            metrics={"latency_ms": float(res.get("latency_ms", 0.0)), "bytes_len": int(res.get("bytes_len", 0))},
            measurements=[Metric(name="probe_latency_ms", value=float(res.get("latency_ms", 0.0)), unit="ms")],
        )


class ProbePortScanStep(StepPlugin):
    action = "probe.port_scan"
    group = "通用接口探测"
    label = "端口与 Banner 探测"
    description = "扫描指定主机的 TCP/UDP 端口列表或区间（如 21,22,80,8000-8005），可选发送探测报文读取 Banner。"
    color = "#0d9488"
    lane = "channel"
    params_schema = {
        "type": "object",
        "properties": {
            "host": {"type": "string", "title": "目标 IP / 主机名（留空取默认资源）", "default": ""},
            "ports": {"title": "端口列表或范围（如 80,443,8000-8010 或数组）", "default": "80,443"},
            "protocol": {"type": "string", "title": "协议", "enum": ["tcp", "udp"], "default": "tcp"},
            "payload": {"type": "string", "title": "可选探测载荷", "default": ""},
            "format": {"type": "string", "title": "载荷格式", "enum": ["text", "hex"], "default": "text"},
            "read_banner": {"type": "boolean", "title": "TCP 连接后读取 Banner", "default": True},
            "timeout_s": {"type": "number", "title": "单端口超时(秒)", "default": 1.0},
            "concurrency": {"type": "integer", "title": "并发数", "default": 8, "minimum": 1, "maximum": 64},
            "expect_open_ports": {"type": "array", "title": "必须开放的端口（可选）", "items": {"type": "integer"}, "default": []},
            "source_ip": {"type": "string", "title": "绑定源网卡 IP（可选）", "default": ""},
        },
        "required": ["ports"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.perf_counter()
        host, src_ip = _conn_defaults(ctx, params)
        if not host:
            return StepResult(ok=False, passed=False, error="未指定 host 且默认资源无 host")
        ports = _parse_ports(params.get("ports"))
        if not ports:
            return StepResult(ok=False, passed=False, error="端口列表为空或格式非法")
        proto = str(params.get("protocol") or "tcp").lower()
        timeout_s = max(0.1, float(params.get("timeout_s", 1.0)))
        workers = max(1, min(64, int(params.get("concurrency", 8))))

        def _scan_one(port: int) -> dict[str, Any]:
            if getattr(ctx, "cancel_token", None) is not None and ctx.cancel_token.cancelled:
                return {"port": port, "open": False, "cancelled": True}
            cfg = {
                "protocol": proto,
                "host": host,
                "port": port,
                "source_ip": src_ip,
                "payload": params.get("payload", ""),
                "format": params.get("format", "text"),
                "read_banner": bool(params.get("read_banner", True)),
                "timeout_s": timeout_s,
            }
            r = run_single_probe(cfg, default_host=host, default_src_ip=src_ip, default_timeout_s=timeout_s)
            is_open = bool(r.get("ok")) if proto == "tcp" else bool(r.get("passed"))
            return {
                "port": port,
                "protocol": proto,
                "open": is_open,
                "latency_ms": r.get("latency_ms", 0.0),
                "banner": r.get("preview", ""),
                "error": r.get("error", "") if not is_open else "",
            }

        results: list[dict[str, Any]] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
            results = list(ex.map(_scan_one, ports))
        results.sort(key=lambda x: x["port"])
        open_ports = [r["port"] for r in results if r.get("open")]
        required_open = [int(p) for p in (params.get("expect_open_ports") or [])]
        missing = [p for p in required_open if p not in open_ports]
        passed = len(missing) == 0
        dur = round((time.perf_counter() - t0) * 1000.0, 2)
        payload = {"host": host, "protocol": proto, "scanned": len(ports), "open_ports": open_ports, "results": results}
        return StepResult(
            ok=True,
            passed=passed,
            actual=f"{host} 扫描 {len(ports)} 端口，开放 {len(open_ports)} 个: {open_ports[:20]}",
            error=f"期望开放端口未连通: {missing}" if missing else "",
            duration_ms=dur,
            output_var=payload,
            metrics={"scanned_ports": len(ports), "open_ports": len(open_ports)},
            attachments=[Attachment(name="port_scan.json", content_type="application/json", content=json.dumps(payload, ensure_ascii=False, indent=2))],
        )


class ProbeScanExportStep(StepPlugin):
    action = "probe.scan_export"
    group = "通用接口探测"
    label = "批量配置化探测并导出接口库"
    description = "按配置的协议与目标列表批量探测（支持 HTTP base_url+paths 快捷方式或混合多协议 targets），导出兼容「接口库」的 JSON 文件。"
    color = "#0369a1"
    lane = "channel"
    params_schema = {
        "type": "object",
        "properties": {
            "protocol": {"type": "string", "title": "默认协议", "enum": list(SUPPORTED_PROTOCOLS), "default": "http"},
            "host": {"type": "string", "title": "默认目标 IP / 主机名", "default": ""},
            "base_url": {"type": "string", "title": "HTTP 快捷基础地址（如 http://127.0.0.1:8080）", "default": ""},
            "paths": {"type": "array", "title": "HTTP 快捷路径列表（配合 base_url 使用）", "items": {"type": "string"}, "default": []},
            "targets": {"type": "array", "title": "多协议探测目标列表（对象数组，可覆盖 protocol/port/path/payload 等）", "default": []},
            "source_ip": {"type": "string", "title": "默认绑定源网卡 IP（可选）", "default": ""},
            "timeout_s": {"type": "number", "title": "单接口超时(秒)", "default": 3.0},
            "export_to_interfaces": {"type": "boolean", "title": "同时写入项目接口库 interfaces/*.json", "default": False},
            "project_id": {"type": "string", "title": "目标项目 ID（导出接口库时使用）", "default": "hub"},
            "save_name": {"type": "string", "title": "导出文件名（留空自动命名）", "default": ""},
            "output_path": {"type": "string", "title": "自定义输出文件路径（可选）", "default": ""},
            "require_all_pass": {"type": "boolean", "title": "要求全部探测项通过", "default": False},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.perf_counter()
        d_host, d_src = _conn_defaults(ctx, params)
        d_proto = str(params.get("protocol") or "http").lower()
        d_timeout = max(0.1, float(params.get("timeout_s", 3.0)))

        raw_targets: list[dict[str, Any]] = []
        base_url = str(params.get("base_url") or "").strip().rstrip("/")
        if base_url and isinstance(params.get("paths"), list):
            for p in params["paths"]:
                ps = str(p).strip()
                if not ps:
                    continue
                if not ps.startswith("/"):
                    ps = "/" + ps
                raw_targets.append({
                    "name": f"GET {ps}",
                    "section": "http",
                    "protocol": base_url.split(":", 1)[0].lower() if "://" in base_url else d_proto,
                    "url": f"{base_url}{ps}",
                    "method": "GET",
                })
        for t in (params.get("targets") or []):
            if isinstance(t, dict):
                raw_targets.append(t)

        if not raw_targets:
            return StepResult(ok=False, passed=False, error="未配置任何探测目标（请填写 targets 或 base_url + paths）")

        items: list[dict[str, Any]] = []
        details: list[dict[str, Any]] = []
        ok_cnt = 0
        for idx, tcfg in enumerate(raw_targets, 1):
            if getattr(ctx, "cancel_token", None) is not None and ctx.cancel_token.cancelled:
                break
            merged = {"protocol": d_proto, "host": d_host, "source_ip": d_src, "timeout_s": d_timeout, **tcfg}
            res = run_single_probe(merged, default_host=d_host, default_src_ip=d_src, default_timeout_s=d_timeout)
            passed_i = bool(res.get("passed"))
            if passed_i:
                ok_cnt += 1
            proto = str(res.get("protocol") or d_proto)
            sec = str(tcfg.get("section") or proto)
            alias = str(tcfg.get("alias") or tcfg.get("name") or f"{proto}.{idx}")
            comp = str(tcfg.get("component") or tcfg.get("method") or proto.upper())
            attr = str(tcfg.get("attr") or tcfg.get("path") or res.get("target") or alias)
            items.append({
                "alias": alias,
                "section": sec,
                "component": comp,
                "attr": attr,
                "type": proto,
                "default": str(res.get("status_code") or res.get("preview") or ""),
            })
            details.append({"alias": alias, "section": sec, **res})

        total = len(details)
        env_tag = str(params.get("env") or getattr(ctx, "env", "") or "").strip()
        save_name = _safe_tag(str(params.get("save_name") or f"probe_{d_proto}_{d_host or 'targets'}"))
        payload: dict[str, Any] = {
            "name": save_name,
            "source": f"probe:{d_proto}:{d_host or 'multi'}",
            "imported_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "protocol": d_proto,
            "count": len(items),
            "passed_count": ok_cnt,
            "items": items,
            "details": details,
        }
        if env_tag:
            payload["env"] = env_tag
        out_path_str = ""
        raw_out = str(params.get("output_path") or "").strip()
        if raw_out or bool(params.get("export_to_interfaces", False)):
            if raw_out:
                out_path = Path(raw_out)
            else:
                pid = str(params.get("project_id") or "hub").strip() or "hub"
                out_path = default_root_dir() / "projects" / pid / "interfaces" / f"{save_name}.json"
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            out_path_str = str(out_path)

        dur = round((time.perf_counter() - t0) * 1000.0, 2)
        require_all = bool(params.get("require_all_pass", False))
        passed = (ok_cnt == total) if require_all else (total > 0)
        actual = f"已探测 {total} 项接口（通过 {ok_cnt}）"
        if out_path_str:
            actual += f" -> {Path(out_path_str).name}"
        return StepResult(
            ok=True,
            passed=passed,
            actual=actual,
            error="" if passed else f"存在未通过探测项: {total - ok_cnt}/{total}",
            duration_ms=dur,
            output_var={"count": total, "passed_count": ok_cnt, "path": out_path_str, "items": items, "details": details},
            metrics={"probe_total": total, "probe_passed": ok_cnt},
            attachments=[Attachment(name=f"{save_name}.json", content_type="application/json", content=json.dumps(payload, ensure_ascii=False, indent=2))],
        )


def _infer_value_type(val: Any) -> str:
    if isinstance(val, bool):
        return "boolean"
    if isinstance(val, int):
        return "integer"
    if isinstance(val, float):
        return "number"
    if isinstance(val, (dict, list)):
        return "json"
    s = str(val if val is not None else "").strip()
    if s.lower() in ("true", "false"):
        return "boolean"
    if re.fullmatch(r"-?\d+", s):
        return "integer"
    if re.fullmatch(r"-?\d+\.\d+", s):
        return "number"
    if (s.startswith("{") and s.endswith("}")) or (s.startswith("[") and s.endswith("]")):
        try:
            parsed = json.loads(s)
            if isinstance(parsed, (dict, list)):
                return "json"
        except Exception:
            pass
    return "string"


class ProbeUpdateInterfaceStep(StepPlugin):
    action = "probe.update_interface"
    group = "通用接口探测"
    label = "回写/批量更新接口库条目"
    description = "将测试结果中的类型（type）、分类（category）、默认值（default）、说明（note）单条或批量写回项目接口集 JSON/YAML；支持根据实测值自动推断类型与 upsert 新增。"
    color = "#0284c7"
    lane = "control"
    params_schema = {
        "type": "object",
        "properties": {
            "project_id": {"type": "string", "title": "目标项目 ID", "default": ""},
            "interface_name": {"type": "string", "title": "接口集文件名（不含扩展名）", "default": ""},
            "source": {"type": "string", "title": "存储位置", "enum": ["root", "configs"], "default": "root"},
            "env": {"type": "string", "title": "写入环境标签（可选，留空保留原值）", "default": ""},
            "alias": {"type": "string", "title": "单条匹配别名 alias（可选）", "default": ""},
            "component": {"type": "string", "title": "组件 / 方法 component（可选）", "default": ""},
            "attr": {"type": "string", "title": "属性 / 路径 attr（可选）", "default": ""},
            "type": {"type": "string", "title": "写入类型 type（可选）", "default": ""},
            "category": {"type": "string", "title": "写入分类 category（可选）", "default": ""},
            "default": {"title": "写入默认值 default（可选）"},
            "note": {"type": "string", "title": "写入说明 note（可选）", "default": ""},
            "value": {"title": "用于自动推断类型的实测值（配合 infer_type）"},
            "infer_type": {"type": "boolean", "title": "未显式指定 type 时按 value/default 自动推断类型", "default": False},
            "upsert": {"type": "boolean", "title": "未找到匹配条目时自动新增", "default": True},
            "updates": {"type": "array", "title": "批量更新列表（对象数组，每项字段同上）", "default": []},
        },
        "required": ["project_id", "interface_name"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        from ...core.projects import load_project_interface, save_project_interface

        t0 = time.perf_counter()
        pid = str(params.get("project_id") or "").strip()
        if_name = str(params.get("interface_name") or "").strip()
        source = str(params.get("source") or "root").strip() or "root"
        if not pid or not if_name:
            return StepResult(ok=False, passed=False, error="缺少 project_id 或 interface_name")

        root = default_root_dir()
        try:
            loaded = load_project_interface(root, pid, if_name, source=source)
            if loaded.get("kind") == "openapi":
                return StepResult(ok=False, passed=False, error="OpenAPI 规范文件不支持条目回写，请使用独立 JSON 接口集")
            items: list[dict[str, Any]] = [dict(x) for x in (loaded.get("items") or []) if isinstance(x, dict)]
        except FileNotFoundError:
            items = []

        raw_updates = params.get("updates")
        batch: list[dict[str, Any]] = []
        if isinstance(raw_updates, list) and raw_updates:
            batch = [u for u in raw_updates if isinstance(u, dict)]
        else:
            batch = [{
                "alias": params.get("alias", ""),
                "component": params.get("component", ""),
                "attr": params.get("attr", ""),
                "type": params.get("type", ""),
                "category": params.get("category", ""),
                "default": params.get("default") if "default" in params else None,
                "has_default": "default" in params,
                "note": params.get("note", ""),
                "value": params.get("value") if "value" in params else None,
                "infer_type": params.get("infer_type", False),
            }]

        upsert = bool(params.get("upsert", True))
        default_infer = bool(params.get("infer_type", False))
        updated_cnt = 0
        added_cnt = 0
        skipped_cnt = 0
        changed_summary: list[dict[str, Any]] = []

        for u in batch:
            alias = str(u.get("alias") or "").strip()
            comp = str(u.get("component") or "").strip()
            attr = str(u.get("attr") or "").strip()
            if not alias and not (comp and attr) and not attr:
                skipped_cnt += 1
                continue

            match_idx = -1
            for i, ex in enumerate(items):
                if alias and str(ex.get("alias") or "").strip() == alias:
                    match_idx = i
                    break
                if comp and attr and str(ex.get("component") or "").strip() == comp and str(ex.get("attr") or "").strip() == attr:
                    match_idx = i
                    break
                if not alias and not comp and attr and str(ex.get("attr") or "").strip() == attr:
                    match_idx = i
                    break

            target_type = str(u.get("type") or "").strip()
            use_infer = bool(u.get("infer_type", default_infer))
            if not target_type and use_infer:
                sample_val = u.get("value")
                if sample_val is None and u.get("has_default", "default" in u):
                    sample_val = u.get("default")
                if sample_val is not None:
                    target_type = _infer_value_type(sample_val)

            if match_idx >= 0:
                entry = items[match_idx]
                if alias:
                    entry["alias"] = alias
                if comp:
                    entry["component"] = comp
                if attr:
                    entry["attr"] = attr
                if target_type:
                    entry["type"] = target_type
                cat = str(u.get("category") or "").strip()
                if cat:
                    entry["category"] = cat
                    entry["section"] = cat
                if u.get("has_default", "default" in u) and u.get("default") is not None:
                    entry["default"] = str(u.get("default"))
                note = str(u.get("note") or "").strip()
                if note:
                    entry["note"] = note
                updated_cnt += 1
                changed_summary.append({"op": "update", "alias": entry.get("alias", ""), "type": entry.get("type", ""), "category": entry.get("category") or entry.get("section", "")})
            elif upsert:
                new_alias = alias or (f"{comp}.{attr}" if comp and attr else attr)
                cat = str(u.get("category") or "").strip()
                new_entry: dict[str, Any] = {
                    "alias": new_alias,
                    "component": comp,
                    "attr": attr,
                    "type": target_type,
                    "default": "" if u.get("default") is None else str(u.get("default")),
                }
                if cat:
                    new_entry["category"] = cat
                    new_entry["section"] = cat
                note = str(u.get("note") or "").strip()
                if note:
                    new_entry["note"] = note
                items.append(new_entry)
                added_cnt += 1
                changed_summary.append({"op": "add", "alias": new_alias, "type": target_type, "category": cat})
            else:
                skipped_cnt += 1

        save_payload: dict[str, Any] = {"items": items}
        env_tag = str(params.get("env") or "").strip()
        if env_tag:
            save_payload["env"] = env_tag
        elif not items and getattr(ctx, "env", ""):
            save_payload["env"] = str(ctx.env)

        saved = save_project_interface(root, pid, if_name, save_payload, source=source)
        dur = round((time.perf_counter() - t0) * 1000.0, 2)
        total_touched = updated_cnt + added_cnt
        return StepResult(
            ok=True,
            passed=total_touched > 0,
            actual=f"更新 {updated_cnt} 条 / 新增 {added_cnt} 条 / 跳过 {skipped_cnt} 条 -> {saved.get('filename', if_name)}",
            error="" if total_touched > 0 else "未匹配到任何可更新或新增的接口条目",
            duration_ms=dur,
            output_var={"updated": updated_cnt, "added": added_cnt, "skipped": skipped_cnt, "total_items": len(items), "changes": changed_summary},
            metrics={"if_updated": updated_cnt, "if_added": added_cnt, "if_total": len(items)},
        )


PACK_META = {
    "id": "probe",
    "name": "通用接口探测",
    "description": "可配置协议（HTTP / HTTPS / TCP / UDP / Modbus TCP）接口探测、端口扫描、接口库导出与类型回写",
    "order": 35,
}


def register(registry: PluginRegistry) -> None:
    registry.register_step(ProbeEndpointStep())
    registry.register_step(ProbePortScanStep())
    registry.register_step(ProbeScanExportStep())
    registry.register_step(ProbeUpdateInterfaceStep())
