# -*- coding: utf-8 -*-
"""
内置模拟 MS1000-自动调焦 设备（--mock 时随 CLI 自动启动，用完自动关闭）
支持真实 168 项参数 + 持久化/校验/正则 + 遥测指标 + 4 类可注入 Bug（用于验证压测图 & KPI 退化图）：
  - qr_reset   : 重启后 QR 训练样本个数归零 (V2.8.25.t.d Bug)
  - led_stuck  : 压测第 20 次触发后曝光灯/瞄准灯常亮 (V2.8.25.t Bug)
  - mem_leak   : 压测时设备端内存缓慢上涨并偶现耗时毛刺
  - zm_regress : 模拟一维码算法库更新后黑底白码/缺静区读码率下降 & 耗时变慢
"""
from __future__ import annotations

import copy
import ipaddress
import json
import random
import re
import socketserver
import struct
import threading
import time
from contextlib import contextmanager
from typing import Any

from .protocol import (
    MSG_ASYNC_LOG,
    MSG_EXEC_REQ,
    MSG_EXEC_RESP,
    MSG_GET_ATTR_REQ,
    MSG_GET_ATTR_RESP,
    MSG_SET_ATTR_REQ,
    MSG_SET_ATTR_RESP,
    USER_PARAMS_FILE,
    pack_frame,
    recv_exact,
)

ENUM_RULES = {
    ("C语言脚本组件-1", "工作模式"): {"触发模式", "视频流模式"},
    ("C语言脚本组件-1", "触发信号模式"): {"上升沿触发", "电平触发"},
    ("C语言脚本组件-1", "触发结束模式"): {"定时模式", "结果上传模式"},
}

BOOL_KEYS = {
    "使能", "镜像图像", "适应低高宽比", "适应低对比度", "线性损伤增强",
    "启用低采样密度定位增强", "静区缺失修正", "命令触发读码", "命令停止读码",
    "保存工作日志", "保存配置参数", "采样并训练", "参数复位", "保存参数",
    "启用", "断线自动重连", "小端字节序",
}


class MockState:
    def __init__(self, bugs: set[str] | None = None, fw_version: str = "V2.8.25.t.c"):
        self.lock = threading.Lock()
        self.bugs = set(bugs or set())
        self.fw_version = fw_version
        self.factory: dict[tuple[str, str], str] = {}
        self.saved: dict[tuple[str, str], str] = {}
        self.runtime: dict[tuple[str, str], str] = {}
        self.trigger_count = 0
        self.reboot_count = 0
        self.led_on = False
        self.mem_mb = 62.0
        self.handles = 48
        self.saved_images = 120
        self._load_defaults()

    def _load_defaults(self) -> None:
        if USER_PARAMS_FILE.is_file():
            groups = json.loads(USER_PARAMS_FILE.read_text(encoding="utf-8"))
            for g in groups:
                c = g["component"]
                for a in g.get("attrs", []):
                    self.factory[(c, a["name"])] = str(a.get("default", ""))
        self.factory[("C语言脚本组件-1", "当前固件版本号")] = self.fw_version
        self.factory[("C语言脚本组件-1", "设备号")] = "MOCK001440541448001c14d1c6000001"
        self.factory[("C语言脚本组件-110", "一键重启")] = "false"
        self.saved = copy.deepcopy(self.factory)
        self.runtime = copy.deepcopy(self.factory)

    def get_attr(self, comp: str, attr: str) -> tuple[int, str]:
        with self.lock:
            k = (comp, attr)
            if k not in self.runtime:
                return 1, f"未知属性: {comp}.{attr}"
            return 0, self.runtime[k]

    def _validate(self, comp: str, attr: str, value: str) -> str | None:
        k = (comp, attr)
        if k in ENUM_RULES and value not in ENUM_RULES[k]:
            return f"非法枚举值 '{value}'，允许: {'/'.join(sorted(ENUM_RULES[k]))}"
        if ("IP地址" in attr or "子网掩码" in attr or "网关地址" in attr) and value:
            try:
                ipaddress.IPv4Address(value)
            except ValueError:
                return f"非法 IPv4: '{value}'"
        if any(t in attr for t in ("(ms)", "超时时间", "延迟时间", "保持时间", "帧率", "增益", "间隔时间")):
            try:
                num = float(value)
            except ValueError:
                return f"要求数值，收到: '{value}'"
            if num < 0 or num > 600000:
                return f"数值越界: {num}"
        if "正则表达式" in attr and value:
            try:
                re.compile(value)
            except re.error as e:
                return f"正则语法错误: {e}"
        if any(t in attr for t in BOOL_KEYS) and attr not in ("读码失败反馈信息", "训练样本个数"):
            if value.lower() not in ("true", "false"):
                return f"要求布尔 true/false，收到: '{value}'"
        return None

    def set_attr(self, comp: str, attr: str, value: str) -> tuple[int, str, str]:
        with self.lock:
            k = (comp, attr)
            if k not in self.runtime:
                return 1, f"未知属性: {comp}.{attr}", ""
            err = self._validate(comp, attr, value)
            if err:
                return 1, err, f"REJECT {comp}.{attr}={value} ({err})"
            if comp == "二维码识别工具-94" and attr == "参数复位" and value.lower() == "true":
                self.runtime[("二维码识别工具-94", "训练样本个数")] = "0"
                return 0, "已复位", "QR train reset -> 0"
            if comp == "二维码识别工具-94" and attr == "采样并训练" and value.lower() == "true":
                cur = int(self.runtime.get(("二维码识别工具-94", "训练样本个数"), "0") or "0")
                if cur >= 5:
                    return 1, "训练样本已达上限 5 个", "QR train limit reached (5)"
                cur += 1
                self.runtime[("二维码识别工具-94", "训练样本个数")] = str(cur)
                return 0, f"训练成功 ({cur}/5)", f"QR trained -> {cur}/5"
            if comp == "C语言脚本组件-1" and attr == "保存配置参数" and value.lower() == "true":
                self.saved = copy.deepcopy(self.runtime)
                return 0, "保存成功", "config saved"
            self.runtime[k] = value
            return 0, "OK", f"SET {comp}.{attr}={value}"

    def exec_action(self, action: str, arg: str = "") -> tuple[int, str, str]:
        with self.lock:
            if action == "save":
                self.saved = copy.deepcopy(self.runtime)
                return 0, "已保存到 Flash", "EXEC save -> OK"
            if action == "power_cycle":
                self.reboot_count += 1
                self.runtime = copy.deepcopy(self.saved)
                self.led_on = False
                if "qr_reset" in self.bugs:
                    self.runtime[("二维码识别工具-94", "训练样本个数")] = "0"
                    return 0, "重启完成(Bug:训练归零)", "EXEC power_cycle -> BUG qr_reset"
                return 0, f"重启完成(#{self.reboot_count})", f"EXEC power_cycle #{self.reboot_count}"
            if action == "factory_reset":
                sn = self.runtime.get(("C语言脚本组件-1", "设备号"), "")
                self.saved = copy.deepcopy(self.factory)
                self.runtime = copy.deepcopy(self.factory)
                self.saved[("C语言脚本组件-1", "设备号")] = sn
                self.runtime[("C语言脚本组件-1", "设备号")] = sn
                self.led_on = False
                return 0, "已恢复出厂(保留设备号)", "EXEC factory_reset"
            if action == "telemetry":
                cpu = round(18.0 + random.uniform(-3, 7) + (6.0 if "mem_leak" in self.bugs else 0.0), 1)
                return 0, json.dumps({
                    "cpu_pct": cpu,
                    "mem_mb": round(self.mem_mb, 2),
                    "handles": self.handles,
                    "saved_images": self.saved_images,
                    "led_on": self.led_on,
                }), ""
            if action == "check_led":
                if self.led_on:
                    return 1, "检测到曝光灯/瞄准灯常亮未熄灭", "LED_CHECK FAIL: stuck on"
                return 0, "灯已正常熄灭", "LED_CHECK OK"
            if action == "trigger":
                self.trigger_count += 1
                # 压测曲线模拟
                if "mem_leak" in self.bugs:
                    self.mem_mb += random.uniform(0.35, 0.85)
                    if self.trigger_count % 7 == 0:
                        self.handles += 1
                    spike = 0.085 if self.trigger_count % 15 == 0 else 0.0
                else:
                    self.mem_mb = 62.0 + random.uniform(-0.8, 1.2)
                    spike = 0.0
                # 模拟循环存图 1500 上限
                self.saved_images = min(1500, self.saved_images + (1 if self.trigger_count % 2 == 0 else 0))
                if "led_stuck" in self.bugs and self.trigger_count >= 18:
                    self.led_on = True
                else:
                    self.led_on = False

                # 支持 KPI 样本标签触发: "CAT|EXPECT|SAMPLE_NAME"
                if "|" in arg:
                    cat, expect_code, sname = (arg.split("|", 2) + ["", ""])[:3]
                    base_ms = 0.012 if "1D" in cat or "CODE128" in cat else 0.032
                    fail_prob = 0.02
                    if cat in ("黑底白码", "缺静区"):
                        fail_prob = 0.45 if "zm_regress" in self.bugs else 0.05
                        if "zm_regress" in self.bugs:
                            base_ms += 0.042
                    elif cat == "模糊":
                        fail_prob = 0.25 if "zm_regress" in self.bugs else 0.12
                    time.sleep(base_ms + random.uniform(0.002, 0.015) + spike)
                    if random.random() < fail_prob:
                        return 0, "NR", f"KPI {sname} ({cat}) -> NR"
                    return 0, expect_code, f"KPI {sname} ({cat}) -> {expect_code}"

                time.sleep(random.uniform(0.008, 0.024) + spike)
                if not arg or arg.upper() == "EMPTY":
                    fb_en = self.runtime.get(("C语言脚本组件-46", "读码失败反馈使能"), "true").lower() == "true"
                    fb = self.runtime.get(("C语言脚本组件-46", "读码失败反馈信息"), "NR") if fb_en else ""
                    return 0, fb, f"TRIGGER empty -> {fb}"

                code = arg.split(":", 1)[1] if ":" in arg else arg
                prefix = self.runtime.get(("C语言脚本组件-46", "条码信息前缀"), "")
                suffix_cfg = self.runtime.get(("C语言脚本组件-46", "条码信息后缀"), "")
                suffix = "\r" if suffix_cfg.upper() == "0D" else suffix_cfg
                rx0 = self.runtime.get(("正则表达式操作-163", "正则表达式0"), "")
                if rx0:
                    m = re.search(rx0, code)
                    if m:
                        code = m.group(0)
                out = f"{prefix}{code}{suffix}"
                self.runtime[("C语言脚本组件-46", "读码成功输出信息")] = out
                self.runtime[("C语言脚本组件-46", "解码结果长度")] = str(len(out))
                return 0, out, f"TRIGGER {arg} -> {out!r} led_on={self.led_on}"
            return 1, f"未知动作: {action}", ""


class _MockServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, addr, handler, state: MockState):
        self.state = state
        super().__init__(addr, handler)


class _Handler(socketserver.BaseRequestHandler):
    def handle(self):
        st: MockState = self.server.state  # type: ignore[attr-defined]
        while True:
            try:
                hdr = recv_exact(self.request, 12)
            except Exception:
                break
            total_len, msg_type, ver, seq = struct.unpack("<IHHI", hdr)
            if total_len < 12 or total_len > 10 * 1024 * 1024:
                break
            body = recv_exact(self.request, total_len - 12) if total_len > 12 else b""
            if msg_type == MSG_GET_ATTR_REQ:
                p = body.split(b"\x00")
                code, val = st.get_attr(
                    p[0].decode("gb18030", "replace") if p else "",
                    p[1].decode("gb18030", "replace") if len(p) > 1 else "",
                )
                resp = struct.pack("<I", code) + b"\x00" * 12 + val.encode("gb18030") + b"\x00"
                self.request.sendall(pack_frame(MSG_GET_ATTR_RESP, resp, ver=ver, seq=seq))
            elif msg_type == MSG_SET_ATTR_REQ:
                p = body.split(b"\x00")
                code, msg, log_line = st.set_attr(
                    p[0].decode("gb18030", "replace") if p else "",
                    p[1].decode("gb18030", "replace") if len(p) > 1 else "",
                    p[2].decode("gb18030", "replace") if len(p) > 2 else "",
                )
                if log_line:
                    self.request.sendall(pack_frame(MSG_ASYNC_LOG, (log_line + "\x00").encode("gb18030"), ver=ver, seq=seq))
                resp = struct.pack("<I", code) + msg.encode("gb18030") + b"\x00"
                self.request.sendall(pack_frame(MSG_SET_ATTR_RESP, resp, ver=ver, seq=seq))
            elif msg_type == MSG_EXEC_REQ:
                p = body.split(b"\x00")
                code, msg, log_line = st.exec_action(
                    p[0].decode("gb18030", "replace") if p else "",
                    p[1].decode("gb18030", "replace") if len(p) > 1 else "",
                )
                if log_line:
                    self.request.sendall(pack_frame(MSG_ASYNC_LOG, (log_line + "\x00").encode("gb18030"), ver=ver, seq=seq))
                resp = struct.pack("<I", code) + msg.encode("gb18030") + b"\x00"
                self.request.sendall(pack_frame(MSG_EXEC_RESP, resp, ver=ver, seq=seq))


@contextmanager
def temporary_mock(bugs: set[str] | None = None, fw_version: str = "V2.8.25.t.c"):
    state = MockState(bugs=bugs, fw_version=fw_version)
    srv = _MockServer(("127.0.0.1", 0), _Handler, state)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield "127.0.0.1", port, state
    finally:
        srv.shutdown()
        srv.server_close()
