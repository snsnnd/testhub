# -*- coding: utf-8 -*-
"""
MS1000 / MS1020 / SCP 读码器完整插件（基于真机 192.168.124.200 实测协议）

包含：
  - ScpResource / MockScpResource（支持 source_ip 双网卡绑定、async_logs 正确拉取、自动原值追踪）
  - 13 个原子步骤插件：
      scp.discover / scp.connect_check / scp.get_param / scp.get_real_val / scp.get_attr_info
      scp.set_param / scp.restore_all / scp.trigger / scp.capture_image
      scp.save_config / scp.auto_focus / scp.reboot / scp.telemetry
  - ScpXmlImporter（完整支持 .zip 固件包与 .xml 工程文件）
"""
from __future__ import annotations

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

from .. import frame_codec, interfaces
from ..core.contracts import (
    Attachment,
    ImporterPlugin,
    Metric,
    ResourcePlugin,
    StepPlugin,
    StepResult,
)
from ..core.registry import PluginRegistry
from ..mock_device import temporary_mock
from ..protocol import (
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
        self.is_mock: bool = False
        self.orig_params: dict[tuple[str, str], str] = {}
        self.source_ip: str = ""

    def connect(self, config: dict[str, Any]) -> None:
        host = str(config.get("host") or config.get("ip") or "192.168.124.88")
        port = int(config.get("port", 18066))
        timeout = float(config.get("timeout", 4.0))
        self.source_ip = str(config.get("source_ip") or "").strip()
        self.orig_params.clear()
        self.client = SCPClient(host, port, timeout=timeout, source_ip=self.source_ip)
        self.client.__enter__()

    def disconnect(self) -> None:
        if self.client is not None:
            self.client.__exit__(None, None, None)
            self.client = None

    def identity(self) -> dict[str, Any]:
        if self.client is None:
            return {"resource_type": self.resource_type}
        return {"resource_type": self.resource_type, "is_mock": self.is_mock, **self.client.read_identity()}

    def snapshot(self) -> dict[str, Any]:
        return self.client.snapshot_params() if self.client else {}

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


class MockScpResource(ScpResource):
    def __init__(self, options: dict[str, Any] | None = None) -> None:
        super().__init__()
        self.is_mock = True
        self._bugs = set((options or {}).get("bugs") or [])
        self._mock_cm: Any = None

    def connect(self, config: dict[str, Any]) -> None:
        self.orig_params.clear()
        self._mock_cm = temporary_mock(bugs=self._bugs)
        host, port, _st = self._mock_cm.__enter__()
        self.client = SCPClient(host, port, timeout=4.0)
        self.client.__enter__()

    def disconnect(self) -> None:
        try:
            super().disconnect()
        finally:
            if self._mock_cm is not None:
                self._mock_cm.__exit__(None, None, None)
                self._mock_cm = None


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
    description = "0x0007 SetAttributeVal（自动记录首次原值供 scp.restore_all 还原；前后缀请传十六进制）"
    color = "#0f766e"
    lane = "device"
    required_resource = "scp_reader"
    params_schema = {
        "type": "object",
        "properties": {
            "target": {"type": "string", "title": "参数别名或组件.属性"},
            "value": {"type": "string", "title": "写入值"},
            "expect_reject": {"type": "boolean", "title": "期望设备拒绝（脏数据测试）", "default": False},
        },
        "required": ["target", "value"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        res: ScpResource = ctx.get_resource(params.get("resource"))
        comp, attr = resolve_param(str(params.get("target") or ""), ctx.interface_items or None)
        _remember_orig(res, comp, attr)
        val = str(params.get("value", ""))
        expect_reject = bool(params.get("expect_reject", False))
        r = res.client.set_attr(comp, attr, val)
        ok = bool(r.get("ok"))
        passed = (not ok) if expect_reject else ok
        err = ""
        if not passed:
            err = f"期望拒绝但设备接受了: {val!r}" if expect_reject else str(r.get("error", "写入失败"))
        return StepResult(
            ok=ok,
            passed=passed,
            actual=r.get("value", r.get("error", "")),
            error=err,
            duration_ms=float(r.get("duration_ms", 0.0)),
            meta=_pkt_meta("写入参数", r),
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
            if r.get("ok"):
                restored += 1
            else:
                failed.append(f"{comp}.{attr}")
        res.orig_params.clear()
        ok = not failed
        return StepResult(
            ok=ok,
            passed=ok,
            actual=f"已还原 {restored} 项" if ok else f"还原失败: {', '.join(failed)}",
            error="" if ok else f"还原失败: {', '.join(failed)}",
            metrics={"restored_count": restored},
        )


class ScpTriggerStep(StepPlugin):
    action = "scp.trigger"
    group = "SCP 读码器"
    label = "触发读码"
    description = "真机走 TCP 数据口（默认 30002 发 16540D），失败回退 18066 命令触发；Mock 走 0x00F0"
    color = "#1d4ed8"
    lane = "channel"
    required_resource = "scp_reader"
    params_schema = {
        "type": "object",
        "properties": {
            "sample": {"type": "string", "title": "条码样本（仅 Mock 生效）", "default": "CODE128:HELLO"},
            "wait_s": {"type": "number", "title": "等待超时(秒)", "default": 2.2},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        res: ScpResource = ctx.get_resource(params.get("resource"))
        sample = str(params.get("sample") or "CODE128:HELLO")
        wait_s = float(params.get("wait_s", 2.2))
        t0 = time.perf_counter()

        if res.is_mock:
            r = res.client.exec_action("trigger", sample)
            ok = bool(r.get("ok"))
            val = str(r.get("value", "")).rstrip("\r\n") if ok else str(r.get("error", ""))
            dt = float(r.get("duration_ms", (time.perf_counter() - t0) * 1000))
            return StepResult(
                ok=ok,
                passed=ok and bool(val),
                actual=val,
                error="" if (ok and val) else str(r.get("error") or "解码为空"),
                duration_ms=dt,
                output_var=val,
                metrics={"decode_latency_ms": round(dt, 2)},
                measurements=[Metric(name="decode_latency", value=round(dt, 2), unit="ms", passed=ok)],
                meta=_pkt_meta("触发读码", r),
            )

        # 真机：优先走 TCP 数据通道（读取 s10.服务端口号 & s8.触发读码命令）
        data_port = 30002
        trig_hex = "16540D"
        try:
            rp = res.client.get_attr(*resolve_param("s10.服务端口号", ctx.interface_items or None))
            if rp.get("ok") and str(rp.get("value", "")).isdigit():
                data_port = int(rp["value"])
        except Exception:
            pass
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
            return StepResult(
                ok=ok,
                passed=ok,
                actual=val,
                error="" if ok else "TCP 数据通道未收到返回",
                duration_ms=dt,
                output_var=val,
                metrics={"decode_latency_ms": round(dt, 2)},
                measurements=[Metric(name="decode_latency", value=round(dt, 2), unit="ms", passed=ok)],
                meta={"channel": f"TCP:{data_port}", "tx_hex": tx_b.hex(), "rx_hex": raw_b.hex()},
            )
        except Exception:
            r = res.client.set_attr("C语言脚本组件-1", "命令触发读码", "true")
            ro = res.client.get_attr(*resolve_param("s6.读码成功输出信息", ctx.interface_items or None))
            val = str(ro.get("value", "")).rstrip("\r\n")
            dt = (time.perf_counter() - t0) * 1000.0
            ok = bool(r.get("ok"))
            return StepResult(
                ok=ok,
                passed=ok,
                actual=val,
                error="" if ok else str(r.get("error", "触发失败")),
                duration_ms=dt,
                output_var=val,
                metrics={"decode_latency_ms": round(dt, 2)},
                measurements=[Metric(name="decode_latency", value=round(dt, 2), unit="ms", passed=ok)],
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
            if res.is_mock:
                w, h = 160, 100
                buf = bytes(235 if (x // 16 + y // 16) % 2 == 0 else 190 for y in range(h) for x in range(w))
                write_png(tmp_path, w, h, buf, bpp=1)
                png_bytes = tmp_path.read_bytes()
                return StepResult(
                    ok=True,
                    passed=True,
                    actual=f"模拟图像 {w}×{h}",
                    duration_ms=(time.perf_counter() - t0) * 1000,
                    attachments=[Attachment(name="frame.png", content_type="image/png", content=png_bytes)],
                    metrics={"img_width": w, "img_height": h},
                )

            r = res.client.capture_image(insp, save_path=tmp_path)
            if not r.get("ok"):
                return StepResult(ok=False, passed=False, actual="", error=str(r.get("error", "抓图失败")), duration_ms=float(r.get("duration_ms", 0.0)))
            png_bytes = tmp_path.read_bytes()
            return StepResult(
                ok=True,
                passed=True,
                actual=f"{r['width']}×{r['height']} ({len(png_bytes)} B PNG)",
                duration_ms=float(r.get("duration_ms", 0.0)),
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
        if res.is_mock:
            r = res.client.exec_action("save", "")
        else:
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
        if res.is_mock:
            return StepResult(ok=True, passed=True, actual="Mock 自动调焦完成")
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
            "wait_ms": {"type": "integer", "title": "Mock等待(ms)", "default": 200},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        res: ScpResource = ctx.get_resource(params.get("resource"))
        if res.is_mock:
            r = res.client.exec_action("power_cycle", "")
            time.sleep(min(int(params.get("wait_ms", 200)), 5000) / 1000.0)
            ok = bool(r.get("ok"))
            return StepResult(ok=ok, passed=ok, actual=r.get("value", "已重启"))
        if not bool(params.get("confirm", False)):
            return StepResult(ok=False, passed=False, actual="", error="真机一键重启需显式设置 confirm=true")
        try:
            res.client.set_attr("C语言脚本组件-110", "一键重启", "true")
        except (ConnectionError, OSError, TimeoutError):
            pass
        return StepResult(ok=True, passed=True, actual="已下发一键重启（约 0.5s 后 sudo reboot）")


class ScpTelemetryStep(StepPlugin):
    action = "scp.telemetry"
    group = "SCP 读码器"
    label = "模拟遥测采样"
    description = "Mock 模式专用遥测（真机请使用 ssh.telemetry 插件）"
    color = "#0ea5e9"
    lane = "channel"
    required_resource = "scp_reader"

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        res: ScpResource = ctx.get_resource(params.get("resource"))
        if not res.is_mock:
            return StepResult(ok=False, passed=False, actual="", error="真机遥测请使用 SSH 遥测插件 (ssh.telemetry)")
        tel = res.client.exec_action("telemetry", "")
        ok = bool(tel.get("ok"))
        td = json.loads(tel.get("value", "{}")) if ok else {}
        return StepResult(
            ok=ok,
            passed=ok,
            actual=td,
            output_var=tel.get("value", "{}"),
            metrics={
                "mem_mb": float(td.get("mem_mb", 0)),
                "cpu_pct": float(td.get("cpu_pct", 0)),
                "led_on": bool(td.get("led_on", False)),
            },
            measurements=[
                Metric(name="mem_mb", value=float(td.get("mem_mb", 0)), unit="MB"),
                Metric(name="cpu_pct", value=float(td.get("cpu_pct", 0)), unit="%"),
            ],
        )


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
    registry.register_resource(ScpResource, mock_factory=MockScpResource)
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
    registry.register_step(ScpTelemetryStep())
    registry.register_importer(ScpXmlImporter())
