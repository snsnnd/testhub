# -*- coding: utf-8 -*-
"""
通用网络与协议原语插件（零第三方依赖、与任何设备业务解耦）：
  - net.tcp_exchange    — 连接 TCP 端口，发送 Hex/文本（支持突发连击），收回复并断言内容/字节数/耗时
  - net.udp_exchange    — 发送 UDP 报文并可选等待回复
  - net.modbus_exchange — 标准 Modbus TCP 请求（FC04/FC06/FC16，支持任意原始 FC 负向测试）
"""
from __future__ import annotations

import re
import socket
import struct
import time
from typing import Any

from ...core.assertions import eval_condition
from ...core.contracts import Metric, StepPlugin, StepResult
from ...core.registry import PluginRegistry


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


def _encode_payload(payload: str, fmt: str) -> bytes:
    f = fmt.strip().lower()
    if f == "hex":
        cleaned = re.sub(r"[\s:_-]+", "", payload)
        if not cleaned:
            return b""
        return bytes.fromhex(cleaned)
    return payload.encode("utf-8").decode("unicode_escape").encode("latin1") if "\\" in payload else payload.encode("gb18030")


class NetTcpExchangeStep(StepPlugin):
    action = "net.tcp_exchange"
    group = "网络与协议"
    label = "TCP 收发与断言"
    description = "直连指定 TCP 端口发送 Hex/文本（支持突发连发 repeat），接收应答并校验内容、字节数与耗时。"
    color = "#0284c7"
    lane = "channel"
    params_schema = {
        "type": "object",
        "properties": {
            "host": {"type": "string", "title": "目标 IP（留空取默认资源）", "default": ""},
            "port": {"type": "integer", "title": "目标端口"},
            "source_ip": {"type": "string", "title": "绑定源网卡 IP（留空取默认资源）", "default": ""},
            "payload": {"type": "string", "title": "发送内容（Hex 或文本）", "default": ""},
            "format": {"type": "string", "title": "格式", "enum": ["hex", "text"], "default": "hex"},
            "repeat": {"type": "integer", "title": "同一连接连续发送次数（突发测试）", "default": 1},
            "wait_s": {"type": "number", "title": "等待接收超时(秒)", "default": 2.5},
            "expect_no_reply": {"type": "boolean", "title": "期望无返回（超时即通过）", "default": False},
            "expect_op": {
                "type": "string",
                "title": "断言符",
                "enum": ["eq", "neq", "contains", "not_contains", "regex", "not_empty", "empty"],
                "default": "not_empty",
            },
            "expected": {"title": "期望值（可选）", "default": ""},
            "expect_bytes": {"type": "integer", "title": "期望字节数（可选）"},
            "max_latency_ms": {"type": "number", "title": "最大耗时门限(ms，可选)"},
            "latency_var": {"type": "string", "title": "耗时写入变量名（可选）", "default": ""},
            "close_immediately": {"type": "boolean", "title": "发完立即强断不等待接收", "default": False},
        },
        "required": ["port"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        host, src_ip = _conn_defaults(ctx, params)
        if not host:
            return StepResult(ok=False, passed=False, error="未指定 host 且默认资源无 host")
        port = int(params["port"])
        fmt = str(params.get("format") or "hex")
        tx = _encode_payload(str(params.get("payload") or ""), fmt)
        repeat = max(1, int(params.get("repeat", 1)))
        wait_s = float(params.get("wait_s", 2.5))
        close_now = bool(params.get("close_immediately", False))
        expect_no_reply = bool(params.get("expect_no_reply", False))

        t0 = time.perf_counter()
        raw = b""
        sock: socket.socket | None = None
        try:
            src = (src_ip, 0) if src_ip else None
            sock = socket.create_connection((host, port), timeout=min(4.0, max(1.0, wait_s)), source_address=src)
            sock.settimeout(wait_s)
            for _ in range(repeat):
                if tx:
                    sock.sendall(tx)
            if close_now:
                dt = (time.perf_counter() - t0) * 1000.0
                return StepResult(
                    ok=True,
                    passed=True,
                    actual=f"sent {len(tx)*repeat}B & closed",
                    duration_ms=dt,
                    metrics={"tx_bytes": len(tx) * repeat, "latency_ms": round(dt, 2)},
                    meta={"tx_hex": tx.hex(), "rx_hex": ""},
                )
            chunks: list[bytes] = []
            try:
                while True:
                    ch = sock.recv(4096)
                    if not ch:
                        break
                    chunks.append(ch)
                    if ch.endswith(b"\r") or len(chunks) >= 8:
                        break
            except socket.timeout:
                pass
            raw = b"".join(chunks)
        except Exception as exc:
            dt = (time.perf_counter() - t0) * 1000.0
            return StepResult(ok=False, passed=False, error=f"TCP {host}:{port} 失败: {type(exc).__name__}: {exc}", duration_ms=dt)
        finally:
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass

        dt = (time.perf_counter() - t0) * 1000.0
        txt = raw.decode("gb18030", errors="replace").rstrip("\r\n")
        latency_var = str(params.get("latency_var") or "").strip()
        if latency_var:
            ctx.vars[latency_var] = round(dt, 2)

        errs: list[str] = []
        if expect_no_reply:
            if raw:
                errs.append(f"期望无返回，实际收到 {len(raw)}B: {txt[:80]!r}")
        else:
            expect_op = str(params.get("expect_op") or "not_empty")
            expected = params.get("expected", "")
            check_exp = (params.get("expected") not in (None, "")) or expect_op in ("not_empty", "empty")
            if check_exp:
                c_ok, c_err = eval_condition(expect_op, expected, txt, ok=True)
                if not c_ok:
                    errs.append(c_err)
            if params.get("expect_bytes") not in (None, ""):
                exp_b = int(params["expect_bytes"])
                if len(raw) != exp_b:
                    errs.append(f"字节数期望 {exp_b}B，实际 {len(raw)}B")
            if params.get("max_latency_ms") not in (None, ""):
                lim = float(params["max_latency_ms"])
                if dt > lim:
                    errs.append(f"耗时 {dt:.1f}ms 超过阈值 {lim:.1f}ms")

        passed = not errs
        return StepResult(
            ok=True,
            passed=passed,
            actual=txt if raw else "(无返回)",
            error="; ".join(errs),
            duration_ms=dt,
            output_var=txt,
            metrics={"rx_bytes": len(raw), "tx_bytes": len(tx) * repeat, "latency_ms": round(dt, 2)},
            measurements=[Metric(name="tcp_latency", value=round(dt, 2), unit="ms", passed=passed)],
            meta={"host": host, "port": port, "tx_hex": tx.hex(), "rx_hex": raw.hex(), "repeat": repeat},
        )


class NetUdpExchangeStep(StepPlugin):
    action = "net.udp_exchange"
    group = "网络与协议"
    label = "UDP 收发与断言"
    description = "向目标 UDP 端口发送 Hex/文本并可选等待应答。"
    color = "#0369a1"
    lane = "channel"
    params_schema = {
        "type": "object",
        "properties": {
            "host": {"type": "string", "title": "目标 IP（留空取默认资源）", "default": ""},
            "port": {"type": "integer", "title": "目标端口"},
            "local_port": {"type": "integer", "title": "本地绑定端口（0=随机）", "default": 0},
            "source_ip": {"type": "string", "title": "绑定源网卡 IP", "default": ""},
            "payload": {"type": "string", "title": "发送内容", "default": ""},
            "format": {"type": "string", "enum": ["hex", "text"], "default": "hex"},
            "wait_s": {"type": "number", "title": "等待应答秒数（0=仅发送）", "default": 1.5},
            "expect_op": {"type": "string", "enum": ["eq", "neq", "contains", "not_contains", "regex", "not_empty", "empty"], "default": "not_empty"},
            "expected": {"default": ""},
        },
        "required": ["port"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        host, src_ip = _conn_defaults(ctx, params)
        if not host:
            return StepResult(ok=False, passed=False, error="未指定 host 且默认资源无 host")
        port = int(params["port"])
        local_port = int(params.get("local_port", 0))
        tx = _encode_payload(str(params.get("payload") or ""), str(params.get("format") or "hex"))
        wait_s = float(params.get("wait_s", 1.5))

        t0 = time.perf_counter()
        us = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        us.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            us.bind((src_ip or "0.0.0.0", local_port))
            if tx:
                us.sendto(tx, (host, port))
            if wait_s <= 0:
                dt = (time.perf_counter() - t0) * 1000.0
                return StepResult(ok=True, passed=True, actual=f"sent {len(tx)}B", duration_ms=dt)
            us.settimeout(wait_s)
            try:
                raw, _ = us.recvfrom(4096)
            except socket.timeout:
                raw = b""
            dt = (time.perf_counter() - t0) * 1000.0
            txt = raw.decode("gb18030", errors="replace").rstrip("\r\n")
            c_ok, c_err = eval_condition(str(params.get("expect_op") or "not_empty"), params.get("expected", ""), txt, ok=True)
            return StepResult(
                ok=True,
                passed=c_ok,
                actual=txt if raw else "(超时无应答)",
                error="" if c_ok else c_err,
                duration_ms=dt,
                output_var=txt,
                metrics={"rx_bytes": len(raw), "latency_ms": round(dt, 2)},
                meta={"tx_hex": tx.hex(), "rx_hex": raw.hex()},
            )
        except Exception as exc:
            return StepResult(ok=False, passed=False, error=f"UDP 失败: {type(exc).__name__}: {exc}", duration_ms=(time.perf_counter() - t0) * 1000.0)
        finally:
            us.close()


def _recv_exact(sock: socket.socket, size: int) -> bytes:
    buf = bytearray()
    while len(buf) < size:
        chunk = sock.recv(size - len(buf))
        if not chunk:
            raise ConnectionError(f"Modbus 连接提前关闭，尚缺 {size - len(buf)}B")
        buf.extend(chunk)
    return bytes(buf)


def encode_modbus_request(
    fc: int,
    *,
    address: int = 0,
    quantity: int | None = None,
    value: int | None = None,
    registers: list[int] | tuple[int, ...] | None = None,
    raw_pdu: bytes | None = None,
) -> bytes:
    """编码标准 Modbus PDU；返回值不包含 MBAP 头。"""
    if raw_pdu is not None:
        if not raw_pdu:
            raise ValueError("raw_pdu 不能为空")
        return bytes(raw_pdu)
    if not 0 <= fc <= 0xFF:
        raise ValueError(f"功能码超出 1 字节范围: {fc}")
    if not 0 <= address <= 0xFFFF:
        raise ValueError(f"地址超出范围: {address}")
    if fc in (3, 4):
        qty = 4 if quantity is None else int(quantity)
        if not 1 <= qty <= 125:
            raise ValueError(f"FC{fc:02d} 读取数量必须为 1..125，实际 {qty}")
        return struct.pack(">BHH", fc, address, qty)
    if fc == 6:
        if value is None:
            raise ValueError("FC06 缺少 value_or_qty/写入值")
        if not 0 <= int(value) <= 0xFFFF:
            raise ValueError(f"FC06 写入值超出范围: {value}")
        return struct.pack(">BHH", fc, address, int(value))
    if fc == 16:
        if registers is None:
            raise ValueError("FC16 必须提供 registers，禁止使用非标准伪请求")
        regs = [int(v) for v in registers]
        qty = len(regs) if quantity is None else int(quantity)
        if not 1 <= qty <= 123:
            raise ValueError(f"FC16 写入数量必须为 1..123，实际 {qty}")
        if len(regs) != qty:
            raise ValueError(f"FC16 quantity={qty} 与 registers 数量 {len(regs)} 不一致")
        if any(v < 0 or v > 0xFFFF for v in regs):
            raise ValueError("FC16 registers 含有超出 uint16 范围的值")
        payload = b"".join(struct.pack(">H", v) for v in regs)
        return struct.pack(">BHHB", fc, address, qty, len(payload)) + payload
    # 保留任意功能码的三字段原语，用于非法功能码/异常响应测试。
    qty = 0 if quantity is None else int(quantity)
    return struct.pack(">BHH", fc, address, qty & 0xFFFF)


def decode_modbus_response(
    raw: bytes,
    *,
    transaction_id: int,
    unit_id: int,
    request_fc: int,
) -> dict[str, Any]:
    """严格校验并解析一个完整 Modbus TCP 响应。"""
    errors: list[str] = []
    if len(raw) < 8:
        return {"valid": False, "errors": [f"Modbus 应答过短: {len(raw)}B"], "rx_hex": raw.hex()}
    tid, protocol_id, declared_len, response_uid = struct.unpack(">HHHB", raw[:7])
    expected_len = 6 + declared_len
    if protocol_id != 0:
        errors.append(f"protocol_id 期望 0，实际 {protocol_id}")
    if tid != (transaction_id & 0xFFFF):
        errors.append(f"transaction_id 期望 {transaction_id & 0xFFFF}，实际 {tid}")
    if response_uid != (unit_id & 0xFF):
        errors.append(f"unit_id 期望 {unit_id & 0xFF}，实际 {response_uid}")
    if declared_len < 2:
        errors.append(f"MBAP length 非法: {declared_len}")
    if len(raw) != expected_len:
        errors.append(f"MBAP length 声明 {declared_len}B，实际总长 {len(raw)}B，期望 {expected_len}B")
    pdu = raw[7:]
    if not pdu:
        errors.append("缺少 PDU")
        return {"valid": not errors, "errors": errors, "rx_hex": raw.hex(), "transaction_id": tid, "unit_id": response_uid}
    response_fc = pdu[0]
    if response_fc not in (request_fc, request_fc | 0x80):
        errors.append(f"功能码期望 0x{request_fc:02X} 或异常 0x{request_fc | 0x80:02X}，实际 0x{response_fc:02X}")
    exception_code: int | None = None
    registers: list[int] = []
    echo_address: int | None = None
    echo_quantity: int | None = None
    echo_value: int | None = None
    if response_fc & 0x80:
        if len(pdu) != 2:
            errors.append(f"异常响应 PDU 应为 2B，实际 {len(pdu)}B")
        else:
            exception_code = pdu[1]
    elif request_fc in (3, 4):
        if len(pdu) < 2:
            errors.append("读寄存器响应缺少 byte_count")
        else:
            byte_count = pdu[1]
            if byte_count % 2:
                errors.append(f"byte_count 必须为偶数，实际 {byte_count}")
            if byte_count != len(pdu) - 2:
                errors.append(f"byte_count 声明 {byte_count}，实际数据 {len(pdu) - 2}B")
            if byte_count == len(pdu) - 2 and byte_count % 2 == 0:
                registers = [struct.unpack(">H", pdu[i : i + 2])[0] for i in range(2, len(pdu), 2)]
    elif request_fc == 6:
        if len(pdu) != 5:
            errors.append(f"FC06 响应应为 5B PDU，实际 {len(pdu)}B")
        else:
            echo_address, echo_value = struct.unpack(">HH", pdu[1:5])
            registers = [echo_value]
    elif request_fc == 16:
        if len(pdu) != 5:
            errors.append(f"FC16 响应应为 5B PDU，实际 {len(pdu)}B")
        else:
            echo_address, echo_quantity = struct.unpack(">HH", pdu[1:5])
            registers = [echo_address, echo_quantity]
    return {
        "valid": not errors,
        "errors": errors,
        "transaction_id": tid,
        "protocol_id": protocol_id,
        "unit_id": response_uid,
        "fc": response_fc,
        "exception": exception_code,
        "registers": registers,
        "echo_address": echo_address,
        "echo_quantity": echo_quantity,
        "echo_value": echo_value,
        "rx_hex": raw.hex(),
    }


class NetModbusExchangeStep(StepPlugin):
    action = "net.modbus_exchange"
    group = "网络与协议"
    label = "Modbus TCP 请求断言"
    description = "发送标准 Modbus TCP 请求（FC04/FC06/FC16，支持异常功能码），严格校验 MBAP、事务号、从站地址和响应语义。"
    color = "#0f766e"
    lane = "channel"
    params_schema = {
        "type": "object",
        "properties": {
            "host": {"type": "string", "title": "从站 IP（留空取默认资源）", "default": ""},
            "port": {"type": "integer", "title": "Modbus 端口", "default": 502},
            "source_ip": {"type": "string", "title": "绑定源网卡 IP", "default": ""},
            "unit_id": {"type": "integer", "title": "从站地址", "default": 1},
            "fc": {"type": "integer", "title": "功能码（如 3 / 4 / 6 / 16 / 99）", "default": 3},
            "address": {"type": "integer", "title": "起始地址（0-based）", "default": 0},
            "value_or_qty": {"type": "integer", "title": "兼容参数：数量（FC04）或写入值（FC06）", "default": 4},
            "quantity": {"type": "integer", "title": "寄存器数量（FC04/FC16）"},
            "registers": {"type": "array", "items": {"type": "integer"}, "title": "FC16 寄存器值数组"},
            "raw_pdu": {"type": "string", "title": "原始 PDU HEX（可选，用于异常测试）"},
            "transaction_id": {"type": "integer", "title": "事务号", "default": 1},
            "expect_values": {"type": "array", "items": {"type": "integer"}, "title": "FC03/FC04 期望寄存器值"},
            "expect_fc": {"type": "integer", "title": "期望返回功能码（异常如 0x83=131, 0xE3=227）"},
            "expect_exception": {"type": "integer", "title": "期望异常码（如 1=非法功能码, 2=非法地址）"},
            "wait_s": {"type": "number", "title": "超时(秒)", "default": 3.0},
        },
        "required": ["fc"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        host, src_ip = _conn_defaults(ctx, params)
        if not host:
            return StepResult(ok=False, passed=False, error="未指定 host 且默认资源无 host")
        port = int(params.get("port", 502))
        uid = int(params.get("unit_id", 1))
        fc = int(params["fc"])
        addr = int(params.get("address", 0))
        quantity = params.get("quantity")
        if quantity in (None, "") and fc in (3, 4):
            quantity = params.get("value_or_qty", 4)
        value = params.get("value_or_qty") if fc == 6 else None
        registers = params.get("registers")
        raw_pdu_text = str(params.get("raw_pdu") or "").strip()
        try:
            raw_pdu = bytes.fromhex(re.sub(r"[\\s:_-]+", "", raw_pdu_text)) if raw_pdu_text else None
            pdu = encode_modbus_request(
                fc,
                address=addr,
                quantity=None if quantity in (None, "") else int(quantity),
                value=None if value in (None, "") else int(value),
                registers=registers if isinstance(registers, (list, tuple)) else None,
                raw_pdu=raw_pdu,
            )
            tid = int(params.get("transaction_id", 1)) & 0xFFFF
            if not 0 <= uid <= 0xFF:
                raise ValueError(f"unit_id 超出范围: {uid}")
            frame = struct.pack(">HHHB", tid, 0, len(pdu) + 1, uid) + pdu
        except (ValueError, TypeError) as exc:
            return StepResult(ok=False, passed=False, error=f"Modbus 请求参数错误: {exc}")

        wait_s = float(params.get("wait_s", 3.0))
        t0 = time.perf_counter()
        s: socket.socket | None = None
        try:
            src = (src_ip, 0) if src_ip else None
            s = socket.create_connection((host, port), timeout=wait_s, source_address=src)
            s.settimeout(wait_s)
            s.sendall(frame)
            mbap = _recv_exact(s, 7)
            declared_len = struct.unpack(">H", mbap[4:6])[0]
            if declared_len < 2:
                raise ValueError(f"MBAP length 非法: {declared_len}")
            resp = mbap + _recv_exact(s, declared_len - 1)
        except Exception as exc:
            return StepResult(ok=False, passed=False, error=f"Modbus {host}:{port} 失败: {type(exc).__name__}: {exc}", duration_ms=(time.perf_counter() - t0) * 1000.0, meta={"tx_hex": frame.hex()})
        finally:
            if s is not None:
                try:
                    s.close()
                except Exception:
                    pass

        dt = (time.perf_counter() - t0) * 1000.0
        parsed = decode_modbus_response(resp, transaction_id=tid, unit_id=uid, request_fc=fc)
        errs = list(parsed.get("errors", []))
        r_fc = parsed.get("fc")
        r_exc = parsed.get("exception")
        expected_fc = int(params["expect_fc"]) if params.get("expect_fc") not in (None, "") else fc
        if r_fc != expected_fc:
            errs.append(f"期望功能码 0x{expected_fc:02X}({expected_fc})，实际 {r_fc!r}")
        if params.get("expect_exception") not in (None, ""):
            expected_exc = int(params["expect_exception"])
            if r_exc != expected_exc:
                errs.append(f"期望异常码 {expected_exc}，实际 {r_exc!r}")
        elif r_exc is not None and expected_fc == fc:
            errs.append(f"设备返回未预期异常码 {r_exc}")
        if fc in (3, 4) and r_fc == fc and r_exc is None:
            expected_qty = int(quantity)
            if len(parsed.get("registers", [])) != expected_qty:
                errs.append(f"FC{fc:02d} 返回寄存器数量期望 {expected_qty}，实际 {len(parsed.get('registers', []))}")
            if params.get("expect_values") is not None:
                expected_values = [int(v) for v in (params.get("expect_values") or [])]
                if parsed.get("registers", []) != expected_values:
                    errs.append(f"寄存器值期望 {expected_values}，实际 {parsed.get('registers', [])}")
        if fc == 6 and r_fc == 6 and r_exc is None:
            expected_value = int(value)
            if parsed.get("echo_address") != addr or parsed.get("echo_value") != expected_value:
                errs.append(f"FC06 回显期望 address={addr}, value={expected_value}，实际 address={parsed.get('echo_address')}, value={parsed.get('echo_value')}")
        if fc == 16 and r_fc == 16 and r_exc is None:
            expected_qty = len(registers) if quantity in (None, "") else int(quantity)
            if parsed.get("echo_address") != addr or parsed.get("echo_quantity") != expected_qty:
                errs.append(f"FC16 回显期望 address={addr}, quantity={expected_qty}，实际 address={parsed.get('echo_address')}, quantity={parsed.get('echo_quantity')}")
        actual = f"fc=0x{r_fc:02X}" if isinstance(r_fc, int) else "(无功能码)"
        if r_exc is not None:
            actual += f" exception={r_exc}"
        elif parsed.get("registers"):
            actual += f" registers={parsed['registers']}"
        return StepResult(
            ok=True,
            passed=not errs,
            actual=actual,
            error="; ".join(errs),
            duration_ms=dt,
            output_var=parsed,
            metrics={"latency_ms": round(dt, 2), "rx_bytes": len(resp), "tx_bytes": len(frame)},
            measurements=[Metric(name="modbus_latency", value=round(dt, 2), unit="ms", passed=not errs)],
            meta={"tx_hex": frame.hex(), "rx_hex": resp.hex(), "transaction_id": tid, "unit_id": uid, "fc": fc},
        )


PACK_META = {
    "id": "net",
    "name": "网络与协议",
    "description": "TCP / UDP 原始报文收发、多通道监听与 Modbus 主从测试",
    "order": 30,
}


def register(registry: PluginRegistry) -> None:
    registry.register_step(NetTcpExchangeStep())
    registry.register_step(NetUdpExchangeStep())
    registry.register_step(NetModbusExchangeStep())
