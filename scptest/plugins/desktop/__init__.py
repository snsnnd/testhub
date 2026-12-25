# -*- coding: utf-8 -*-
"""
通用桌面 GUI 自动化插件（Computer-Use 风格，零第三方依赖，基于 Windows Win32 ctypes）：
  - DesktopResource     — 可选绑定目标窗口标题（支持窗口相对坐标，降低位置变化影响）
  - desktop.list_windows — 枚举当前可见窗口（标题、句柄、位置宽高）
  - desktop.launch_app   — 启动桌面程序并可选等待主窗口出现
  - desktop.focus_window — 按标题关键词/正则激活并置顶窗口
  - desktop.click        — 鼠标点击（支持 left / right / double，绝对或相对窗口坐标）
  - desktop.type_text    — Unicode 文本输入（支持中文与符号）
  - desktop.hotkey       — 组合键（如 ctrl+s、enter、esc、alt+f4）
  - desktop.screenshot   — 抓取全屏或目标窗口 PNG 并以 Attachment 落盘
  - desktop.lock_input / unlock_input / get_input_lock_status
                         — 低级键鼠钩子锁定物理输入（自动化注入放行，物理 ESC / 超时 / teardown 解锁）

说明：
  - 删除整个 scptest/plugins/desktop/ 目录即可完整卸载，不影响微内核及其他插件。
  - 在非 Windows 环境下导入安全，执行时给出清晰平台提示。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import re
import struct
import subprocess
import sys
import time
import zlib
from pathlib import Path
from typing import Any

from ...core.contracts import Attachment, ResourcePlugin, StepPlugin, StepResult
from ...core.registry import PluginRegistry
from .input_lock import InputLockManager

_IS_WIN = sys.platform == "win32"

# Win32 常量
_SW_RESTORE = 9
_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004
_MOUSEEVENTF_RIGHTDOWN = 0x0008
_MOUSEEVENTF_RIGHTUP = 0x0010
_INPUT_KEYBOARD = 1
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_UNICODE = 0x0004
_SRCCOPY = 0x00CC0020
_DIB_RGB_COLORS = 0

_VK_MAP: dict[str, int] = {
    "ctrl": 0x11, "control": 0x11,
    "alt": 0x12, "menu": 0x12,
    "shift": 0x10,
    "win": 0x5B, "cmd": 0x5B,
    "enter": 0x0D, "return": 0x0D,
    "esc": 0x1B, "escape": 0x1B,
    "tab": 0x09,
    "space": 0x20,
    "backspace": 0x08, "bs": 0x08,
    "delete": 0x2E, "del": 0x2E,
    "home": 0x24, "end": 0x23,
    "pgup": 0x21, "pgdn": 0x22,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74, "f6": 0x75,
    "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
}


_DPI_SET = False
_WIN32_CFG = False
_DWMWA_EXTENDED_FRAME_BOUNDS = 9


def _configure_win32() -> None:
    """显式声明 Win32 原型，避免 64 位下 HWND 被默认 c_int 截断。"""
    global _WIN32_CFG
    if _WIN32_CFG or not _IS_WIN:
        return
    user32 = ctypes.windll.user32
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wt.HWND
    user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    user32.GetWindowThreadProcessId.restype = wt.DWORD
    user32.GetWindowTextLengthW.argtypes = [wt.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    user32.GetWindowRect.restype = wt.BOOL
    user32.IsWindow.argtypes = [wt.HWND]
    user32.IsWindow.restype = wt.BOOL
    user32.IsWindowVisible.argtypes = [wt.HWND]
    user32.IsWindowVisible.restype = wt.BOOL
    user32.IsIconic.argtypes = [wt.HWND]
    user32.IsIconic.restype = wt.BOOL
    user32.SetForegroundWindow.argtypes = [wt.HWND]
    user32.SetForegroundWindow.restype = wt.BOOL
    user32.BringWindowToTop.argtypes = [wt.HWND]
    user32.BringWindowToTop.restype = wt.BOOL
    user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wt.BOOL
    user32.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
    user32.AttachThreadInput.restype = wt.BOOL
    user32.GetWindowDC.argtypes = [wt.HWND]
    user32.GetWindowDC.restype = wt.HDC
    user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
    user32.GetDC.argtypes = [wt.HWND]
    user32.GetDC.restype = wt.HDC
    user32.PrintWindow.argtypes = [wt.HWND, wt.HDC, wt.UINT]
    user32.PrintWindow.restype = wt.BOOL
    gdi32 = ctypes.windll.gdi32
    gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
    gdi32.CreateCompatibleDC.restype = wt.HDC
    gdi32.CreateCompatibleBitmap.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = wt.HBITMAP
    gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
    gdi32.SelectObject.restype = wt.HGDIOBJ
    gdi32.BitBlt.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HDC, ctypes.c_int, ctypes.c_int, wt.DWORD]
    gdi32.BitBlt.restype = wt.BOOL
    gdi32.GetDIBits.argtypes = [wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT, ctypes.c_void_p, ctypes.POINTER(_BITMAPINFO), wt.UINT]
    gdi32.GetDIBits.restype = ctypes.c_int
    gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
    gdi32.DeleteObject.restype = wt.BOOL
    gdi32.DeleteDC.argtypes = [wt.HDC]
    gdi32.DeleteDC.restype = wt.BOOL
    try:
        dwmapi = ctypes.windll.dwmapi
        dwmapi.DwmGetWindowAttribute.argtypes = [wt.HWND, wt.DWORD, ctypes.POINTER(wt.RECT), wt.DWORD]
        dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
    except Exception:
        pass
    ctypes.windll.kernel32.GetCurrentThreadId.restype = wt.DWORD
    _WIN32_CFG = True


def _foreground_hwnd(user32: Any) -> int:
    val = user32.GetForegroundWindow()
    return int(val) if val else 0


def _set_dpi_awareness() -> None:
    """优先 Per-Monitor V2，避免多屏混合 DPI 下截图/点击像素错位。"""
    global _DPI_SET
    if not _IS_WIN or _DPI_SET:
        return
    user32 = ctypes.windll.user32
    applied = False
    try:
        fn = user32.SetProcessDpiAwarenessContext
        fn.argtypes = [ctypes.c_void_p]
        fn.restype = wt.BOOL
        applied = bool(fn(ctypes.c_void_p(-4)))  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
    except Exception:
        applied = False
    if not applied:
        try:
            applied = int(ctypes.windll.shcore.SetProcessDpiAwareness(2)) == 0  # PROCESS_PER_MONITOR_DPI_AWARE
        except Exception:
            applied = False
    if not applied:
        try:
            applied = bool(user32.SetProcessDPIAware())
        except Exception:
            pass
    _DPI_SET = True


def _require_win() -> None:
    if not _IS_WIN:
        raise RuntimeError("desktop 插件当前仅支持 Windows 桌面环境")
    _configure_win32()
    _set_dpi_awareness()


def _dwm_visible_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    """返回 DWM 可见边框（去掉 Win10/11 不可见缩放边框），失败返回 None。"""
    try:
        rect = wt.RECT()
        hr = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            wt.HWND(hwnd),
            wt.DWORD(_DWMWA_EXTENDED_FRAME_BOUNDS),
            ctypes.byref(rect),
            ctypes.sizeof(rect),
        )
        if hr == 0 and rect.right > rect.left and rect.bottom > rect.top:
            return int(rect.left), int(rect.top), int(rect.right - rect.left), int(rect.bottom - rect.top)
    except Exception:
        pass
    return None


def _window_entry(hwnd: int) -> dict[str, Any] | None:
    user32 = ctypes.windll.user32
    if not user32.IsWindowVisible(hwnd):
        return None
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return None
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    title = buf.value.strip()
    if not title:
        return None
    rect = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    w = max(0, rect.right - rect.left)
    h = max(0, rect.bottom - rect.top)
    if w <= 0 or h <= 0:
        return None
    cbuf = ctypes.create_unicode_buffer(128)
    user32.GetClassNameW(hwnd, cbuf, 128)
    pid = wt.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    entry = {
        "hwnd": int(hwnd),
        "title": title,
        "class": cbuf.value,
        "x": int(rect.left),
        "y": int(rect.top),
        "width": int(w),
        "height": int(h),
        "pid": int(pid.value),
        "minimized": bool(user32.IsIconic(hwnd)),
        "foreground": int(hwnd) == _foreground_hwnd(user32),
    }
    vis = _dwm_visible_rect(hwnd)
    if vis:
        entry["visible_x"], entry["visible_y"], entry["visible_width"], entry["visible_height"] = vis
    return entry


def _encode_rgb_png(width: int, height: int, rgb: bytes, compress_level: int = 6) -> bytes:
    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    stride = width * 3
    if width <= 0 or height <= 0 or len(rgb) < stride * height:
        raise ValueError(f"无效 RGB 帧: {width}x{height}, {len(rgb)} bytes")
    scanlines = bytearray(height * (stride + 1))
    for y in range(height):
        src = y * stride
        dst = y * (stride + 1)
        scanlines[dst + 1 : dst + 1 + stride] = rgb[src : src + stride]
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(bytes(scanlines), compress_level))
        + _chunk(b"IEND", b"")
    )


def _write_rgb_png(path: Path, width: int, height: int, rgb: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_encode_rgb_png(width, height, rgb))


def list_visible_windows(title_filter: str = "") -> list[dict[str, Any]]:
    _require_win()
    user32 = ctypes.windll.user32
    items: list[dict[str, Any]] = []
    EnumProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    fg = _foreground_hwnd(user32)

    def _cb(hwnd: int, _lparam: int) -> bool:
        entry = _window_entry(hwnd)
        if not entry:
            return True
        title = entry["title"]
        if title_filter and title_filter.lower() not in title.lower():
            try:
                if not re.search(title_filter, title, re.I):
                    return True
            except re.error:
                return True
        entry["foreground"] = entry["hwnd"] == fg
        items.append(entry)
        return True

    user32.EnumWindows(EnumProc(_cb), 0)
    return items


def find_window(title_query: str) -> dict[str, Any] | None:
    if not title_query:
        return None
    wins = list_visible_windows(title_query)
    if not wins:
        return None
    # 同名窗口多个时：前台优先 -> 精确标题 -> 非最小化 -> 面积大者。
    query_l = title_query.strip().lower()

    def _rank(w: dict[str, Any]) -> tuple[int, int, int, int]:
        return (
            0 if w.get("foreground") else 1,
            0 if str(w.get("title", "")).strip().lower() == query_l else 1,
            0 if not w.get("minimized") else 1,
            -(int(w.get("width", 0)) * int(w.get("height", 0))),
        )

    wins.sort(key=_rank)
    return wins[0]


def focus_window_by_hwnd(hwnd: int) -> bool:
    """可靠地激活窗口：Restore -> SetForegroundWindow -> AttachThreadInput -> Alt 解锁。"""
    _require_win()
    user32 = ctypes.windll.user32
    if not user32.IsWindow(hwnd):
        return False
    was_foreground = _foreground_hwnd(user32) == int(hwnd)
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, _SW_RESTORE)
        time.sleep(0.05)
    if _foreground_hwnd(user32) != int(hwnd):
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    if _foreground_hwnd(user32) != int(hwnd):
        fg = _foreground_hwnd(user32)
        cur_tid = int(ctypes.windll.kernel32.GetCurrentThreadId())
        fg_pid = wt.DWORD(0)
        fg_tid = user32.GetWindowThreadProcessId(fg, ctypes.byref(fg_pid)) if fg else 0
        attached = False
        if fg_tid and int(fg_tid) != cur_tid:
            attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        try:
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        finally:
            if attached:
                user32.AttachThreadInput(cur_tid, fg_tid, False)
    if _foreground_hwnd(user32) != int(hwnd):
        # 模拟一次 Alt 按键，解除 Windows 前台锁定限制后再激活
        user32.keybd_event(0x12, 0, 0, 0)
        user32.keybd_event(0x12, 0, 2, 0)
        user32.SetForegroundWindow(hwnd)
    focused = _foreground_hwnd(user32) == int(hwnd)
    if not was_foreground and focused:
        time.sleep(0.1)
    return focused


if _IS_WIN:
    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wt.LONG),
            ("dy", wt.LONG),
            ("mouseData", wt.DWORD),
            ("dwFlags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
        ]

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wt.WORD),
            ("wScan", wt.WORD),
            ("dwFlags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
        ]

    class _HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", wt.DWORD),
            ("wParamL", wt.WORD),
            ("wParamH", wt.WORD),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]

    class _INPUT(ctypes.Structure):
        _fields_ = [("type", wt.DWORD), ("u", _INPUT_UNION)]

    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wt.DWORD),
            ("biWidth", wt.LONG),
            ("biHeight", wt.LONG),
            ("biPlanes", wt.WORD),
            ("biBitCount", wt.WORD),
            ("biCompression", wt.DWORD),
            ("biSizeImage", wt.DWORD),
            ("biXPelsPerMeter", wt.LONG),
            ("biYPelsPerMeter", wt.LONG),
            ("biClrUsed", wt.DWORD),
            ("biClrImportant", wt.DWORD),
        ]

    class _BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]


def _send_vk(vk: int, key_up: bool = False) -> None:
    flags = _KEYEVENTF_KEYUP if key_up else 0
    inp = _INPUT(type=_INPUT_KEYBOARD, u=_INPUT_UNION(ki=_KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=None)))
    sent = ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))
    if sent != 1:
        raise RuntimeError(f"SendInput(vk=0x{vk:02X}) 失败，返回 {sent}")


def _utf16_units(text: str) -> list[int]:
    """把 Python str 转成 UTF-16LE 码元序列（正确处理 emoji 等非 BMP 字符）。"""
    raw = text.encode("utf-16-le", errors="surrogatepass")
    return [raw[i] | (raw[i + 1] << 8) for i in range(0, len(raw), 2)]


def _send_mouse_button(flags_down: int, flags_up: int) -> None:
    """通过 SendInput 发送鼠标按键；失败时回退旧 mouse_event。"""
    def _mk(flags: int) -> Any:
        return _INPUT(
            type=0,  # INPUT_MOUSE
            u=_INPUT_UNION(mi=_MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=flags, time=0, dwExtraInfo=None)),
        )

    arr = (_INPUT * 2)(_mk(flags_down), _mk(flags_up))
    sent = ctypes.windll.user32.SendInput(2, arr, ctypes.sizeof(_INPUT))
    if sent != 2:
        user32 = ctypes.windll.user32
        user32.mouse_event(flags_down, 0, 0, 0, 0)
        user32.mouse_event(flags_up, 0, 0, 0, 0)


def _send_unicode_units(units: list[int]) -> None:

    if not units:
        return
    inputs: list[Any] = []
    for unit in units:
        inputs.append(_INPUT(type=_INPUT_KEYBOARD, u=_INPUT_UNION(ki=_KEYBDINPUT(wVk=0, wScan=unit, dwFlags=_KEYEVENTF_UNICODE, time=0, dwExtraInfo=None))))
        inputs.append(_INPUT(type=_INPUT_KEYBOARD, u=_INPUT_UNION(ki=_KEYBDINPUT(wVk=0, wScan=unit, dwFlags=_KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP, time=0, dwExtraInfo=None))))
    arr = (_INPUT * len(inputs))(*inputs)
    sent = ctypes.windll.user32.SendInput(len(inputs), arr, ctypes.sizeof(_INPUT))
    if sent != len(inputs):
        raise RuntimeError(f"SendInput(unicode) 失败，返回 {sent}/{len(inputs)}")


def _send_unicode_char(ch: str) -> None:
    _send_unicode_units(_utf16_units(ch))


def _color_match_ratio(rgb: bytes, color: str | list[int], tol: int = 50) -> float:
    """计算 RGB 像素流中匹配目标颜色的占比（0.0~1.0）。支持命名色（red/green/blue/yellow/white/black）、#RRGGBB 或 [R,G,B]。"""
    total = len(rgb) // 3
    if total <= 0:
        return 0.0
    if isinstance(color, str):
        key = color.strip().lower()
        if key == "red":
            # 红色语义：R 明显高于 G 和 B（适配红字 ▲ NG、红灯等）
            hit = sum(1 for i in range(0, total * 3, 3) if rgb[i] >= 150 and rgb[i] - rgb[i + 1] >= 60 and rgb[i] - rgb[i + 2] >= 60)
            return hit / total
        if key == "green":
            hit = sum(1 for i in range(0, total * 3, 3) if rgb[i + 1] >= 110 and rgb[i + 1] - rgb[i] >= 35 and rgb[i + 1] - rgb[i + 2] >= 35)
            return hit / total
        if key == "blue":
            hit = sum(1 for i in range(0, total * 3, 3) if rgb[i + 2] >= 120 and rgb[i + 2] - rgb[i] >= 45 and rgb[i + 2] - rgb[i + 1] >= 30)
            return hit / total
        if key == "yellow":
            hit = sum(1 for i in range(0, total * 3, 3) if rgb[i] >= 160 and rgb[i + 1] >= 150 and rgb[i + 2] <= 110)
            return hit / total
        if key == "white":
            hit = sum(1 for i in range(0, total * 3, 3) if rgb[i] >= 220 and rgb[i + 1] >= 220 and rgb[i + 2] >= 220)
            return hit / total
        if key == "black":
            hit = sum(1 for i in range(0, total * 3, 3) if rgb[i] <= 40 and rgb[i + 1] <= 40 and rgb[i + 2] <= 40)
            return hit / total
        if key.startswith("#") and len(key) == 7:
            tr, tg, tb = int(key[1:3], 16), int(key[3:5], 16), int(key[5:7], 16)
        else:
            raise ValueError(f"不支持的颜色定义: {color!r}")
    elif isinstance(color, (list, tuple)) and len(color) == 3:
        tr, tg, tb = int(color[0]), int(color[1]), int(color[2])
    else:
        raise ValueError(f"不支持的颜色定义: {color!r}")
    hit = sum(
        1 for i in range(0, total * 3, 3)
        if abs(rgb[i] - tr) <= tol and abs(rgb[i + 1] - tg) <= tol and abs(rgb[i + 2] - tb) <= tol
    )
    return hit / total


def _draw_rect_rgb(rgb: bytes, width: int, height: int, x: int, y: int, w: int, h: int, color: tuple[int, int, int], thickness: int = 3) -> bytes:
    """在纯 RGB 字节流上绘制矩形 ROI 标记框（零第三方依赖）。"""
    buf = bytearray(rgb)
    x0 = max(0, x)
    y0 = max(0, y)
    x1 = min(width - 1, x + max(1, w) - 1)
    y1 = min(height - 1, y + max(1, h) - 1)
    if x1 <= x0 or y1 <= y0:
        return rgb
    r, g, b = color
    t = max(1, thickness)
    for dy in range(t):
        for py in (y0 + dy, y1 - dy):
            if 0 <= py < height:
                row_off = py * width * 3
                for px in range(x0, x1 + 1):
                    idx = row_off + px * 3
                    buf[idx] = r
                    buf[idx + 1] = g
                    buf[idx + 2] = b
    for dx in range(t):
        for px in (x0 + dx, x1 - dx):
            if 0 <= px < width:
                for py in range(y0, y1 + 1):
                    idx = (py * width + px) * 3
                    buf[idx] = r
                    buf[idx + 1] = g
                    buf[idx + 2] = b
    return bytes(buf)


def _capture_annotated_window_png(ctx: Any, params: dict[str, Any], rx: int, ry: int, rw: int, rh: int, passed: bool) -> bytes | None:
    win = _target_window(ctx, params)
    if not win:
        return None
    wx, wy, ww, wh = int(win["x"]), int(win["y"]), int(win["width"]), int(win["height"])
    cw, ch, full_rgb = capture_region_rgb(wx, wy, ww, wh)
    color = (22, 163, 74) if passed else (239, 68, 68)  # 绿框=PASS / 红框=FAIL
    marked = _draw_rect_rgb(full_rgb, cw, ch, rx - wx, ry - wy, rw, rh, color, thickness=3)
    return _encode_rgb_png(cw, ch, marked)


def _region_diff_stats(
    rgb_a: bytes,
    rgb_b: bytes,
    width: int,
    height: int,
    pixel_tol: int = 18,
    *,
    collect_bbox: bool = True,
) -> tuple[float, tuple[int, int, int, int] | None]:
    """比较两帧 RGB。

    先做整帧字节相等短路，再逐行字节相等跳过未变化行，仅对变化行做
    带容差的逐像素统计；返回 (变化像素占比, 变化边界框[x,y,w,h]或 None)。
    """
    expected = width * height * 3
    if width <= 0 or height <= 0 or len(rgb_a) != expected or len(rgb_b) != expected:
        raise ValueError(f"帧尺寸不一致或无效: {width}x{height}, {len(rgb_a)} vs {len(rgb_b)} bytes")
    if rgb_a == rgb_b:
        return 0.0, None
    stride = width * 3
    changed = 0
    min_x, min_y = width, height
    max_x, max_y = -1, -1
    for y in range(height):
        s = y * stride
        row_a = rgb_a[s : s + stride]
        row_b = rgb_b[s : s + stride]
        if row_a == row_b:
            continue
        row_changed = 0
        first_x = -1
        last_x = -1
        for x in range(width):
            i = x * 3
            if (
                abs(row_a[i] - row_b[i]) > pixel_tol
                or abs(row_a[i + 1] - row_b[i + 1]) > pixel_tol
                or abs(row_a[i + 2] - row_b[i + 2]) > pixel_tol
            ):
                row_changed += 1
                if first_x < 0:
                    first_x = x
                last_x = x
        if row_changed:
            changed += row_changed
            if collect_bbox:
                if first_x < min_x:
                    min_x = first_x
                if last_x > max_x:
                    max_x = last_x
                if y < min_y:
                    min_y = y
                max_y = y
    total = width * height
    ratio = changed / total if total else 0.0
    bbox = (min_x, min_y, max_x - min_x + 1, max_y - min_y + 1) if (changed and collect_bbox) else None
    return ratio, bbox


def _region_diff_ratio(rgb_a: bytes, rgb_b: bytes, pixel_tol: int = 18, width: int = 0) -> float:
    """计算两帧等尺寸 RGB 区域中发生显著变化的像素占比（0.0~1.0）。

    兼容旧调用：未传 width 且长度不等时退回到按最小长度逐像素统计。
    """
    if width > 0 and len(rgb_a) == len(rgb_b):
        total = len(rgb_a) // 3
        if total > 0 and total % width == 0:
            ratio, _ = _region_diff_stats(rgb_a, rgb_b, width, total // width, pixel_tol, collect_bbox=False)
            return ratio
    total = min(len(rgb_a), len(rgb_b)) // 3
    if total <= 0:
        return 0.0
    span = total * 3
    if len(rgb_a) >= span and len(rgb_b) >= span and rgb_a[:span] == rgb_b[:span]:
        return 0.0
    changed = sum(
        1 for i in range(0, span, 3)
        if max(abs(rgb_a[i] - rgb_b[i]), abs(rgb_a[i + 1] - rgb_b[i + 1]), abs(rgb_a[i + 2] - rgb_b[i + 2])) > pixel_tol
    )
    return changed / total


def _bgra_to_rgb(bgra: bytes, width: int, height: int) -> bytes:
    rgb = bytearray(width * height * 3)
    rgb[0::3] = bgra[2::4]
    rgb[1::3] = bgra[1::4]
    rgb[2::3] = bgra[0::4]
    return bytes(rgb)


def capture_region_rgb(x: int = 0, y: int = 0, width: int = 0, height: int = 0) -> tuple[int, int, bytes]:
    _require_win()
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    if width <= 0 or height <= 0:
        width = int(user32.GetSystemMetrics(0))
        height = int(user32.GetSystemMetrics(1))
        x, y = 0, 0
    else:
        # 裁剪到虚拟桌面范围，避免窗口部分移出屏幕时取到黑边或无效区域
        vx, vy = int(user32.GetSystemMetrics(76)), int(user32.GetSystemMetrics(77))
        vw, vh = int(user32.GetSystemMetrics(78)), int(user32.GetSystemMetrics(79))
        if vw > 0 and vh > 0:
            x0, y0 = max(x, vx), max(y, vy)
            x1, y1 = min(x + width, vx + vw), min(y + height, vy + vh)
            if x1 <= x0 or y1 <= y0:
                raise ValueError(f"截图区域超出虚拟桌面范围: ({x},{y},{width},{height})")
            x, y, width, height = x0, y0, x1 - x0, y1 - y0
    hdc_src = user32.GetDC(0)
    hdc_mem = gdi32.CreateCompatibleDC(hdc_src)
    hbmp = gdi32.CreateCompatibleBitmap(hdc_src, width, height)
    old = gdi32.SelectObject(hdc_mem, hbmp)
    try:
        gdi32.BitBlt(hdc_mem, 0, 0, width, height, hdc_src, x, y, _SRCCOPY)
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height  # top-down
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0
        buf = ctypes.create_string_buffer(width * height * 4)
        gdi32.GetDIBits(hdc_mem, hbmp, 0, height, ctypes.cast(buf, ctypes.c_void_p), ctypes.byref(bmi), _DIB_RGB_COLORS)
        return width, height, _bgra_to_rgb(buf.raw, width, height)
    finally:
        gdi32.SelectObject(hdc_mem, old)
        gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(0, hdc_src)


def capture_window_rgb(hwnd: int, *, render_full_content: bool = True) -> tuple[int, int, bytes]:
    """PrintWindow 抓取指定窗口（可抓被遮挡窗口）。GPU/Chromium 窗口可能返回黑帧，调用方需按需回退屏幕截图。"""
    _require_win()
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    rect = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    width = max(1, int(rect.right - rect.left))
    height = max(1, int(rect.bottom - rect.top))
    hdc_src = user32.GetWindowDC(hwnd)
    hdc_mem = gdi32.CreateCompatibleDC(hdc_src)
    hbmp = gdi32.CreateCompatibleBitmap(hdc_src, width, height)
    old = gdi32.SelectObject(hdc_mem, hbmp)
    try:
        flags = 0x00000002 if render_full_content else 0  # PW_RENDERFULLCONTENT
        ok = user32.PrintWindow(hwnd, hdc_mem, flags)
        if not ok:
            raise RuntimeError(f"PrintWindow 失败: hwnd={hwnd}")
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0
        buf = ctypes.create_string_buffer(width * height * 4)
        gdi32.GetDIBits(hdc_mem, hbmp, 0, height, ctypes.cast(buf, ctypes.c_void_p), ctypes.byref(bmi), _DIB_RGB_COLORS)
        return width, height, _bgra_to_rgb(buf.raw, width, height)
    finally:
        gdi32.SelectObject(hdc_mem, old)
        gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(hwnd, hdc_src)


def capture_region_png(path: Path, x: int = 0, y: int = 0, width: int = 0, height: int = 0) -> tuple[int, int]:
    width, height, rgb = capture_region_rgb(x, y, width, height)
    _write_rgb_png(path, width, height, rgb)
    return width, height


def _target_window(ctx: Any, params: dict[str, Any]) -> dict[str, Any] | None:
    """解析步骤目标窗口：优先显式 window_title，其次资源缓存 hwnd/窗口标题。"""
    wt_q = str(params.get("window_title") or params.get("title") or "")
    if wt_q:
        return find_window(wt_q)
    res_obj = ctx.resources.get(str(params.get("resource") or "default")) if ctx else None
    if isinstance(res_obj, DesktopResource):
        return res_obj.resolve_window()
    return None


class DesktopResource(ResourcePlugin):
    resource_type = "desktop"
    display_name = "桌面 GUI 自动化 (Computer-Use)"
    description = "零第三方依赖的 Windows 桌面通用自动化资源（窗口、鼠标、键盘、截图）"
    exclusive = True
    config_schema = {
        "type": "object",
        "properties": {
            "window_title": {"type": "string", "title": "默认目标窗口标题(关键词或正则)", "default": ""},
            "dpi_aware": {"type": "boolean", "title": "启用 DPI 感知坐标", "default": True},
            "auto_lock_input": {"type": "boolean", "title": "连接后自动锁定物理键鼠（物理 ESC 紧急解锁）", "default": False},
            "input_lock_max_duration_s": {"type": "number", "title": "自动锁定最长秒数（0 不限）", "default": 1800},
        },
    }

    def __init__(self) -> None:
        self.window_title: str = ""
        self.active_hwnd: int = 0
        self.auto_lock_input: bool = False

    def connect(self, config: dict[str, Any]) -> None:
        _require_win()
        if bool(config.get("dpi_aware", True)):
            _set_dpi_awareness()
        self.window_title = str(config.get("window_title") or "")
        if self.window_title:
            win = find_window(self.window_title)
            self.active_hwnd = int(win["hwnd"]) if win else 0
        self.auto_lock_input = bool(config.get("auto_lock_input", False))
        if self.auto_lock_input:
            lr = InputLockManager.get().lock(
                owner=self,
                max_duration_s=float(config.get("input_lock_max_duration_s", 1800)),
            )
            if not lr.get("ok"):
                raise RuntimeError(f"desktop 自动锁定输入失败: {lr.get('error', '未知错误')}")

    def disconnect(self) -> None:
        # 任何退出路径（正常结束/异常/取消）都兜底恢复物理输入
        try:
            InputLockManager.get().unlock(reason="disconnect", owner=self)
        except Exception:
            pass
        self.active_hwnd = 0

    def identity(self) -> dict[str, Any]:
        return {"resource_type": "desktop", "window_title": self.window_title, "active_hwnd": self.active_hwnd}

    def resolve_window(self, title: str = "") -> dict[str, Any] | None:
        """优先复用已绑定的 hwnd（避免同名窗口反复枚举时切换目标），失效再重新按标题查找。"""
        user32 = ctypes.windll.user32
        q = title or self.window_title
        if q and not title and self.active_hwnd and user32.IsWindow(self.active_hwnd):
            entry = _window_entry(self.active_hwnd)
            if entry:
                return entry
        if q:
            win = find_window(q)
            if win:
                self.active_hwnd = int(win["hwnd"])
            return win
        if self.active_hwnd and user32.IsWindow(self.active_hwnd):
            return _window_entry(self.active_hwnd)
        return None


class DesktopListWindowsStep(StepPlugin):
    action = "desktop.list_windows"
    group = "桌面自动化"
    label = "枚举可见窗口"
    color = "#6366f1"
    lane = "channel"
    params_schema = {
        "type": "object",
        "properties": {
            "filter": {"type": "string", "title": "标题过滤关键词/正则", "default": ""},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.perf_counter()
        wins = list_visible_windows(str(params.get("filter") or ""))
        return StepResult(
            ok=True,
            passed=True,
            actual=f"{len(wins)} 个窗口",
            duration_ms=(time.perf_counter() - t0) * 1000,
            output_var=wins,
            meta={"windows": wins[:30]},
        )


class DesktopLaunchAppStep(StepPlugin):
    action = "desktop.launch_app"
    group = "桌面自动化"
    label = "启动桌面应用"
    color = "#4f46e5"
    lane = "channel"
    params_schema = {
        "type": "object",
        "properties": {
            "exe_path": {"type": "string", "title": "可执行文件路径"},
            "args": {"type": "array", "title": "启动参数", "items": {"type": "string"}, "default": []},
            "wait_title": {"type": "string", "title": "等待出现的窗口标题", "default": ""},
            "timeout_s": {"type": "number", "title": "等待超时(秒)", "default": 15.0},
            "reuse_if_running": {"type": "boolean", "title": "窗口已存在时复用，避免重复启动", "default": True},
        },
        "required": ["exe_path"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        _require_win()
        t0 = time.perf_counter()
        exe = Path(str(params["exe_path"]))
        if not exe.is_file():
            return StepResult(ok=False, passed=False, error=f"程序不存在: {exe}")
        wait_title = str(params.get("wait_title") or "")
        if wait_title and bool(params.get("reuse_if_running", True)):
            existing = find_window(wait_title)
            if existing:
                focus_window_by_hwnd(int(existing["hwnd"]))
                return StepResult(
                    ok=True,
                    passed=True,
                    actual=f"复用已运行窗口 · {existing['title']}",
                    duration_ms=(time.perf_counter() - t0) * 1000,
                    output_var=int(existing["hwnd"]),
                    meta={"reused": True, "window": existing},
                )
        cmd = [str(exe)] + [str(a) for a in (params.get("args") or [])]
        proc = subprocess.Popen(cmd, cwd=str(exe.parent))
        win = None
        if wait_title:
            deadline = time.time() + float(params.get("timeout_s", 15.0))
            while time.time() < deadline:
                win = find_window(wait_title)
                if win:
                    break
                time.sleep(0.3)
            if not win:
                return StepResult(ok=False, passed=False, error=f"等待窗口 {wait_title!r} 超时", duration_ms=(time.perf_counter() - t0) * 1000)
        return StepResult(
            ok=True,
            passed=True,
            actual=f"PID={proc.pid}" + (f" · {win['title']}" if win else ""),
            duration_ms=(time.perf_counter() - t0) * 1000,
            output_var={"pid": proc.pid, "window": win},
        )


class DesktopFocusWindowStep(StepPlugin):
    action = "desktop.focus_window"
    group = "桌面自动化"
    label = "激活并置顶窗口"
    color = "#4338ca"
    lane = "channel"
    params_schema = {
        "type": "object",
        "properties": {
            "title": {"type": "string", "title": "窗口标题关键词/正则"},
            "timeout_s": {"type": "number", "title": "等待超时(秒)", "default": 5.0},
        },
        "required": ["title"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.perf_counter()
        title = str(params["title"])
        deadline = time.time() + float(params.get("timeout_s", 5.0))
        win = None
        while time.time() < deadline:
            win = find_window(title)
            if win:
                break
            time.sleep(0.25)
        if not win:
            return StepResult(ok=False, passed=False, error=f"未找到窗口: {title!r}", duration_ms=(time.perf_counter() - t0) * 1000)
        focus_window_by_hwnd(int(win["hwnd"]))
        return StepResult(ok=True, passed=True, actual=win["title"], duration_ms=(time.perf_counter() - t0) * 1000, output_var=win)


class DesktopClickStep(StepPlugin):
    action = "desktop.click"
    group = "桌面自动化"
    label = "鼠标点击"
    color = "#7c3aed"
    lane = "channel"
    params_schema = {
        "type": "object",
        "properties": {
            "x": {"type": "integer", "title": "X 坐标"},
            "y": {"type": "integer", "title": "Y 坐标"},
            "proportional": {"type": "boolean", "title": "按窗口百分比坐标(x/y传0~1000‰，需填window_title)", "default": False},
            "button": {"type": "string", "title": "按键", "enum": ["left", "right", "double"], "default": "left"},
            "window_title": {"type": "string", "title": "相对窗口标题(留空为屏幕绝对坐标)", "default": ""},
        },
        "required": ["x", "y"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        _require_win()
        t0 = time.perf_counter()
        tx, ty = int(params["x"]), int(params["y"])
        win = _target_window(ctx, params)
        wt_q = str(params.get("window_title") or "")
        if win is None:
            res_obj = ctx.resources.get(str(params.get("resource") or "default"))
            has_title = bool(wt_q) or (isinstance(res_obj, DesktopResource) and bool(res_obj.window_title or res_obj.active_hwnd))
            if has_title:
                return StepResult(ok=False, passed=False, error=f"未找到相对窗口: {wt_q or res_obj.window_title!r}")
        if win is not None:
            hwnd = int(win["hwnd"])
            focus_window_by_hwnd(hwnd)
            # 置顶后重取一次矩形，防止恢复最小化窗口后尺寸过期
            refreshed = _window_entry(hwnd)
            if refreshed:
                win = refreshed
            if bool(params.get("proportional", False)):
                tx = int(win["x"]) + int(round(int(win["width"]) * (tx / 1000.0)))
                ty = int(win["y"]) + int(round(int(win["height"]) * (ty / 1000.0)))
            else:
                tx += int(win["x"])
                ty += int(win["y"])
        user32 = ctypes.windll.user32
        user32.SetCursorPos(tx, ty)
        time.sleep(0.05)
        btn = str(params.get("button") or "left")
        if btn == "right":
            _send_mouse_button(_MOUSEEVENTF_RIGHTDOWN, _MOUSEEVENTF_RIGHTUP)
        elif btn == "double":
            for _ in range(2):
                _send_mouse_button(_MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP)
                time.sleep(0.05)
        else:
            _send_mouse_button(_MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP)
        return StepResult(
            ok=True,
            passed=True,
            actual=f"{btn}@({tx},{ty})",
            duration_ms=(time.perf_counter() - t0) * 1000,
            meta={"x": tx, "y": ty, "button": btn, "window": win},
        )


class DesktopTypeTextStep(StepPlugin):
    action = "desktop.type_text"
    group = "桌面自动化"
    label = "输入文本(支持中文)"
    color = "#8b5cf6"
    lane = "channel"
    params_schema = {
        "type": "object",
        "properties": {
            "text": {"type": "string", "title": "要输入的文本"},
            "press_enter": {"type": "boolean", "title": "输入后按回车", "default": False},
            "interval_ms": {"type": "integer", "title": "分批输入间隔(ms)", "default": 5},
        },
        "required": ["text"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        _require_win()
        t0 = time.perf_counter()
        text = str(params["text"])
        units = _utf16_units(text)
        chunk_size = 32
        interval_s = max(0, int(params.get("interval_ms", 5))) / 1000.0
        for start in range(0, len(units), chunk_size):
            _send_unicode_units(units[start : start + chunk_size])
            if start + chunk_size < len(units) and interval_s > 0:
                time.sleep(interval_s)
        if bool(params.get("press_enter", False)):
            _send_vk(_VK_MAP["enter"], False)
            _send_vk(_VK_MAP["enter"], True)
        return StepResult(
            ok=True,
            passed=True,
            actual=f"{len(text)} 字符",
            duration_ms=(time.perf_counter() - t0) * 1000,
            meta={"text_length": len(text), "utf16_units": len(units)},
        )


class DesktopHotkeyStep(StepPlugin):
    action = "desktop.hotkey"
    group = "桌面自动化"
    label = "发送组合键"
    color = "#9333ea"
    lane = "channel"
    params_schema = {
        "type": "object",
        "properties": {
            "keys": {"type": "string", "title": "组合键(如 ctrl+s / enter / alt+f4)"},
        },
        "required": ["keys"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        _require_win()
        t0 = time.perf_counter()
        parts = [p.strip().lower() for p in str(params["keys"]).split("+") if p.strip()]
        vks: list[int] = []
        for p in parts:
            if p in _VK_MAP:
                vks.append(_VK_MAP[p])
            elif len(p) == 1 and p.isalnum():
                vks.append(ord(p.upper()))
            else:
                return StepResult(ok=False, passed=False, error=f"不支持的按键: {p!r}")
        for vk in vks:
            _send_vk(vk, False)
        time.sleep(0.05)
        for vk in reversed(vks):
            _send_vk(vk, True)
        return StepResult(ok=True, passed=True, actual=str(params["keys"]), duration_ms=(time.perf_counter() - t0) * 1000)


class DesktopScreenshotStep(StepPlugin):
    action = "desktop.screenshot"
    group = "桌面自动化"
    label = "抓取桌面/窗口截图"
    color = "#6d28d9"
    lane = "channel"
    params_schema = {
        "type": "object",
        "properties": {
            "window_title": {"type": "string", "title": "窗口标题(留空抓全屏)", "default": ""},
            "name": {"type": "string", "title": "附件名称", "default": "desktop_shot"},
            "capture_method": {"type": "string", "title": "抓取方式(screen=屏幕可见区域 / printwindow=可抓被遮挡窗口)", "enum": ["screen", "printwindow"], "default": "screen"},
            "focus": {"type": "boolean", "title": "抓取前自动激活窗口", "default": True},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        _require_win()
        t0 = time.perf_counter()
        win = _target_window(ctx, params)
        wt_q = str(params.get("window_title") or "")
        if win is None and wt_q:
            return StepResult(ok=False, passed=False, error=f"未找到窗口: {wt_q!r}")
        x = y = w = h = 0
        hwnd = 0
        focused = False
        method = str(params.get("capture_method") or "screen").lower()
        if win:
            hwnd = int(win["hwnd"])
            if bool(params.get("focus", True)):
                focused = focus_window_by_hwnd(hwnd)
                refreshed = _window_entry(hwnd)
                if refreshed:
                    win = refreshed
            x, y, w, h = int(win["x"]), int(win["y"]), int(win["width"]), int(win["height"])
        used_method = "screen"
        if hwnd and method == "printwindow":
            try:
                cw, ch, rgb = capture_window_rgb(hwnd)
                used_method = "printwindow"
            except Exception:
                cw, ch, rgb = capture_region_rgb(x, y, w, h)
        else:
            cw, ch, rgb = capture_region_rgb(x, y, w, h)
        data = _encode_rgb_png(cw, ch, rgb)
        out_name = f"{params.get('name') or 'desktop_shot'}_{int(time.time()*1000)}.png"
        att = Attachment(name=out_name, content_type="image/png", content=data)
        return StepResult(
            ok=True,
            passed=True,
            actual=f"{cw}x{ch} ({len(data)} B PNG)",
            duration_ms=(time.perf_counter() - t0) * 1000,
            attachments=[att],
            meta={
                "width": cw,
                "height": ch,
                "bytes": len(data),
                "rect": [x if used_method == "screen" else 0, y if used_method == "screen" else 0, cw, ch],
                "capture_method": used_method,
                "focused": focused,
                "window": win,
            },
        )


def _resolve_region(ctx: Any, params: dict[str, Any]) -> tuple[int, int, int, int]:
    """解析窗口相对/百分比区域坐标 (x, y, width, height) -> 屏幕物理像素坐标。"""
    x = int(params.get("x", 0))
    y = int(params.get("y", 0))
    w = int(params.get("width", 0))
    h = int(params.get("height", 0))
    win = _target_window(ctx, params)
    if win is None:
        wt_q = str(params.get("window_title") or "")
        res_obj = ctx.resources.get(str(params.get("resource") or "default")) if ctx else None
        has_title = bool(wt_q) or (isinstance(res_obj, DesktopResource) and bool(res_obj.window_title or res_obj.active_hwnd))
        if has_title:
            raise RuntimeError(f"未找到窗口: {wt_q or res_obj.window_title!r}")
    if win is not None:
        if bool(params.get("focus", True)):
            focus_window_by_hwnd(int(win["hwnd"]))
            refreshed = _window_entry(int(win["hwnd"]))
            if refreshed:
                win = refreshed
        wx, wy, ww, wh = int(win["x"]), int(win["y"]), int(win["width"]), int(win["height"])
        if w <= 0 or h <= 0:
            return wx, wy, ww, wh
        if bool(params.get("proportional", False)):
            rx = wx + int(round(ww * (x / 1000.0)))
            ry = wy + int(round(wh * (y / 1000.0)))
            rw = max(1, int(round(ww * (w / 1000.0))))
            rh = max(1, int(round(wh * (h / 1000.0))))
            return rx, ry, rw, rh
        return wx + x, wy + y, w, h
    return x, y, w, h


class DesktopSnapshotRegionStep(StepPlugin):
    action = "desktop.snapshot_region"
    group = "桌面自动化"
    label = "保存区域画面快照"
    description = "抓取指定屏幕/窗口区域的像素快照存入 ctx.snapshots，供后续 desktop.assert_region_changed 对比。"
    color = "#7c3aed"
    lane = "channel"
    params_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "快照名", "default": "region_base"},
            "window_title": {"type": "string", "title": "相对窗口标题", "default": ""},
            "x": {"type": "integer", "title": "X", "default": 0},
            "y": {"type": "integer", "title": "Y", "default": 0},
            "width": {"type": "integer", "title": "宽度(0=整窗)", "default": 0},
            "height": {"type": "integer", "title": "高度(0=整窗)", "default": 0},
            "proportional": {"type": "boolean", "title": "使用窗口千分比坐标(0~1000‰)", "default": False},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        _require_win()
        t0 = time.perf_counter()
        name = str(params.get("name") or "region_base")
        rx, ry, rw, rh = _resolve_region(ctx, params)
        cw, ch, rgb = capture_region_rgb(rx, ry, rw, rh)
        ctx.snapshots[name] = {"width": cw, "height": ch, "rgb": rgb, "rect": (rx, ry, cw, ch)}
        return StepResult(
            ok=True,
            passed=True,
            actual=f"saved {name}: {cw}x{ch} @ ({rx},{ry})",
            duration_ms=(time.perf_counter() - t0) * 1000,
            meta={"rect": [rx, ry, cw, ch], "size": [cw, ch]},
        )


class DesktopAssertRegionChangedStep(StepPlugin):
    action = "desktop.assert_region_changed"
    group = "桌面自动化"
    label = "断言区域画面变化"
    description = "与 desktop.snapshot_region 保存的基准画面对比变化像素占比，支持断言“应变化”或“应不变”。"
    color = "#059669"
    lane = "channel"
    params_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "对比基准快照名", "default": "region_base"},
            "window_title": {"type": "string", "title": "相对窗口标题", "default": ""},
            "x": {"type": "integer", "title": "X", "default": 0},
            "y": {"type": "integer", "title": "Y", "default": 0},
            "width": {"type": "integer", "title": "宽度(0=整窗)", "default": 0},
            "height": {"type": "integer", "title": "高度(0=整窗)", "default": 0},
            "proportional": {"type": "boolean", "title": "使用窗口千分比坐标(0~1000‰)", "default": False},
            "expect_changed": {"type": "boolean", "title": "true=期望发生变化 / false=期望保持不变", "default": True},
            "min_diff_ratio": {"type": "number", "title": "最小变化占比(0~1)", "default": 0.005},
            "max_diff_ratio": {"type": "number", "title": "期望不变时的最大允许占比(0~1)", "default": 0.005},
            "pixel_tol": {"type": "integer", "title": "单像素通道容差", "default": 18},
            "attach_crop": {"type": "boolean", "title": "是否附带当前区域裁剪 PNG", "default": False},
            "annotate_window": {"type": "boolean", "title": "是否在整窗截图上绘制 ROI 标记框（失败时默认开启）", "default": True},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        _require_win()
        t0 = time.perf_counter()
        name = str(params.get("name") or "region_base")
        base = ctx.snapshots.get(name)
        if not isinstance(base, dict) or "rgb" not in base:
            return StepResult(ok=False, passed=False, error=f"未找到区域快照: {name!r}")
        if params.get("width", 0) in (0, None) and params.get("height", 0) in (0, None) and base.get("rect"):
            rx, ry, rw, rh = base["rect"]
        else:
            rx, ry, rw, rh = _resolve_region(ctx, params)
        cw, ch, rgb = capture_region_rgb(rx, ry, rw, rh)
        base_w = int(base.get("width") or 0)
        base_h = int(base.get("height") or 0)
        if base_w and base_h and (cw, ch) != (base_w, base_h):
            return StepResult(
                ok=False,
                passed=False,
                actual=f"size changed {base_w}x{base_h}->{cw}x{ch}",
                error=f"区域尺寸变化 ({base_w}x{base_h} -> {cw}x{ch})，无法进行像素对比",
                duration_ms=(time.perf_counter() - t0) * 1000,
                meta={"base_size": [base_w, base_h], "current_size": [cw, ch]},
            )
        diff, changed_bbox = _region_diff_stats(
            base["rgb"], rgb, cw, ch, pixel_tol=int(params.get("pixel_tol", 18))
        )
        expect_changed = bool(params.get("expect_changed", True))
        min_d = float(params.get("min_diff_ratio", 0.005))
        max_d = float(params.get("max_diff_ratio", 0.005))
        passed = (diff >= min_d) if expect_changed else (diff <= max_d)
        err = ""
        if not passed:
            if expect_changed:
                err = f"区域未发生足够变化: 实际 {diff*100:.2f}% < 阈值 {min_d*100:.2f}%"
            else:
                err = f"区域发生意外变化: 实际 {diff*100:.2f}% > 阈值 {max_d*100:.2f}%"
        atts: list[Attachment] = []
        if (not passed) or bool(params.get("attach_crop", False)):
            atts.append(Attachment(name=f"diff_{name}.png", content_type="image/png", content=_encode_rgb_png(cw, ch, rgb)))
        if ((not passed) and bool(params.get("annotate_window", True))) or (bool(params.get("attach_crop", False)) and bool(params.get("annotate_window", True))):
            ann = _capture_annotated_window_png(ctx, params, rx, ry, rw, rh, passed)
            if ann:
                atts.append(Attachment(name=f"roi_diff_{name}.png", content_type="image/png", content=ann))
        bbox_text = f" bbox={list(changed_bbox)}" if changed_bbox else ""
        return StepResult(
            ok=True,
            passed=passed,
            actual=f"diff={diff*100:.2f}% ({cw}x{ch}){bbox_text}",
            error=err,
            duration_ms=(time.perf_counter() - t0) * 1000,
            output_var=round(diff, 6),
            metrics={"diff_ratio": round(diff, 6)},
            attachments=atts,
            meta={
                "diff_ratio": round(diff, 6),
                "changed_bbox": list(changed_bbox) if changed_bbox else None,
                "base_size": [base_w, base_h],
                "current_size": [cw, ch],
                "rect": [rx, ry, cw, ch],
            },
        )


class DesktopAssertRegionColorStep(StepPlugin):
    action = "desktop.assert_region_color"
    group = "桌面自动化"
    label = "断言区域颜色占比"
    description = "检测指定区域内目标颜色（red/green/blue/yellow/white/black/#RRGGBB）的像素占比，可用于自动识别 OK/NG 红绿角标与状态灯。"
    color = "#db2777"
    lane = "channel"
    params_schema = {
        "type": "object",
        "properties": {
            "window_title": {"type": "string", "title": "相对窗口标题", "default": ""},
            "x": {"type": "integer", "title": "X", "default": 0},
            "y": {"type": "integer", "title": "Y", "default": 0},
            "width": {"type": "integer", "title": "宽度", "default": 100},
            "height": {"type": "integer", "title": "高度", "default": 60},
            "proportional": {"type": "boolean", "title": "使用窗口千分比坐标(0~1000‰)", "default": False},
            "color": {"title": "目标颜色(red/green/blue/yellow/white/black/#RRGGBB)", "default": "red"},
            "tol": {"type": "integer", "title": "颜色容差(用于 #RRGGBB/[R,G,B])", "default": 50},
            "min_ratio": {"type": "number", "title": "最小占比(可选，0~1)"},
            "max_ratio": {"type": "number", "title": "最大占比(可选，0~1)"},
            "attach_crop": {"type": "boolean", "title": "是否附带区域裁剪 PNG", "default": False},
            "annotate_window": {"type": "boolean", "title": "是否在整窗截图上绘制 ROI 标记框（失败时默认开启）", "default": True},
        },
        "required": ["color"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        _require_win()
        t0 = time.perf_counter()
        rx, ry, rw, rh = _resolve_region(ctx, params)
        cw, ch, rgb = capture_region_rgb(rx, ry, rw, rh)
        color = params.get("color", "red")
        ratio = _color_match_ratio(rgb, color, tol=int(params.get("tol", 50)))
        min_r = float(params["min_ratio"]) if params.get("min_ratio") not in (None, "") else None
        max_r = float(params["max_ratio"]) if params.get("max_ratio") not in (None, "") else None
        errs: list[str] = []
        if min_r is not None and ratio < min_r:
            errs.append(f"{color} 占比 {ratio*100:.2f}% < 最小期望 {min_r*100:.2f}%")
        if max_r is not None and ratio > max_r:
            errs.append(f"{color} 占比 {ratio*100:.2f}% > 最大允许 {max_r*100:.2f}%")
        passed = not errs
        atts: list[Attachment] = []
        if (not passed) or bool(params.get("attach_crop", False)):
            atts.append(Attachment(name=f"color_{str(color).replace('#', '')}.png", content_type="image/png", content=_encode_rgb_png(cw, ch, rgb)))
        if ((not passed) and bool(params.get("annotate_window", True))) or (bool(params.get("attach_crop", False)) and bool(params.get("annotate_window", True))):
            ann = _capture_annotated_window_png(ctx, params, rx, ry, rw, rh, passed)
            if ann:
                atts.append(Attachment(name=f"roi_color_{str(color).replace('#', '')}.png", content_type="image/png", content=ann))
        return StepResult(
            ok=True,
            passed=passed,
            actual=f"{color}={ratio*100:.2f}% ({cw}x{ch})",
            error="; ".join(errs),
            duration_ms=(time.perf_counter() - t0) * 1000,
            output_var=round(ratio, 6),
            metrics={"color_ratio": round(ratio, 6)},
            attachments=atts,
            meta={"color": color, "color_ratio": round(ratio, 6), "rect": [rx, ry, cw, ch], "size": [cw, ch]},
        )


class DesktopWaitRegionStableStep(StepPlugin):
    action = "desktop.wait_region_stable"
    group = "桌面自动化"
    label = "等待区域画面稳定"
    description = "周期采样指定区域，直到连续两帧变化占比 <= max_diff_ratio 或超时（替代写死 sleep）。"
    color = "#0891b2"
    lane = "channel"
    params_schema = {
        "type": "object",
        "properties": {
            "window_title": {"type": "string", "title": "相对窗口标题", "default": ""},
            "x": {"type": "integer", "title": "X", "default": 0},
            "y": {"type": "integer", "title": "Y", "default": 0},
            "width": {"type": "integer", "title": "宽度(0=整窗)", "default": 0},
            "height": {"type": "integer", "title": "高度(0=整窗)", "default": 0},
            "proportional": {"type": "boolean", "title": "使用窗口千分比坐标(0~1000‰)", "default": False},
            "max_diff_ratio": {"type": "number", "title": "稳定阈值(0~1)", "default": 0.002},
            "interval_ms": {"type": "integer", "title": "采样间隔(ms)", "default": 200},
            "timeout_s": {"type": "number", "title": "超时(秒)", "default": 5.0},
            "pixel_tol": {"type": "integer", "title": "单像素通道容差", "default": 18},
            "stable_frames": {"type": "integer", "title": "连续稳定帧数", "default": 1},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        _require_win()
        t0 = time.perf_counter()
        rx, ry, rw, rh = _resolve_region(ctx, params)
        max_d = float(params.get("max_diff_ratio", 0.002))
        interval_s = max(0.05, int(params.get("interval_ms", 200)) / 1000.0)
        deadline = time.monotonic() + max(0.0, float(params.get("timeout_s", 5.0)))
        ptol = int(params.get("pixel_tol", 18))
        stable_need = max(1, int(params.get("stable_frames", 1)))
        cw, ch, prev = capture_region_rgb(rx, ry, rw, rh)
        last_diff = 1.0
        last_bbox: tuple[int, int, int, int] | None = None
        polls = 0
        stable_streak = 0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if ctx.cancel_token.wait(min(interval_s, remaining)):
                return StepResult(ok=False, passed=False, error="等待画面稳定被取消", duration_ms=(time.perf_counter() - t0) * 1000)
            polls += 1
            cur_w, cur_h, cur = capture_region_rgb(rx, ry, rw, rh)
            if (cur_w, cur_h) != (cw, ch):
                # 窗口尺寸变化时重置稳定计数，避免误判为“画面稳定”
                cw, ch, prev = cur_w, cur_h, cur
                stable_streak = 0
                last_diff = 1.0
                last_bbox = None
                continue
            last_diff, last_bbox = _region_diff_stats(prev, cur, cw, ch, pixel_tol=ptol)
            prev = cur
            if last_diff <= max_d:
                stable_streak += 1
                if stable_streak >= stable_need:
                    return StepResult(
                        ok=True,
                        passed=True,
                        actual=f"stable diff={last_diff*100:.2f}% ({polls} polls)",
                        duration_ms=(time.perf_counter() - t0) * 1000,
                        metrics={"diff_ratio": round(last_diff, 6), "polls": polls},
                        meta={"polls": polls, "stable_frames": stable_streak, "size": [cw, ch], "diff_ratio": round(last_diff, 6)},
                    )
            else:
                stable_streak = 0
        return StepResult(
            ok=True,
            passed=False,
            actual=f"unstable diff={last_diff*100:.2f}% ({polls} polls)",
            error=f"等待区域稳定超时: 最后变化 {last_diff*100:.2f}% > {max_d*100:.2f}%",
            duration_ms=(time.perf_counter() - t0) * 1000,
            metrics={"diff_ratio": round(last_diff, 6), "polls": polls},
            meta={"polls": polls, "size": [cw, ch], "diff_ratio": round(last_diff, 6), "last_changed_bbox": list(last_bbox) if last_bbox else None},
        )


class DesktopLockInputStep(StepPlugin):
    action = "desktop.lock_input"
    group = "桌面自动化"
    label = "锁定物理鼠标键盘"
    description = "安装 Windows 低级键鼠钩子，拦截物理输入防止现场误触；自动化注入输入放行；物理 ESC 紧急解锁；teardown/资源 disconnect/超时自动恢复"
    color = "#dc2626"
    lane = "device"
    params_schema = {
        "type": "object",
        "properties": {
            "block_keyboard": {"type": "boolean", "title": "拦截物理键盘", "default": True},
            "block_mouse_move": {"type": "boolean", "title": "拦截物理鼠标移动", "default": True},
            "block_mouse_buttons": {"type": "boolean", "title": "拦截物理鼠标按键", "default": True},
            "block_mouse_wheel": {"type": "boolean", "title": "拦截物理鼠标滚轮", "default": True},
            "allow_injected": {"type": "boolean", "title": "放行自动化注入输入(SendInput)", "default": True},
            "emergency_key": {"type": "string", "title": "物理紧急退出键", "default": "esc", "enum": ["esc"]},
            "max_duration_s": {"type": "number", "title": "最长锁定秒数（到期自动解锁，0 不限）", "default": 1800, "minimum": 0},
        },
    }

    @staticmethod
    def _resolve_owner(ctx: Any, params: dict[str, Any]) -> Any:
        rn = str(params.get("resource") or "").strip()
        if rn:
            obj = ctx.resources.get(rn)
            return obj if isinstance(obj, DesktopResource) else None
        for obj in (ctx.resources or {}).values():
            if isinstance(obj, DesktopResource):
                return obj
        return None

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.perf_counter()
        owner = self._resolve_owner(ctx, params)
        res = InputLockManager.get().lock(
            owner=owner,
            block_keyboard=bool(params.get("block_keyboard", True)),
            block_mouse_move=bool(params.get("block_mouse_move", True)),
            block_mouse_buttons=bool(params.get("block_mouse_buttons", True)),
            block_mouse_wheel=bool(params.get("block_mouse_wheel", True)),
            allow_injected=bool(params.get("allow_injected", True)),
            emergency_key=str(params.get("emergency_key") or "esc"),
            max_duration_s=float(params.get("max_duration_s", 1800)),
        )
        dt = (time.perf_counter() - t0) * 1000.0
        if not res.get("ok"):
            return StepResult(ok=False, passed=False, error=str(res.get("error", "锁定输入失败")), duration_ms=dt, meta=res)
        if res.get("already_locked"):
            return StepResult(
                ok=True,
                passed=True,
                actual="输入已处于锁定状态（幂等）",
                duration_ms=dt,
                meta={**res, "already_locked": True},
            )
        max_s = float(params.get("max_duration_s", 1800))
        limit_txt = f"最长 {max_s:g}s" if max_s > 0 else "不限时"
        return StepResult(
            ok=True,
            passed=True,
            actual=f"输入已锁定：键盘+鼠标（物理 ESC 解锁，{limit_txt}）",
            duration_ms=dt,
            meta={**res, "locked": True},
        )


class DesktopUnlockInputStep(StepPlugin):
    action = "desktop.unlock_input"
    group = "桌面自动化"
    label = "解锁物理鼠标键盘"
    description = "显式解除 desktop 输入锁定并记录解锁原因（explicit / emergency_esc / timeout / disconnect）"
    color = "#16a34a"
    lane = "device"

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.perf_counter()
        res = InputLockManager.get().unlock(reason="explicit")
        dt = (time.perf_counter() - t0) * 1000.0
        if not res.get("ok"):
            return StepResult(ok=False, passed=False, error=str(res.get("error", "解锁失败")), duration_ms=dt, meta=res)
        if res.get("already_unlocked"):
            return StepResult(
                ok=True,
                passed=True,
                actual="输入当前未锁定",
                duration_ms=dt,
                meta={**res, "already_unlocked": True},
            )
        kb_n = res.get("blocked_keyboard_events", 0)
        ms_n = res.get("blocked_mouse_events", 0)
        reason = res.get("reason", "explicit")
        return StepResult(
            ok=True,
            passed=True,
            actual=f"输入已解锁（原因: {reason}，拦截键盘 {kb_n} 次 / 鼠标 {ms_n} 次）",
            duration_ms=dt,
            meta={**res, "locked": False, "reason": reason},
        )


class DesktopGetInputLockStatusStep(StepPlugin):
    action = "desktop.get_input_lock_status"
    group = "桌面自动化"
    label = "查询输入锁定状态"
    color = "#64748b"
    lane = "device"

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        st = InputLockManager.get().status()
        if st.get("locked"):
            actual = (
                f"已锁定 · 拦截键盘 {st.get('blocked_keyboard_events', 0)} 次 / "
                f"鼠标 {st.get('blocked_mouse_events', 0)} 次 · 已持续 {st.get('duration_s', 0):g}s"
            )
        else:
            last = st.get("last_unlock") or {}
            actual = f"未锁定" + (f" · 最近解锁原因: {last.get('reason')}" if last else "")
        return StepResult(ok=True, passed=True, actual=actual, output_var=st.get("locked", False), meta=st)


PACK_META = {
    "id": "desktop",
    "name": "桌面 GUI 自动化",
    "description": "Windows 原生桌面窗口、鼠标、键盘、截图和 DPI 感知自动化",
    "order": 70,
}


def register(registry: PluginRegistry) -> None:
    registry.register_resource(DesktopResource)
    registry.register_step(DesktopListWindowsStep())
    registry.register_step(DesktopLaunchAppStep())
    registry.register_step(DesktopFocusWindowStep())
    registry.register_step(DesktopClickStep())
    registry.register_step(DesktopTypeTextStep())
    registry.register_step(DesktopHotkeyStep())
    registry.register_step(DesktopScreenshotStep())
    registry.register_step(DesktopSnapshotRegionStep())
    registry.register_step(DesktopAssertRegionChangedStep())
    registry.register_step(DesktopAssertRegionColorStep())
    registry.register_step(DesktopWaitRegionStableStep())
    registry.register_step(DesktopLockInputStep())
    registry.register_step(DesktopUnlockInputStep())
    registry.register_step(DesktopGetInputLockStatusStep())
