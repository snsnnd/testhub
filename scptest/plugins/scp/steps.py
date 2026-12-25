# -*- coding: utf-8 -*-
"""
MS1000 / MS1020 / SCP 读码器完整插件（基于真机 192.168.124.200 实测协议）

包含：
  - ScpResource（支持 source_ip 双网卡绑定、async_logs 正确拉取、自动原值追踪、超时连接重置）
  - 12 个原子步骤插件：
      scp.discover / scp.connect_check / scp.get_param / scp.get_real_val / scp.get_attr_info
      scp.set_param / scp.restore_all / scp.trigger / scp.capture_image
      scp.save_config / scp.auto_focus / scp.reboot
  - ScpXmlImporter（完整支持 .zip 固件包与 .xml 工程文件）
"""
from __future__ import annotations

import ftplib
import io
import json
import re
import socket
import struct
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

from . import frame_codec, interfaces
from ...core.assertions import eval_condition
from ...core.contracts import (
    Attachment,
    ImporterPlugin,
    Metric,
    ResourcePlugin,
    StepPlugin,
    StepResult,
)
from ...core.registry import PluginRegistry
from .protocol import (
    MSG_GET_ATTR_INFO_REQ,
    MSG_GET_ATTR_INFO_RESP,
    MSG_GET_ATTR_REAL_REQ,
    MSG_GET_ATTR_REAL_RESP,
    SCPClient,
    resolve_param,
    write_png,
)

DISCOVER_PORT = 18067
DISCOVER_MAGIC = b"DPVM"


def discover_scp_devices(
    broadcast_ip: str = "192.168.124.255",
    source_ip: str = "",
    timeout_s: float = 1.2,
) -> list[dict[str, Any]]:
    """通过 UDP 18067 发送 4B 'DPVM' 广播发现局域网内全部 SCP 读码器。"""
    found: dict[str, dict[str, Any]] = {}
    us = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    us.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    us.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        us.bind((source_ip, 0) if source_ip else ("0.0.0.0", 0))
        us.settimeout(0.35)
        us.sendto(DISCOVER_MAGIC, (broadcast_ip, DISCOVER_PORT))
        deadline = time.time() + max(0.4, timeout_s)
        while time.time() < deadline:
            try:
                data, addr = us.recvfrom(4096)
            except ConnectionResetError:
                continue
            except socket.timeout:
                continue
            parts = data.split(b"\x00")
            model = parts[0].decode("gb18030", errors="replace").strip() if parts else ""
            chan_raw = parts[1].decode("gb18030", errors="replace").strip() if len(parts) > 1 else ""
            chan_parts = chan_raw.split(";")
            dev_ip = addr[0]
            found[dev_ip] = {
                "ip": dev_ip,
                "model": model,
                "data_proto": chan_parts[0] if len(chan_parts) > 0 else "",
                "dev_data_port": int(chan_parts[1]) if len(chan_parts) > 1 and chan_parts[1].isdigit() else 0,
                "host_ip": chan_parts[2] if len(chan_parts) > 2 else "",
                "host_port": int(chan_parts[3]) if len(chan_parts) > 3 and chan_parts[3].isdigit() else 0,
                "raw": chan_raw,
            }
    finally:
        us.close()
    return sorted(found.values(), key=lambda x: tuple(int(p) for p in x["ip"].split(".")) if x["ip"].count(".") == 3 else (999,))


def _pkt_meta(label: str, r: dict[str, Any]) -> dict[str, Any]:
    tx_hex = r.get("tx_hex", "")
    rx_hex = r.get("rx_hex", "")
    return {
        "label": label,
        "tx_hex": tx_hex,
        "rx_hex": rx_hex,
        "tx_decoded": frame_codec.decode_frame_hex(tx_hex)["summary"] if tx_hex else "",
        "rx_decoded": frame_codec.decode_frame_hex(rx_hex)["summary"] if rx_hex else "",
    }


def _remember_orig(res: "ScpResource", comp: str, attr: str) -> None:
    if res.client is None or (comp, attr) in res.orig_params:
        return
    pre = res.client.get_attr(comp, attr)
    if pre.get("ok"):
        res.orig_params[(comp, attr)] = str(pre.get("value", ""))


class ScpResource(ResourcePlugin):
    resource_type = "scp_reader"
    display_name = "MS1000 / MS1020 / SCP 读码器"
    description = "通过 TCP 18066 二进制协议 + TCP/UDP 数据通道控制的工业读码器"
    exclusive = True
    config_schema = {
        "type": "object",
        "properties": {
            "host": {"type": "string", "title": "设备 IP", "default": "192.168.124.200"},
            "port": {"type": "integer", "title": "控制端口", "default": 18066},
            "source_ip": {"type": "string", "title": "绑定本机网卡 IP（双网卡可选）", "default": ""},
            "timeout": {"type": "number", "title": "超时(秒)", "default": 4.0},
        },
    }

    def __init__(self) -> None:
        self.client: SCPClient | None = None
        self.orig_params: dict[tuple[str, str], str] = {}
        self.source_ip: str = ""
        self.host: str = ""
        self.port: int = 18066
        self.timeout: float = 4.0

    def connect(self, config: dict[str, Any]) -> None:
        self.host = str(config.get("host") or config.get("ip") or "192.168.124.88")
        self.port = int(config.get("port", 18066))
        self.timeout = float(config.get("timeout", 4.0))
        self.source_ip = str(config.get("source_ip") or "").strip()
        self.orig_params.clear()
        self.client = SCPClient(self.host, self.port, timeout=self.timeout, source_ip=self.source_ip)
        self.client.__enter__()

    def disconnect(self) -> None:
        if self.client is not None:
            self.client.__exit__(None, None, None)
            self.client = None

    def reset_on_timeout(self) -> None:
        self.disconnect()

    def ensure_connected(self) -> None:
        alive = False
        if self.client is not None:
            try:
                alive = bool(self.health_check())
            except Exception:
                alive = False
        if not alive:
            try:
                if self.client is not None:
                    self.client.close()
            except Exception:
                pass
            self.client = SCPClient(self.host, self.port, timeout=self.timeout, source_ip=self.source_ip)
            self.client.__enter__()

    def identity(self) -> dict[str, Any]:
        if self.client is None:
            return {"resource_type": self.resource_type}
        return {"resource_type": self.resource_type, **self.client.read_identity()}

    def snapshot(self) -> dict[str, Any]:
        if self.client is None:
            return {}
        self.ensure_connected()
        return self.client.snapshot_params() if self.client else {}

    def restore(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        """按运行前快照回滚漂移参数（跳过只读/动态结果/脉冲命令项），确保外置脚本异常后也能兜底还原。"""
        if self.client is None:
            return {"restored": 0, "failed": ["设备未连接"], "skipped": []}
        self.ensure_connected()
        skip_suffixes = (
            "处理时间_us",
            "读码成功输出信息",
            "读码失败输出信息",
            "解码结果长度",
            "解码数据",
            "解码数据长度",
            "解码结果",
            "接收指令",
            "输出结果1",
            "接收数据",
            "设备号",
            "当前固件版本号",
            "保存配置参数",
            "一键重启",
            "确认修改IP",
            "清除历史图像文件",
            "命令触发读码",
            "命令停止读码",
            "采样并训练",
            "第二码制采样并训练",
            "参数复位",
            "第二码制参数复位",
            "保存参数",
            "第二码制保存参数",
            "自动调焦开启",
            "向上微调",
            "向下微调",
            "校准电机",
            "发送数据",
        )
        cur = self.client.snapshot_params()
        restored = 0
        failed: list[str] = []
        skipped: list[str] = []
        for key, orig_v in sorted((snapshot or {}).items()):
            if cur.get(key) == orig_v:
                continue
            if any(key.endswith(sf) for sf in skip_suffixes):
                skipped.append(key)
                continue
            try:
                comp, attr = resolve_param(key, None)
            except Exception:
                skipped.append(key)
                continue
            r = self.client.set_attr(comp, attr, str(orig_v))
            rb = self.client.get_attr(comp, attr) if r.get("ok") else {"ok": False, "value": None}
            if r.get("ok") and rb.get("ok") and str(rb.get("value", "")) == str(orig_v):
                restored += 1
            else:
                failed.append(f"{key} (期望 {orig_v!r}, 实际 {rb.get('value')!r})")
        return {"restored": restored, "failed": failed, "skipped": skipped}

    def health_check(self) -> bool:
        if self.client is None:
            return False
        return bool(self.client.get_attr("C语言脚本组件-1", "设备型号").get("ok"))

    def drain_logs(self) -> list[str]:
        if self.client is None:
            return []
        logs = list(self.client.async_logs)
        self.client.async_logs.clear()
        return logs


class ScpDiscoverStep(StepPlugin):
    action = "scp.discover"
    group = "SCP 读码器"
    label = "自动发现设备"
    description = "通过 UDP 18067 广播 DPVM 发现局域网设备"
    color = "#0284c7"
    lane = "channel"
    required_resource = None
    params_schema = {
        "type": "object",
        "properties": {
            "broadcast_ip": {"type": "string", "title": "广播地址", "default": "192.168.124.255"},
            "source_ip": {"type": "string", "title": "绑定本机网卡 IP", "default": ""},
            "timeout_s": {"type": "number", "title": "等待秒数", "default": 1.2},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.perf_counter()
        devs = discover_scp_devices(
            broadcast_ip=str(params.get("broadcast_ip") or "192.168.124.255"),
            source_ip=str(params.get("source_ip") or ""),
            timeout_s=float(params.get("timeout_s", 1.2)),
        )
        return StepResult(
            ok=True,
            passed=True,
            actual=devs,
            output_var=devs[0]["ip"] if devs else "",
            duration_ms=(time.perf_counter() - t0) * 1000,
            metrics={"device_count": len(devs)},
        )


class ScpConnectCheckStep(StepPlugin):
    action = "scp.connect_check"
    group = "SCP 读码器"
    label = "连接自检"
    color = "#2563eb"
    lane = "device"
    required_resource = "scp_reader"

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        res: ScpResource = ctx.get_resource(params.get("resource"))
        res.ensure_connected()
        r1 = res.client.get_attr("C语言脚本组件-1", "设备号")
        r2 = res.client.get_attr("C语言脚本组件-1", "当前固件版本号")
        r3 = res.client.get_attr("C语言脚本组件-1", "设备型号")
        ok = bool(r1.get("ok") and r2.get("ok"))
        summary = f"{r3.get('value', '')} / {r2.get('value', '')} · {r1.get('value', '')}"
        return StepResult(
            ok=ok,
            passed=ok,
            actual=summary,
            error="" if ok else (r1.get("error") or r2.get("error") or "连接自检失败"),
            output_var=summary,
            meta={"packets": [_pkt_meta("读设备号", r1), _pkt_meta("读固件版本", r2)]},
        )


class ScpGetParamStep(StepPlugin):
    action = "scp.get_param"
    group = "SCP 读码器"
    label = "读取参数"
    color = "#0d9488"
    lane = "device"
    required_resource = "scp_reader"
    params_schema = {
        "type": "object",
        "properties": {
            "target": {"type": "string", "title": "参数别名或组件.属性"},
        },
        "required": ["target"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        res: ScpResource = ctx.get_resource(params.get("resource"))
        comp, attr = resolve_param(str(params.get("target") or ""), ctx.interface_items or None)
        r = res.client.get_attr(comp, attr)
        ok = bool(r.get("ok"))
        val = r.get("value", "") if ok else r.get("error", "")
        return StepResult(
            ok=ok,
            passed=ok,
            actual=val,
            error="" if ok else str(val),
            output_var=val if ok else None,
            duration_ms=float(r.get("duration_ms", 0.0)),
            meta={"img_size": r.get("img_size", ""), **_pkt_meta("读取参数", r)},
        )


class ScpGetRealValStep(StepPlugin):
    action = "scp.get_real_val"
    group = "SCP 读码器"
    label = "读取真实值"
    description = "0x0005 GetAttrRealVal（如枚举返回内部索引 '1'）"
    color = "#0d9488"
    lane = "device"
    required_resource = "scp_reader"
    params_schema = {
        "type": "object",
        "properties": {
            "target": {"type": "string", "title": "参数别名或组件.属性"},
        },
        "required": ["target"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        res: ScpResource = ctx.get_resource(params.get("resource"))
        comp, attr = resolve_param(str(params.get("target") or ""), ctx.interface_items or None)
        pl = comp.encode("gb18030") + b"\x00" + attr.encode("gb18030") + b"\x00"
        r = res.client._request(MSG_GET_ATTR_REAL_REQ, MSG_GET_ATTR_REAL_RESP, pl)
        body = r.pop("body")
        if len(body) >= 16 and r.get("ver") != 0:
            val = body[16:].split(b"\x00", 1)[0].decode("gb18030", errors="replace").strip()
            return StepResult(ok=True, passed=True, actual=val, output_var=val, duration_ms=float(r.get("duration_ms", 0.0)), meta=_pkt_meta("读真实值", r))
        return StepResult(ok=False, passed=False, actual="", error=f"读取失败 (ver={r.get('ver')})", meta=_pkt_meta("读真实值", r))


class ScpGetAttrInfoStep(StepPlugin):
    action = "scp.get_attr_info"
    group = "SCP 读码器"
    label = "读取属性元信息"
    description = "0x0003 GetAttrInfo（类型、说明、枚举列表）"
    color = "#0d9488"
    lane = "device"
    required_resource = "scp_reader"
    params_schema = {
        "type": "object",
        "properties": {
            "target": {"type": "string", "title": "参数别名或组件.属性"},
        },
        "required": ["target"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        res: ScpResource = ctx.get_resource(params.get("resource"))
        comp, attr = resolve_param(str(params.get("target") or ""), ctx.interface_items or None)
        pl = comp.encode("gb18030") + b"\x00" + attr.encode("gb18030") + b"\x00"
        r = res.client._request(MSG_GET_ATTR_INFO_REQ, MSG_GET_ATTR_INFO_RESP, pl)
        body = r.pop("body")
        if len(body) >= 16 and r.get("ver") != 0:
            strs = [p.decode("gb18030", errors="replace") for p in body[16:].split(b"\x00") if p]
            info = {"hdr_u16": list(struct.unpack("<8H", body[:16])), "strings": strs}
            return StepResult(ok=True, passed=True, actual=info, output_var=strs, meta=_pkt_meta("读元信息", r))
        return StepResult(ok=False, passed=False, actual="", error=f"读取元信息失败 (ver={r.get('ver')})", meta=_pkt_meta("读元信息", r))


class ScpSetParamStep(StepPlugin):
    action = "scp.set_param"
    group = "SCP 读码器"
    label = "写入参数"
    description = "0x0007 SetAttributeVal（自动记录首次原值供 scp.restore_all 还原；前后缀请传十六进制；真机非法值也可能回 ACK，需结合回读判定）"
    color = "#0f766e"
    lane = "device"
    required_resource = "scp_reader"
    params_schema = {
        "type": "object",
        "properties": {
            "target": {"type": "string", "title": "参数别名或组件.属性"},
            "value": {"type": "string", "title": "写入值"},
            "expect_reject": {"type": "boolean", "title": "期望设备拒绝（脏数据测试：以回读未变化为拒绝依据）", "default": False},
            "verify": {"type": "boolean", "title": "写后回读校验值等于写入值", "default": False},
        },
        "required": ["target", "value"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        res: ScpResource = ctx.get_resource(params.get("resource"))
        comp, attr = resolve_param(str(params.get("target") or ""), ctx.interface_items or None)
        _remember_orig(res, comp, attr)
        val = str(params.get("value", ""))
        expect_reject = bool(params.get("expect_reject", False))
        verify = bool(params.get("verify", False)) or expect_reject
        before_val: str | None = None
        if expect_reject:
            pre = res.client.get_attr(comp, attr)
            if pre.get("ok"):
                before_val = str(pre.get("value", ""))
        log_before = len(res.client.async_logs)
        r = res.client.set_attr(comp, attr, val)
        ack_ok = bool(r.get("ok"))
        readback: dict[str, Any] | None = None
        if verify:
            readback = res.client.get_attr(comp, attr)
        rb_val = str(readback.get("value", "")) if (readback and readback.get("ok")) else None
        new_logs = res.client.async_logs[log_before:]
        error_logs = [
            ln for ln in new_logs
            if any(k in ln for k in ("不在枚举", "找不到", "失败", "越界", "非法", "错误", "无法写入"))
            and (attr in ln or comp in ln or "范围" in ln)
        ]
        if expect_reject:
            # 严格判定：写入后回读必须严格等于写入前原值 before_val（防止脏值被接受或被静默改成 0）
            if rb_val is not None and before_val is not None:
                rejected = rb_val == before_val
            else:
                rejected = (not ack_ok) or bool(error_logs)
            passed = rejected
            actual = f"ack={ack_ok} before={before_val!r} readback={rb_val!r}" + (f" log={error_logs[-1]}" if error_logs else "")
            if passed:
                err = ""
            elif rb_val == val:
                err = f"期望拒绝但脏值被设备接受并写入: {val!r} (before={before_val!r}, readback={rb_val!r})"
            else:
                err = f"期望拒绝并保持原值 {before_val!r}，但被改写为 {rb_val!r} (输入={val!r})"
            return StepResult(
                ok=True,
                passed=passed,
                actual=actual,
                error=err,
                duration_ms=float(r.get("duration_ms", 0.0)),
                meta={"ack_ok": ack_ok, "before": before_val, "readback": rb_val, "async_logs": new_logs, **_pkt_meta("写入脏值", r)},
            )
        if ack_ok and verify and rb_val != val:
            ok = False
            passed = False
            err = f"写入 ACK 成功但回读不一致: 期望 {val!r}，实际 {rb_val!r}"
            actual = f"ack={ack_ok} readback={rb_val!r}"
        else:
            ok = ack_ok
            passed = ack_ok
            err = "" if ack_ok else str(r.get("error", "写入失败"))
            actual = f"ack={ack_ok} readback={rb_val!r}" if verify else r.get("value", r.get("error", ""))
        return StepResult(
            ok=ok,
            passed=passed,
            actual=actual,
            error=err,
            duration_ms=float(r.get("duration_ms", 0.0)),
            meta={"ack_ok": ack_ok, "readback": rb_val, "async_logs": new_logs, **_pkt_meta("写入参数", r)},
        )


class ScpRestoreAllStep(StepPlugin):
    action = "scp.restore_all"
    group = "SCP 读码器"
    label = "自动还原参数"
    description = "一键将本轮 scp.set_param 修改过的全部参数恢复至运行前原值"
    color = "#059669"
    lane = "device"
    required_resource = "scp_reader"

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        res: ScpResource = ctx.get_resource(params.get("resource"))
        restored, failed = 0, []
        for (comp, attr), orig_v in list(res.orig_params.items()):
            r = res.client.set_attr(comp, attr, orig_v)
            rb = res.client.get_attr(comp, attr) if r.get("ok") else {"ok": False, "value": None}
            if r.get("ok") and rb.get("ok") and str(rb.get("value", "")) == orig_v:
                restored += 1
            else:
                failed.append(f"{comp}.{attr} (期望 {orig_v!r}, 实际 {rb.get('value')!r})")
        res.orig_params.clear()
        ok = not failed
        return StepResult(
            ok=ok,
            passed=ok,
            actual=f"已还原并回读校验 {restored} 项" if ok else f"还原失败: {', '.join(failed)}",
            error="" if ok else f"还原失败: {', '.join(failed)}",
            metrics={"restored_count": restored},
        )


class ScpTriggerStep(StepPlugin):
    action = "scp.trigger"
    group = "SCP 读码器"
    label = "触发读码"
    description = "真机走 TCP 数据口（默认 30002 发 16540D），失败回退 18066 命令触发"
    color = "#1d4ed8"
    lane = "channel"
    required_resource = "scp_reader"
    params_schema = {
        "type": "object",
        "properties": {
            "wait_s": {"type": "number", "title": "等待读码响应超时(秒)", "default": 2.2},
            "expected": {"title": "期望输出（可选，支持 {{var}}）"},
            "expect_op": {"type": "string", "title": "断言符", "default": "eq", "enum": ["eq", "neq", "contains", "not_contains", "regex", "not_empty", "empty"]},
            "max_latency_ms": {"type": "number", "title": "最大允许解码耗时(ms，可选)"},
            "latency_var": {"type": "string", "title": "解码耗时写入变量名（可选）", "default": ""},
            "data_port": {"type": "integer", "title": "指定 TCP 数据端口（可选，默认读 s10）"},
            "tx_hex": {"type": "string", "title": "指定触发指令 Hex（可选，默认读 s8）"},
            "allow_fallback": {"type": "boolean", "title": "TCP 数据口失败时允许回退 18066（严格测试请设 false）", "default": True},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        res: ScpResource = ctx.get_resource(params.get("resource"))
        wait_s = float(params.get("wait_s", 2.2))
        expect_op = str(params.get("expect_op") or "eq")
        expected = params.get("expected", "")
        check_expected = (params.get("expected") is not None and str(expected) != "") or expect_op in ("not_empty", "empty")
        limit_val: float | None = None
        if params.get("max_latency_ms") not in (None, ""):
            try:
                limit_val = float(params.get("max_latency_ms"))
            except (TypeError, ValueError):
                limit_val = None
        latency_var = str(params.get("latency_var") or "").strip()
        allow_fallback = bool(params.get("allow_fallback", True))
        t0 = time.perf_counter()

        # 真机：优先走 TCP 数据通道（可显式覆写 data_port & tx_hex，否则读取 s10 & s8）
        data_port = int(params["data_port"]) if params.get("data_port") not in (None, "") else 30002
        trig_hex = str(params.get("tx_hex") or "").strip() or "16540D"
        if params.get("data_port") in (None, ""):
            try:
                rp = res.client.get_attr(*resolve_param("s10.服务端口号", ctx.interface_items or None))
                if rp.get("ok") and str(rp.get("value", "")).isdigit():
                    data_port = int(rp["value"])
            except Exception:
                pass
        if not params.get("tx_hex"):
            try:
                rc = res.client.get_attr(*resolve_param("s8.触发读码命令", ctx.interface_items or None))
                if rc.get("ok") and re.fullmatch(r"[0-9A-Fa-f]+", str(rc.get("value", ""))):
                    trig_hex = str(rc["value"])
            except Exception:
                pass

        try:
            src = (res.source_ip, 0) if res.source_ip else None
            tx_b = bytes.fromhex(trig_hex)
            ds = socket.create_connection((res.client.host, data_port), timeout=3.0, source_address=src)
            ds.settimeout(wait_s)
            ds.sendall(tx_b)
            chunks = []
            try:
                while True:
                    ch = ds.recv(4096)
                    if not ch:
                        break
                    chunks.append(ch)
                    if ch.endswith(b"\r") or len(chunks) >= 6:
                        break
            except socket.timeout:
                pass
            ds.close()
            raw_b = b"".join(chunks)
            val = raw_b.decode("gb18030", errors="replace").rstrip("\r\n")
            dt = (time.perf_counter() - t0) * 1000.0
            ok = len(raw_b) > 0
            err = "" if ok else "TCP 数据通道未收到返回"
            if ok and check_expected:
                c_ok, c_err = eval_condition(expect_op, expected, val, ok=True)
                if not c_ok:
                    ok = False
                    err = c_err
            if ok and params.get("max_latency_ms") not in (None, "") and limit_val is None:
                ok = False
                err = f"max_latency_ms 非法: {params.get('max_latency_ms')!r}"
            if ok and limit_val is not None and dt > limit_val:
                ok = False
                err = f"解码耗时 {dt:.1f}ms 超过阈值 {limit_val}ms"
            if latency_var:
                ctx.vars[latency_var] = round(dt, 2)
            return StepResult(
                ok=ok,
                passed=ok,
                actual=val,
                error=err,
                duration_ms=dt,
                output_var=val,
                metrics={"decode_latency_ms": round(dt, 2), "response_bytes": len(raw_b)},
                measurements=[Metric(name="decode_latency", value=round(dt, 2), unit="ms", passed=ok, limit_max=limit_val)],
                meta={"channel": f"TCP:{data_port}", "tx_hex": tx_b.hex(), "rx_hex": raw_b.hex()},
            )
        except Exception as exc:
            if not allow_fallback:
                dt = (time.perf_counter() - t0) * 1000.0
                if latency_var:
                    ctx.vars[latency_var] = round(dt, 2)
                return StepResult(
                    ok=False,
                    passed=False,
                    actual="",
                    error=f"TCP:{data_port} 触发失败（已禁用回退）: {type(exc).__name__}: {exc}",
                    duration_ms=dt,
                    meta={"channel": f"TCP:{data_port}", "fallback_disabled": True},
                )
            r = res.client.set_attr("C语言脚本组件-1", "命令触发读码", "true")
            ro = res.client.get_attr(*resolve_param("s6.读码成功输出信息", ctx.interface_items or None))
            val = str(ro.get("value", "")).rstrip("\r\n")
            dt = (time.perf_counter() - t0) * 1000.0
            ok = bool(r.get("ok"))
            err = "" if ok else str(r.get("error", "触发失败"))
            if ok and check_expected:
                c_ok, c_err = eval_condition(expect_op, expected, val, ok=True)
                if not c_ok:
                    ok = False
                    err = c_err
            if ok and params.get("max_latency_ms") not in (None, "") and limit_val is None:
                ok = False
                err = f"max_latency_ms 非法: {params.get('max_latency_ms')!r}"
            if ok and limit_val is not None and dt > limit_val:
                ok = False
                err = f"解码耗时 {dt:.1f}ms 超过阈值 {limit_val}ms"
            if latency_var:
                ctx.vars[latency_var] = round(dt, 2)
            return StepResult(
                ok=ok,
                passed=ok,
                actual=val,
                error=err,
                duration_ms=dt,
                output_var=val,
                metrics={"decode_latency_ms": round(dt, 2), "response_bytes": len(val.encode("gb18030"))},
                measurements=[Metric(name="decode_latency", value=round(dt, 2), unit="ms", passed=ok, limit_max=limit_val)],
                meta={"channel": "TCP:18066-fallback", **_pkt_meta("触发读码", r)},
            )


class ScpCaptureImageStep(StepPlugin):
    action = "scp.capture_image"
    group = "SCP 读码器"
    label = "抓取现场图像"
    description = "0x000E (sub_cmd=0x0130) 拉取无损原图并以 PNG 附件落盘"
    color = "#0891b2"
    lane = "channel"
    required_resource = "scp_reader"
    params_schema = {
        "type": "object",
        "properties": {
            "inspector": {"type": "string", "title": "检测器组件名", "default": "图像检测器-4"},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        res: ScpResource = ctx.get_resource(params.get("resource"))
        insp = str(params.get("inspector") or "图像检测器-4")
        t0 = time.perf_counter()

        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
            tmp_path = Path(tf.name)
        try:
            r = res.client.capture_image(insp, save_path=tmp_path)
            if not r.get("ok"):
                return StepResult(ok=False, passed=False, actual="", error=str(r.get("error", "抓图失败")), duration_ms=float(r.get("duration_ms", 0.0)))
            png_bytes = tmp_path.read_bytes()
            return StepResult(
                ok=True,
                passed=True,
                actual=f"{r['width']}×{r['height']} ({len(png_bytes)} B PNG)",
                duration_ms=float(r.get("duration_ms", 0.0)),
                output_var=f"{r['width']}x{r['height']}",
                attachments=[Attachment(name="frame.png", content_type="image/png", content=png_bytes)],
                metrics={"img_width": r["width"], "img_height": r["height"], "img_png_bytes": len(png_bytes)},
                measurements=[Metric(name="capture_latency", value=round(float(r.get("duration_ms", 0.0)), 2), unit="ms")],
            )
        finally:
            tmp_path.unlink(missing_ok=True)


class ScpSaveConfigStep(StepPlugin):
    action = "scp.save_config"
    group = "SCP 读码器"
    label = "保存配置到Flash"
    color = "#4f46e5"
    lane = "device"
    required_resource = "scp_reader"

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        res: ScpResource = ctx.get_resource(params.get("resource"))
        r = res.client.set_attr("C语言脚本组件-1", "保存配置参数", "true")
        ok = bool(r.get("ok"))
        return StepResult(ok=ok, passed=ok, actual="已保存" if ok else r.get("error", ""), error="" if ok else str(r.get("error", "")), meta=_pkt_meta("保存配置", r))


class ScpAutoFocusStep(StepPlugin):
    action = "scp.auto_focus"
    group = "SCP 读码器"
    label = "自动调焦"
    color = "#6366f1"
    lane = "device"
    required_resource = "scp_reader"

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        res: ScpResource = ctx.get_resource(params.get("resource"))
        r = res.client.set_attr("C语言脚本组件-85", "自动调焦开启", "true")
        ok = bool(r.get("ok"))
        return StepResult(ok=ok, passed=ok, actual="已启动自动调焦" if ok else r.get("error", ""), error="" if ok else str(r.get("error", "")), meta=_pkt_meta("自动调焦", r))


class ScpRebootStep(StepPlugin):
    action = "scp.reboot"
    group = "SCP 读码器"
    label = "一键重启"
    description = "真机写 C语言脚本组件-110.一键重启=true（需显式 confirm=true 防误触）"
    color = "#d97706"
    lane = "device"
    required_resource = "scp_reader"
    params_schema = {
        "type": "object",
        "properties": {
            "confirm": {"type": "boolean", "title": "确认重启", "default": False},
            "wait_reconnect_s": {"type": "number", "title": "等待设备重启重连超时(秒)", "default": 25},
            "poll_s": {"type": "number", "title": "重连轮询间隔(秒)", "default": 1.0},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        res: ScpResource = ctx.get_resource(params.get("resource"))
        if not bool(params.get("confirm", False)):
            return StepResult(ok=False, passed=False, actual="", error="真机一键重启需显式设置 confirm=true")
        try:
            res.client.set_attr("C语言脚本组件-110", "一键重启", "true")
        except (ConnectionError, OSError, TimeoutError):
            pass
        try:
            res.client.close()
        except Exception:
            pass
        wait_s = float(params.get("wait_reconnect_s", 25))
        poll_s = max(0.2, float(params.get("poll_s", 1.0)))
        time.sleep(min(1.5, max(0.2, wait_s / 4)))
        t0 = time.perf_counter()
        deadline = time.time() + wait_s
        connected = False
        last_err = ""
        while time.time() < deadline:
            if ctx.cancel_token.cancelled:
                return StepResult(ok=False, passed=False, actual="已下发重启，等待重连被取消", error="cancelled")
            try:
                c = SCPClient(res.host, res.port, timeout=min(2.0, max(0.5, res.timeout)), source_ip=res.source_ip)
                c.connect()
                ident = c.get_attr("C语言脚本组件-1", "设备型号")
                if ident.get("ok"):
                    res.client = c
                    connected = True
                    dt = (time.perf_counter() - t0) * 1000.0
                    return StepResult(
                        ok=True,
                        passed=True,
                        actual=f"设备已重启并重连 ({ident.get('value', '')})，等待 {dt/1000:.1f}s",
                        duration_ms=dt,
                        metrics={"reconnect_ms": round(dt, 2)},
                    )
                c.close()
            except Exception as exc:
                last_err = str(exc)
            time.sleep(poll_s)
        return StepResult(
            ok=False,
            passed=False,
            actual="",
            error=f"下发重启后 {wait_s}s 内未能重连设备: {last_err}",
            duration_ms=(time.perf_counter() - t0) * 1000.0,
        )


class ScpComponentTreeStep(StepPlugin):
    action = "scp.component_tree"
    group = "SCP 读码器"
    label = "读取组件树 (0x0001)"
    description = "GetComponentTree：校验返回非空组件树，记录字节数"
    color = "#0284c7"
    lane = "device"
    required_resource = "scp_reader"

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        res: ScpResource = ctx.get_resource(params.get("resource"))
        r = res.client.get_component_tree()
        ok = bool(r.get("ok"))
        actual = f"{r.get('body_len', 0)} B" if ok else f"空应答 (ver={r.get('ver')}, len={r.get('body_len', 0)})"
        return StepResult(
            ok=ok,
            passed=ok,
            actual=actual,
            error="" if ok else "组件树应答为空",
            duration_ms=float(r.get("duration_ms", 0.0)),
            output_var=r.get("body_len", 0),
            metrics={"tree_bytes": r.get("body_len", 0)},
            meta=_pkt_meta("拉取组件树", r),
        )


class ScpComponentAttrsStep(StepPlugin):
    action = "scp.component_attrs"
    group = "SCP 读码器"
    label = "读取组件属性定义 (0x0002)"
    color = "#0d9488"
    lane = "device"
    required_resource = "scp_reader"
    params_schema = {
        "type": "object",
        "properties": {
            "component": {"type": "string", "title": "组件名", "default": "C语言脚本组件-1"},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        res: ScpResource = ctx.get_resource(params.get("resource"))
        comp = str(params.get("component") or "C语言脚本组件-1")
        r = res.client.get_component_attrs(comp)
        strings = r.get("strings") or []
        ok = bool(r.get("ok")) and len(strings) > 0
        return StepResult(
            ok=ok,
            passed=ok,
            actual=f"{len(strings)} 项: {', '.join(strings[:6])}",
            error="" if ok else f"组件 {comp} 属性定义为空",
            duration_ms=float(r.get("duration_ms", 0.0)),
            output_var=strings,
            metrics={"attr_def_count": len(strings)},
            meta=_pkt_meta("读组件属性定义", r),
        )


class ScpAttrLinkStep(StepPlugin):
    action = "scp.attr_link"
    group = "SCP 读码器"
    label = "读取属性链接 (0x0006)"
    color = "#0d9488"
    lane = "device"
    required_resource = "scp_reader"
    params_schema = {
        "type": "object",
        "properties": {
            "target": {"type": "string", "title": "参数别名或组件.属性"},
        },
        "required": ["target"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        res: ScpResource = ctx.get_resource(params.get("resource"))
        comp, attr = resolve_param(str(params.get("target") or ""), ctx.interface_items or None)
        r = res.client.get_attr_link(comp, attr)
        val = str(r.get("value", ""))
        return StepResult(
            ok=True,
            passed=True,
            actual=val or f"(无链接, body_len={r.get('body_len', 0)})",
            duration_ms=float(r.get("duration_ms", 0.0)),
            output_var=val,
            meta=_pkt_meta("读属性链接", r),
        )


class ScpInspectorLookupStep(StepPlugin):
    action = "scp.inspector_lookup"
    group = "SCP 读码器"
    label = "按图像对象查检测器 (0x000A)"
    color = "#0284c7"
    lane = "device"
    required_resource = "scp_reader"
    params_schema = {
        "type": "object",
        "properties": {
            "obj": {"type": "string", "title": "图像对象组件名", "default": "二维码识别工具-94"},
        },
        "required": ["obj"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        res: ScpResource = ctx.get_resource(params.get("resource"))
        r = res.client.get_inspector_by_image_obj(str(params.get("obj") or "二维码识别工具-94"))
        ok = bool(r.get("ok"))
        return StepResult(
            ok=ok,
            passed=ok,
            actual=str(r.get("value", "")),
            error="" if ok else "未返回检测器组件名",
            duration_ms=float(r.get("duration_ms", 0.0)),
            output_var=r.get("value", ""),
            meta=_pkt_meta("查所属检测器", r),
        )


class ScpSlotInfoStep(StepPlugin):
    action = "scp.slot_info"
    group = "SCP 读码器"
    label = "读取组件槽位信息 (0x000D)"
    color = "#0d9488"
    lane = "device"
    required_resource = "scp_reader"
    params_schema = {
        "type": "object",
        "properties": {
            "component": {"type": "string", "title": "组件名", "default": "图像检测器-4"},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        res: ScpResource = ctx.get_resource(params.get("resource"))
        comp = str(params.get("component") or "图像检测器-4")
        r = res.client.get_slot_info(comp)
        return StepResult(
            ok=True,
            passed=True,
            actual=str(r.get("value", "")) or "(空)",
            duration_ms=float(r.get("duration_ms", 0.0)),
            output_var=r.get("value", ""),
            meta=_pkt_meta("读槽位信息", r),
        )


class ScpListFilesStep(StepPlugin):
    action = "scp.list_files"
    group = "SCP 读码器"
    label = "列出设备目录文件 (0x000E/0x0CC)"
    color = "#0284c7"
    lane = "device"
    required_resource = "scp_reader"
    params_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "title": "设备目录路径", "default": "/home/ou/bin_arm7/log"},
        },
        "required": ["path"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        res: ScpResource = ctx.get_resource(params.get("resource"))
        path = str(params.get("path") or "/home/ou/bin_arm7/log")
        r = res.client.list_device_files(path)
        files = r.get("files") or []
        ok = bool(r.get("ok"))
        return StepResult(
            ok=ok,
            passed=ok,
            actual=f"{len(files)} 项: {', '.join(files[:8])}",
            error="" if ok else "列目录失败",
            duration_ms=float(r.get("duration_ms", 0.0)),
            output_var=files,
            metrics={"file_count": len(files)},
            meta=_pkt_meta("列设备文件", r),
        )


class ScpFtpProbeStep(StepPlugin):
    action = "scp.ftp_probe"
    group = "SCP 读码器"
    label = "FTP 升级目录探测"
    description = "只读探测 FTP 21 登录与升级目录可见性，用于升级通道可用性检查"
    color = "#6366f1"
    lane = "device"
    params_schema = {
        "type": "object",
        "properties": {
            "host": {"type": "string", "title": "设备 IP（留空取 scp_reader 资源 host）", "default": ""},
            "port": {"type": "integer", "title": "FTP 端口", "default": 21},
            "username": {"type": "string", "title": "FTP 用户名"},
            "password": {"type": "string", "title": "FTP 密码"},
            "path": {"type": "string", "title": "探测目录", "default": "/home/ou/update"},
            "timeout": {"type": "number", "title": "超时(秒)", "default": 5},
        },
        "required": ["username", "password"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        host = str(params.get("host") or "").strip()
        if not host:
            try:
                r0 = ctx.get_resource(params.get("resource"))
                host = getattr(r0, "host", "")
            except Exception:
                host = ""
        if not host:
            return StepResult(ok=False, passed=False, error="未指定 host 且资源无 host")
        port = int(params.get("port", 21))
        path = str(params.get("path") or "/home/ou/update")
        t0 = time.perf_counter()
        ftp = ftplib.FTP()
        try:
            ftp.connect(host, port, timeout=float(params.get("timeout", 5)))
            ftp.login(str(params.get("username") or ""), str(params.get("password") or ""))
            ftp.set_pasv(True)
            files = ftp.nlst(path)
            dt = (time.perf_counter() - t0) * 1000.0
            return StepResult(
                ok=True,
                passed=True,
                actual=f"{path}: {len(files)} 项 {files[:8]}",
                duration_ms=dt,
                output_var=files,
                metrics={"ftp_files": len(files)},
            )
        except Exception as exc:
            return StepResult(
                ok=False,
                passed=False,
                error=f"FTP 探测失败: {type(exc).__name__}: {exc}",
                duration_ms=(time.perf_counter() - t0) * 1000.0,
            )
        finally:
            try:
                ftp.quit()
            except Exception:
                try:
                    ftp.close()
                except Exception:
                    pass


class ScpXmlImporter(ImporterPlugin):
    importer_id = "scp_xml_zip"
    display_name = "MS1000/SCP 固件包或工程 XML"
    extensions = [".zip", ".xml"]

    def can_import(self, filename: str, raw: bytes) -> bool:
        lower = filename.lower()
        return lower.endswith(".zip") or (lower.endswith(".xml") and b"<Component" in raw[:4096])

    def parse(self, filename: str, raw: bytes, **options: Any) -> list[dict[str, Any]]:
        ui_only = bool(options.get("ui_only", True))
        lower = filename.lower()
        if lower.endswith(".zip"):
            with zipfile.ZipFile(io.BytesIO(raw), "r") as z:
                target = next((n for n in z.namelist() if n.endswith("MS1000V01.xml")), None)
                if not target:
                    target = next((n for n in z.namelist() if n.endswith(".xml") and "Project/" in n), None)
                if not target:
                    raise ValueError("ZIP 包内未找到工程 XML（如 Project/MS1000V01.xml）")
                xml_text = interfaces._decode_bytes(z.read(target))
            return interfaces.parse_project_xml(xml_text, ui_only=ui_only)
        if lower.endswith(".xml"):
            return interfaces.parse_project_xml(interfaces._decode_bytes(raw), ui_only=ui_only)
        return []


def register(registry: PluginRegistry) -> None:
    registry.register_resource(ScpResource)
    registry.register_step(ScpDiscoverStep())
    registry.register_step(ScpConnectCheckStep())
    registry.register_step(ScpGetParamStep())
    registry.register_step(ScpGetRealValStep())
    registry.register_step(ScpGetAttrInfoStep())
    registry.register_step(ScpSetParamStep())
    registry.register_step(ScpRestoreAllStep())
    registry.register_step(ScpTriggerStep())
    registry.register_step(ScpCaptureImageStep())
    registry.register_step(ScpSaveConfigStep())
    registry.register_step(ScpAutoFocusStep())
    registry.register_step(ScpRebootStep())
    registry.register_step(ScpComponentTreeStep())
    registry.register_step(ScpComponentAttrsStep())
    registry.register_step(ScpAttrLinkStep())
    registry.register_step(ScpInspectorLookupStep())
    registry.register_step(ScpSlotInfoStep())
    registry.register_step(ScpListFilesStep())
    registry.register_step(ScpFtpProbeStep())
    registry.register_importer(ScpXmlImporter())
