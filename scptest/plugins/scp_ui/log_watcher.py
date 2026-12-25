# -*- coding: utf-8 -*-
"""
MGDevConfiger 原生 GBK 调试日志监听与解析器。
利用上位机源码自身输出的 5 个日志文件做确定性验证，消除盲点坐标误判：
  - main        -> Log/YYYYMMDD.log          （SCAL 综合信息、[SCP-DPVM]/[SCP-CONNECT]/[SCP-DATA]/[SCP-DIAG]）
  - comui       -> Log/qt5_comui_debug.log   （ButtonClicked / ComboboxItemChanged / EditTextChanged / SetSCPAttributeVal）
  - devui       -> Log/qt5_devui_debug.log   （slot_RefreshInspectorImage / slot_DevChanged / ImagePlane resize）
  - link_button -> Log/qt5_link_button_debug.log （m_LinkButton 实时精确几何位置 geom=X,Y,W,H 与文本 连接设备/断开设备）
  - inspector   -> Log/qt5_inspector_debug.log
"""
from __future__ import annotations

import datetime
import re
import time
from pathlib import Path
from typing import Any

# 从 C++ 源码提取的关键异常特征（出现即视为通信或上位机异常）
ANOMALY_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("unexpected_msg_code", re.compile(r"不能识别的上送消息号\(\d+\)")),
    ("scp_diag_non_ack", re.compile(r"\[SCP-DIAG\]\s+unexpected non-ACK")),
    ("scp_diag_invalid_len", re.compile(r"\[SCP-DIAG\]\s+invalid length")),
    ("scp_diag_partial_send", re.compile(r"\[SCP-DIAG\]\s+partial send")),
    ("send_before_connect", re.compile(r"请先连接然后再发送数据")),
    ("cmd_timeout", re.compile(r"下位机回应超时")),
    ("missing_component", re.compile(r"SetAttributeVal找不到组件")),
    ("tcp_closed", re.compile(r"CSCPH_TcpClient:FD_CLOSE")),
    ("udp_data_missing", re.compile(r"\[SCP-DATA\].*尚未收到报文")),
    ("connect_failed", re.compile(r"\[SCP-CONNECT\].*(失败|无效|不完整|未收到有效)")),
]

_LINK_GEOM_RE = re.compile(
    r"slot_RefreshDevItemStatus afterShow visible=(?P<visible>[01]) hidden=(?P<hidden>[01])\s+"
    r"geom=(?P<x>-?\d+),(?P<y>-?\d+),(?P<w>\d+),(?P<h>\d+)\s+text=(?P<text>\S+)"
)
_DEV_CLICKED_RE = re.compile(
    r"slot_DevItemClicked item=\S+ column=\d+ text0=(?P<model>\S*) text1=(?P<addr>\S*) parent=(?P<parent>[01])"
)


class MgLogWatcher:
    def __init__(self, log_dir: str | Path) -> None:
        self.log_dir = Path(log_dir)

    def resolve_path(self, channel: str) -> Path:
        ch = channel.strip().lower()
        if ch in ("main", "scal", "syslog"):
            today = datetime.datetime.now().strftime("%Y%m%d")
            return self.log_dir / f"{today}.log"
        if ch in ("comui", "ui"):
            return self.log_dir / "qt5_comui_debug.log"
        if ch == "devui":
            return self.log_dir / "qt5_devui_debug.log"
        if ch in ("link", "link_button"):
            return self.log_dir / "qt5_link_button_debug.log"
        if ch == "inspector":
            return self.log_dir / "qt5_inspector_debug.log"
        raise ValueError(f"未知上位机日志通道: {channel!r}")

    def mark(self) -> dict[str, int]:
        """记录所有 5 个日志文件的当前字节偏移，供后续增量读取。"""
        offsets: dict[str, int] = {}
        for ch in ("main", "comui", "devui", "link_button", "inspector"):
            p = self.resolve_path(ch)
            offsets[ch] = p.stat().st_size if p.is_file() else 0
        return offsets

    def read_since(self, channel: str, offset: int = 0) -> tuple[str, int]:
        p = self.resolve_path(channel)
        if not p.is_file():
            return "", 0
        size = p.stat().st_size
        start = offset if 0 <= offset <= size else 0
        with p.open("rb") as f:
            f.seek(start)
            raw = f.read()
        text = raw.decode("gbk", errors="replace")
        return text, start + len(raw)

    def wait_for(
        self,
        channel: str,
        offset: int,
        pattern: str | re.Pattern[str],
        timeout_s: float = 5.0,
        poll_s: float = 0.12,
    ) -> str | None:
        rx = re.compile(pattern) if isinstance(pattern, str) else pattern
        deadline = time.monotonic() + max(0.0, timeout_s)
        while True:
            text, _ = self.read_since(channel, offset)
            m = rx.search(text)
            if m:
                return m.group(0)
            if time.monotonic() >= deadline:
                return None
            time.sleep(poll_s)

    def parse_last_link_button(self, offset: int = 0) -> dict[str, Any] | None:
        """从 qt5_link_button_debug.log 解析最近一次可见的 m_LinkButton 像素矩形和文案。"""
        text, _ = self.read_since("link_button", offset)
        last: dict[str, Any] | None = None
        for m in _LINK_GEOM_RE.finditer(text):
            if m.group("visible") == "1" and m.group("hidden") == "0":
                last = {
                    "x": int(m.group("x")),
                    "y": int(m.group("y")),
                    "w": int(m.group("w")),
                    "h": int(m.group("h")),
                    "text": m.group("text"),
                    "cx": int(m.group("x")) + int(m.group("w")) // 2,
                    "cy": int(m.group("y")) + int(m.group("h")) // 2,
                }
        return last

    def parse_last_clicked_device(self, offset: int = 0) -> dict[str, Any] | None:
        """从 qt5_link_button_debug.log 解析最近一次点击的设备树节点（型号/IP/是否子节点）。"""
        text, _ = self.read_since("link_button", offset)
        last: dict[str, Any] | None = None
        for m in _DEV_CLICKED_RE.finditer(text):
            last = {
                "model": m.group("model"),
                "addr": m.group("addr"),
                "is_device": m.group("parent") == "1",
            }
        return last

    def scan_anomalies(
        self,
        bookmarks: dict[str, int] | None = None,
        ignore_codes: list[str] | None = None,
    ) -> list[dict[str, str]]:
        """扫描 main / comui 日志增量中的关键异常模式。"""
        ignores = set(ignore_codes or [])
        hits: list[dict[str, str]] = []
        off = int((bookmarks or {}).get("main", 0))
        text, _ = self.read_since("main", off)
        for line in text.splitlines():
            s = line.strip()
            if not s:
                continue
            for code, rx in ANOMALY_PATTERNS:
                if code in ignores:
                    continue
                if rx.search(s):
                    hits.append({"channel": "main", "code": code, "line": s})
                    break
        return hits

    def read_tail_lines(self, channel: str, limit: int = 12) -> list[str]:
        p = self.resolve_path(channel)
        if not p.is_file():
            return []
        raw = p.read_bytes()
        if len(raw) > 32768:
            raw = raw[-32768:]
        lines = [ln.strip() for ln in raw.decode("gbk", errors="replace").splitlines() if ln.strip()]
        return lines[-max(1, limit):]
