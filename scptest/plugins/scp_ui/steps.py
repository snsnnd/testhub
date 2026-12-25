# -*- coding: utf-8 -*-
"""
SCP 上位机专用插件（MGDevConfiger.exe）资源与原子步骤集合：
  - ScpUiResource            管理 exe/窗口/UI定义/GBK日志监视器
  - scp_ui.launch            启动或复用 MGDevConfiger.exe 并建立日志基准
  - scp_ui.close             关闭 MGDevConfiger.exe 并确认退出
  - scp_ui.switch_tab        切换左侧页签（设备列表 / 设备配置 / 参数列表）
  - scp_ui.refresh_devices   刷新在线设备列表并等待发现完成
  - scp_ui.connect_device    选中设备节点并按 qt5_link_button_debug.log 精确坐标点击“连接设备”，校验 [SCP-CONNECT] 日志
  - scp_ui.disconnect_device 断开当前设备并校验 UI 状态
  - scp_ui.click_control     操作 MS1000.ui 控件（trigger/stop/save/reboot/reset_stats）并校验 comui 日志闭环
  - scp_ui.set_field         修改 MS1000.ui 参数（exposure/gain/fps/work_mode）并校验 readback
  - scp_ui.toolbar_action    经图像区右键菜单执行工具栏命令（最后一帧/自动上传/显示ROI/历史图像/读写配置/保存图像/缩放）
  - scp_ui.assert_log        断言上位机原生 GBK 日志（main/comui/devui/link_button/inspector）
  - scp_ui.check_anomalies   自动扫描上位机日志中的关键异常（msg(4)/non-ACK/断连/超时等）
  - scp_ui.get_ui_snapshot   抓取整窗截图 + 日志尾部 + SavedImage 统计作为证据包
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from ...core.contracts import Attachment, ResourcePlugin, StepPlugin, StepResult
from ...core.registry import PluginRegistry
from ..desktop import (
    _IS_WIN,
    _MOUSEEVENTF_LEFTDOWN,
    _MOUSEEVENTF_LEFTUP,
    _MOUSEEVENTF_RIGHTDOWN,
    _MOUSEEVENTF_RIGHTUP,
    _VK_MAP,
    _encode_rgb_png,
    _require_win,
    _send_mouse_button,
    _send_unicode_units,
    _send_vk,
    _utf16_units,
    _window_entry,
    capture_region_rgb,
    find_window,
    focus_window_by_hwnd,
)
from ..desktop.input_lock import InputLockManager
from .layout_map import (
    DEFAULT_EXE_CANDIDATES,
    DEFAULT_WINDOW_TITLE,
    IMAGE_CONTEXT_MENU_ORDER,
    MAIN_BUTTONS,
    MAIN_TABS,
    MS1000_CONTROLS,
    TREE_ANCHORS,
    load_ui_controls,
)
from .log_watcher import MgLogWatcher


def _find_default_exe() -> str:
    for cand in DEFAULT_EXE_CANDIDATES:
        if Path(cand).is_file():
            return cand
    return DEFAULT_EXE_CANDIDATES[0]


def _client_origin_screen(hwnd: int) -> tuple[int, int]:
    """返回 Qt m_Widget 客户区左上角对应的屏幕物理坐标（兼容无边框与带边框窗口）。"""
    _require_win()
    pt = wt.POINT(0, 0)
    ctypes.windll.user32.ClientToScreen(wt.HWND(hwnd), ctypes.byref(pt))
    return int(pt.x), int(pt.y)


def _send_hotkey(keys: str) -> None:
    parts = [p.strip().lower() for p in keys.split("+") if p.strip()]
    vks = [_VK_MAP[p] if p in _VK_MAP else ord(p.upper()) for p in parts]
    for vk in vks:
        _send_vk(vk, False)
    time.sleep(0.04)
    for vk in reversed(vks):
        _send_vk(vk, True)


def _click_screen(x: int, y: int, button: str = "left") -> None:
    _require_win()
    ctypes.windll.user32.SetCursorPos(int(x), int(y))
    time.sleep(0.05)
    if button == "right":
        _send_mouse_button(_MOUSEEVENTF_RIGHTDOWN, _MOUSEEVENTF_RIGHTUP)
    elif button == "double":
        for _ in range(2):
            _send_mouse_button(_MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP)
            time.sleep(0.05)
    else:
        _send_mouse_button(_MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP)


def _click_client_xy(win: dict[str, Any], cx: int, cy: int, button: str = "left") -> tuple[int, int]:
    hwnd = int(win["hwnd"])
    focus_window_by_hwnd(hwnd)
    ox, oy = _client_origin_screen(hwnd)
    tx, ty = ox + int(cx), oy + int(cy)
    _click_screen(tx, ty, button=button)
    return tx, ty


def _mg_layout(win: dict[str, Any]) -> dict[str, int]:
    """根据 MainFrameUi.cpp 的固定像素顶/底栏与 QSplitter(400:800) 比例计算关键区域几何（兼容 1027x736 ~ 2560x1600）。"""
    w = max(800, int(win["width"]))
    h = max(600, int(win["height"]))
    left_w = int(round(w * 400.0 / 1200.0))
    return {
        "w": w,
        "h": h,
        "left_w": left_w,
        "tab_y": h - 16,
        "refresh_x": left_w - 38,
        "refresh_y": 97,
        "scp_row_x": 110,
        "scp_row_y": 228,
        "image_cx": left_w + (w - left_w) // 2,
        "image_cy": int(round(h * 0.40)),
    }


def _click_tab(win: dict[str, Any], tab_key: str) -> tuple[int, int]:
    lay = _mg_layout(win)
    # 底部页签固定左对齐宽度约 108px（150% DPI）/ 72px（100% DPI）
    tab_x_map = {"devices": 55, "config": 165, "params": 270}
    return _click_client_xy(win, tab_x_map[tab_key], lay["tab_y"])


def _click_prop(win: dict[str, Any], px: int, py: int, button: str = "left") -> tuple[int, int]:
    hwnd = int(win["hwnd"])
    focus_window_by_hwnd(hwnd)
    refreshed = _window_entry(hwnd) or win
    tx = int(refreshed["x"]) + int(round(int(refreshed["width"]) * (px / 1000.0)))
    ty = int(refreshed["y"]) + int(round(int(refreshed["height"]) * (py / 1000.0)))
    _click_screen(tx, ty, button=button)
    return tx, ty


def _capture_window_png(win: dict[str, Any]) -> tuple[int, int, bytes]:
    hwnd = int(win["hwnd"])
    focus_window_by_hwnd(hwnd)
    refreshed = _window_entry(hwnd) or win
    cw, ch, rgb = capture_region_rgb(
        int(refreshed["x"]), int(refreshed["y"]), int(refreshed["width"]), int(refreshed["height"])
    )
    return cw, ch, _encode_rgb_png(cw, ch, rgb)


def _get_res(ctx: Any, params: dict[str, Any]) -> "ScpUiResource":
    name = str(params.get("resource") or "default")
    res = ctx.resources.get(name) if ctx else None
    if isinstance(res, ScpUiResource):
        return res
    for obj in (ctx.resources.values() if ctx else ()):
        if isinstance(obj, ScpUiResource):
            return obj
    raise RuntimeError(f"未找到 scp_ui 资源 ({name!r})，请在 Flow resources 中声明 type: scp_ui")


def _mark_key(res: "ScpUiResource", ctx: Any, name: str = "scp_ui_base") -> dict[str, int]:
    if ctx is not None and name in ctx.snapshots and isinstance(ctx.snapshots[name], dict):
        return ctx.snapshots[name]
    return res.base_bookmarks


class ScpUiResource(ResourcePlugin):
    resource_type = "scp_ui"
    display_name = "SCP 上位机 (MGDevConfiger)"
    description = "面向 MGDevConfiger.exe 的专用测试资源：结合 .ui 控件定义、Win32 操作与原生 GBK 调试日志校验"
    exclusive = True
    config_schema = {
        "type": "object",
        "properties": {
            "exe_path": {"type": "string", "title": "MGDevConfiger.exe 路径", "default": _find_default_exe()},
            "window_title": {"type": "string", "title": "主窗口标题关键词", "default": DEFAULT_WINDOW_TITLE},
            "app_dir": {"type": "string", "title": "上位机运行目录(留空取 exe 所在目录)", "default": ""},
            "ui_dir": {"type": "string", "title": "UI/*.ui 目录(留空取运行目录/UI/default)", "default": ""},
            "target_ip": {"type": "string", "title": "默认目标读码器 IP", "default": "192.168.124.200"},
            "dpi_aware": {"type": "boolean", "title": "启用 DPI 感知坐标", "default": True},
            "auto_lock_input": {"type": "boolean", "title": "运行期间锁定物理键鼠（ESC 解锁）", "default": False},
        },
    }

    def __init__(self) -> None:
        self.exe_path: Path = Path(_find_default_exe())
        self.window_title: str = DEFAULT_WINDOW_TITLE
        self.app_dir: Path = self.exe_path.parent
        self.ui_dir: Path = self.app_dir / "UI" / "default"
        self.log_watcher: MgLogWatcher = MgLogWatcher(self.app_dir / "Log")
        self.target_ip: str = "192.168.124.200"
        self.active_hwnd: int = 0
        self.pid: int = 0
        self.base_bookmarks: dict[str, int] = {}

    def connect(self, config: dict[str, Any]) -> None:
        if _IS_WIN:
            _require_win()
        exe_cfg = str(config.get("exe_path") or "").strip()
        if exe_cfg:
            self.exe_path = Path(exe_cfg)
        self.window_title = str(config.get("window_title") or DEFAULT_WINDOW_TITLE)
        app_cfg = str(config.get("app_dir") or "").strip()
        self.app_dir = Path(app_cfg) if app_cfg else self.exe_path.parent
        ui_cfg = str(config.get("ui_dir") or "").strip()
        self.ui_dir = Path(ui_cfg) if ui_cfg else (self.app_dir / "UI" / "default")
        self.target_ip = str(config.get("target_ip") or "192.168.124.200")
        self.log_watcher = MgLogWatcher(self.app_dir / "Log")
        self.base_bookmarks = self.log_watcher.mark()

        if _IS_WIN:
            win = find_window(self.window_title)
            if win:
                self.active_hwnd = int(win["hwnd"])
                self.pid = int(win.get("pid", 0))
            if bool(config.get("auto_lock_input", False)):
                lr = InputLockManager.get().lock(owner=self, max_duration_s=1800)
                if not lr.get("ok"):
                    raise RuntimeError(f"scp_ui 自动锁定输入失败: {lr.get('error')}")

    def disconnect(self) -> None:
        try:
            InputLockManager.get().unlock(reason="disconnect", owner=self)
        except Exception:
            pass
        self.active_hwnd = 0

    def identity(self) -> dict[str, Any]:
        return {
            "resource_type": "scp_ui",
            "exe_path": str(self.exe_path),
            "window_title": self.window_title,
            "target_ip": self.target_ip,
            "active_hwnd": self.active_hwnd,
            "pid": self.pid,
            "ui_files_found": len(list(self.ui_dir.glob("*.ui"))) if self.ui_dir.is_dir() else 0,
        }

    def health_check(self) -> bool:
        if not _IS_WIN:
            return True
        return self.resolve_window() is not None

    def resolve_window(self) -> dict[str, Any] | None:
        _require_win()
        if self.active_hwnd and ctypes.windll.user32.IsWindow(self.active_hwnd):
            entry = _window_entry(self.active_hwnd)
            if entry:
                return entry
        win = find_window(self.window_title)
        if win:
            self.active_hwnd = int(win["hwnd"])
            self.pid = int(win.get("pid", 0))
        return win

    def drain_logs(self) -> list[str]:
        out: list[str] = []
        txt, new_off = self.log_watcher.read_since("main", self.base_bookmarks.get("main", 0))
        if txt.strip():
            # 不前移 base_bookmarks（供 check_anomalies/assert_log 继续读取），只返回最后几行摘要
            lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
            out.extend(lines[-8:])
        return out


# ---------------- 原子步骤 ----------------

class ScpUiLaunchStep(StepPlugin):
    action = "scp_ui.launch"
    group = "SCP 上位机"
    label = "启动/连接上位机软件"
    description = "启动或复用 MGDevConfiger.exe，记录当前 GBK 日志字节基准供后续断言。"
    color = "#4f46e5"
    lane = "channel"
    required_resource = "scp_ui"
    params_schema = {
        "type": "object",
        "properties": {
            "reuse_if_running": {"type": "boolean", "title": "已运行则直接复用窗口", "default": True},
            "maximize": {"type": "boolean", "title": "启动后最大化窗口(规避 150% DPI 裁剪)", "default": False},
            "timeout_s": {"type": "number", "title": "等待窗口出现超时(秒)", "default": 20.0},
            "bookmark": {"type": "string", "title": "保存日志基准名", "default": "scp_ui_base"},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.perf_counter()
        res = _get_res(ctx, params)
        res.base_bookmarks = res.log_watcher.mark()
        bname = str(params.get("bookmark") or "scp_ui_base")
        if ctx is not None:
            ctx.snapshots[bname] = dict(res.base_bookmarks)
        reused = False
        win = res.resolve_window() if bool(params.get("reuse_if_running", True)) else None
        if win:
            reused = True
            focus_window_by_hwnd(int(win["hwnd"]))
        else:
            if not res.exe_path.is_file():
                return StepResult(ok=False, passed=False, error=f"上位机程序不存在: {res.exe_path}")
            proc = subprocess.Popen([str(res.exe_path)], cwd=str(res.app_dir))
            res.pid = proc.pid
            deadline = time.monotonic() + float(params.get("timeout_s", 20.0))
            while time.monotonic() < deadline:
                win = find_window(res.window_title)
                if win:
                    break
                time.sleep(0.3)
            if not win:
                return StepResult(ok=False, passed=False, error=f"等待窗口 {res.window_title!r} 超时", duration_ms=(time.perf_counter() - t0) * 1000)
            res.active_hwnd = int(win["hwnd"])
            res.pid = int(win.get("pid", res.pid))
            focus_window_by_hwnd(res.active_hwnd)
            # 等待主框架初始化日志落盘
            res.log_watcher.wait_for("main", res.base_bookmarks.get("main", 0), r"初始化完成", timeout_s=5.0)
        if bool(params.get("maximize", False)) and win:
            # SW_MAXIMIZE = 3
            ctypes.windll.user32.ShowWindow(wt.HWND(int(win["hwnd"])), 3)
            time.sleep(0.2)
            win = _window_entry(int(win["hwnd"])) or win
        return StepResult(
            ok=True,
            passed=True,
            actual=f"{'复用' if reused else '启动'} PID={res.pid} · {win['width']}x{win['height']}",
            duration_ms=(time.perf_counter() - t0) * 1000,
            output_var={"pid": res.pid, "hwnd": res.active_hwnd, "reused": reused},
            meta={"window": win, "bookmark": bname, "offsets": res.base_bookmarks},
        )


class ScpUiCloseStep(StepPlugin):
    action = "scp_ui.close"
    group = "SCP 上位机"
    label = "关闭上位机软件"
    description = "通过 WM_CLOSE / f_btnExit 安全关闭 MGDevConfiger.exe 并等待窗口消失。"
    color = "#64748b"
    lane = "channel"
    required_resource = "scp_ui"
    params_schema = {
        "type": "object",
        "properties": {
            "force_after_s": {"type": "number", "title": "超时后强制结束进程(秒)", "default": 5.0},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.perf_counter()
        res = _get_res(ctx, params)
        win = res.resolve_window()
        if not win:
            return StepResult(ok=True, passed=True, actual="上位机未在运行", duration_ms=(time.perf_counter() - t0) * 1000)
        hwnd = int(win["hwnd"])
        pid = int(win.get("pid", 0))
        # WM_CLOSE = 0x0010
        ctypes.windll.user32.PostMessageW(wt.HWND(hwnd), 0x0010, 0, 0)
        deadline = time.monotonic() + float(params.get("force_after_s", 5.0))
        closed = False
        while time.monotonic() < deadline:
            if not ctypes.windll.user32.IsWindow(wt.HWND(hwnd)):
                closed = True
                break
            time.sleep(0.2)
        forced = False
        if not closed and pid > 0:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False)
            forced = True
            closed = True
        res.active_hwnd = 0
        return StepResult(
            ok=True,
            passed=closed,
            actual=f"已{'强制' if forced else '正常'}关闭 PID={pid}",
            duration_ms=(time.perf_counter() - t0) * 1000,
            meta={"pid": pid, "forced": forced},
        )


class ScpUiSwitchTabStep(StepPlugin):
    action = "scp_ui.switch_tab"
    group = "SCP 上位机"
    label = "切换上位机左侧页签"
    description = "切换设备列表 / 设备配置 / 参数列表页签（锚点取自 f_mainFrame.ui）。"
    color = "#6366f1"
    lane = "channel"
    required_resource = "scp_ui"
    params_schema = {
        "type": "object",
        "properties": {
            "tab": {"type": "string", "title": "目标页签", "enum": ["devices", "config", "params"], "default": "devices"},
            "settle_ms": {"type": "integer", "title": "切换后稳定等待(ms)", "default": 300},
        },
        "required": ["tab"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.perf_counter()
        res = _get_res(ctx, params)
        win = res.resolve_window()
        if not win:
            return StepResult(ok=False, passed=False, error=f"未找到上位机窗口: {res.window_title!r}")
        tab_key = str(params["tab"])
        meta = MAIN_TABS[tab_key]
        tx, ty = _click_tab(win, tab_key)
        settle = max(0, int(params.get("settle_ms", 300))) / 1000.0
        if settle > 0:
            time.sleep(settle)
        return StepResult(
            ok=True,
            passed=True,
            actual=f"{meta['label']} @ ({tx},{ty})",
            duration_ms=(time.perf_counter() - t0) * 1000,
            meta={"tab": tab_key, "object_name": meta["object_name"], "pos": [tx, ty]},
        )


class ScpUiRefreshDevicesStep(StepPlugin):
    action = "scp_ui.refresh_devices"
    group = "SCP 上位机"
    label = "刷新在线设备列表"
    description = "切换到设备列表并点击 f_RefreshButton 重新枚举局域网设备。"
    color = "#0ea5e9"
    lane = "channel"
    required_resource = "scp_ui"
    params_schema = {
        "type": "object",
        "properties": {
            "wait_ms": {"type": "integer", "title": "等待发现广播返回(ms)", "default": 2500},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.perf_counter()
        res = _get_res(ctx, params)
        win = res.resolve_window()
        if not win:
            return StepResult(ok=False, passed=False, error=f"未找到上位机窗口: {res.window_title!r}")
        lay = _mg_layout(win)
        _click_tab(win, "devices")
        time.sleep(0.25)
        btn = MAIN_BUTTONS["refresh_devices"]
        tx, ty = _click_client_xy(win, lay["refresh_x"], lay["refresh_y"])
        time.sleep(max(0.2, int(params.get("wait_ms", 2500)) / 1000.0))
        return StepResult(
            ok=True,
            passed=True,
            actual=f"已刷新在线设备 @ ({tx},{ty})",
            duration_ms=(time.perf_counter() - t0) * 1000,
            meta={"button": btn["object_name"], "pos": [tx, ty]},
        )


class ScpUiConnectDeviceStep(StepPlugin):
    action = "scp_ui.connect_device"
    group = "SCP 上位机"
    label = "连接 SCP 设备（日志精确坐标）"
    description = (
        "展开 SCP 设备分类并选中目标设备后，直接从 qt5_link_button_debug.log 读取浮动“连接设备”按钮的实时像素坐标并点击，"
        "随后在 yyyyMMdd.log 中校验 [SCP-CONNECT] 控制通道验证通过。"
    )
    color = "#10b981"
    lane = "channel"
    required_resource = "scp_ui"
    params_schema = {
        "type": "object",
        "properties": {
            "refresh_first": {"type": "boolean", "title": "连接前先刷新设备列表", "default": True},
            "wait_discovery_ms": {"type": "integer", "title": "刷新等待(ms)", "default": 2500},
            "timeout_s": {"type": "number", "title": "等待连接日志超时(秒)", "default": 12.0},
            "row_offset": {"type": "integer", "title": "设备在 SCP 分类下的行号偏移(0=第一台)", "default": 0},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.perf_counter()
        res = _get_res(ctx, params)
        win = res.resolve_window()
        if not win:
            return StepResult(ok=False, passed=False, error=f"未找到上位机窗口: {res.window_title!r}")
        main_off = res.log_watcher.mark()["main"]
        link_off = res.log_watcher.mark()["link_button"]

        # 1) 设备列表页 + 可选刷新（使用 QSplitter + 固定顶栏几何，适配任意窗口尺寸）
        lay = _mg_layout(win)
        _click_tab(win, "devices")
        time.sleep(0.25)
        if bool(params.get("refresh_first", True)):
            _click_client_xy(win, lay["refresh_x"], lay["refresh_y"])
            time.sleep(max(0.5, int(params.get("wait_discovery_ms", 2500)) / 1000.0))

        # 2) 按行点击 SCP 类别下的设备并校验 qt5_link_button_debug.log 的 text1==target_ip（防多设备连错！）
        #    注意：MainFrameUi.cpp slot_RefreshDevList() 已自动调用 expandItem(SCP)，无需再按 Right（避免误折叠或偏移）。
        want_ip = str(params.get("target_ip") or res.target_ip or "").strip()
        link_geom = None
        clicked_dev = None
        explicit_offset = params.get("row_offset")
        if want_ip and explicit_offset in (None, ""):
            for ridx in range(10):
                step_off = res.log_watcher.mark()["link_button"]
                _click_client_xy(win, lay["scp_row_x"] + 25, lay["scp_row_y"] + 29 * (ridx + 1))
                info = None
                dl = time.monotonic() + 1.0
                while time.monotonic() < dl:
                    info = res.log_watcher.parse_last_clicked_device(step_off)
                    if info:
                        break
                    time.sleep(0.08)
                if info and info["is_device"]:
                    clicked_dev = info
                    if info["addr"] == want_ip:
                        dl2 = time.monotonic() + 1.0
                        while time.monotonic() < dl2:
                            link_geom = res.log_watcher.parse_last_link_button(step_off)
                            if link_geom:
                                break
                            time.sleep(0.06)
                        break
                elif info is None and ridx > 0:
                    break
        if not link_geom and clicked_dev is None:
            # 兜底：若 SCP 尚未展开则点 SCP 分类并按 Right 展开，再选 explicit_offset
            _click_client_xy(win, lay["scp_row_x"], lay["scp_row_y"])
            time.sleep(0.15)
            _send_hotkey("right")
            time.sleep(0.25)
            ridx = max(0, int(explicit_offset or 0))
            step_off = res.log_watcher.mark()["link_button"]
            _click_client_xy(win, lay["scp_row_x"] + 25, lay["scp_row_y"] + 29 * (ridx + 1))
            dl2 = time.monotonic() + 1.5
            while time.monotonic() < dl2:
                link_geom = res.log_watcher.parse_last_link_button(step_off)
                if link_geom:
                    break
                time.sleep(0.08)
        if not link_geom and clicked_dev and clicked_dev["addr"] != want_ip:
            _, _, png = _capture_window_png(win)
            return StepResult(
                ok=False,
                passed=False,
                error=f"设备列表中未找到目标 IP {want_ip}（最后点到: {clicked_dev['model']} {clicked_dev['addr']}）",
                duration_ms=(time.perf_counter() - t0) * 1000,
                attachments=[Attachment(name="target_ip_not_found.png", content_type="image/png", content=png)],
            )
        if not link_geom:
            cw, ch, png = _capture_window_png(win)
            return StepResult(
                ok=False,
                passed=False,
                error="未从 qt5_link_button_debug.log 读取到浮动连接按钮位置（可能未发现设备或分类行位置不同）",
                duration_ms=(time.perf_counter() - t0) * 1000,
                attachments=[Attachment(name="connect_btn_missing.png", content_type="image/png", content=png)],
            )

        if link_geom["text"] == "断开设备":
            return StepResult(
                ok=True,
                passed=True,
                actual=f"设备已处于连接状态 (button={link_geom['text']})",
                duration_ms=(time.perf_counter() - t0) * 1000,
                meta={"already_connected": True, "link_button": link_geom},
            )

        cx_screen, cy_screen = _client_origin_screen(int(win["hwnd"]))
        click_x = cx_screen + link_geom["cx"]
        click_y = cy_screen + link_geom["cy"]
        focus_window_by_hwnd(int(win["hwnd"]))
        _click_screen(click_x, click_y)

        # 4) 校验 yyyyMMdd.log 中的控制通道验证通过
        timeout_s = float(params.get("timeout_s", 12.0))
        hit = res.log_watcher.wait_for("main", main_off, r"\[SCP-CONNECT\]\s*控制通道请求/响应验证通过", timeout_s=timeout_s)
        if not hit:
            cw, ch, png = _capture_window_png(win)
            tail = res.log_watcher.read_tail_lines("main", 6)
            return StepResult(
                ok=True,
                passed=False,
                actual="点击连接后未见控制通道验证通过日志",
                error=f"{timeout_s:.1f}s 内未在日志见到 [SCP-CONNECT] 控制通道请求/响应验证通过",
                duration_ms=(time.perf_counter() - t0) * 1000,
                attachments=[Attachment(name="connect_failed.png", content_type="image/png", content=png)],
                meta={"link_button": link_geom, "click_screen": [click_x, click_y], "log_tail": tail},
            )
        return StepResult(
            ok=True,
            passed=True,
            actual=f"已连接 ({click_x},{click_y}) · 控制通道验证通过",
            duration_ms=(time.perf_counter() - t0) * 1000,
            meta={"link_button": link_geom, "click_screen": [click_x, click_y], "matched_log": hit},
        )


class ScpUiDisconnectDeviceStep(StepPlugin):
    action = "scp_ui.disconnect_device"
    group = "SCP 上位机"
    label = "断开 SCP 设备"
    description = "切回设备列表读取“断开设备”浮动按钮精确位置并点击断开。"
    color = "#f59e0b"
    lane = "channel"
    required_resource = "scp_ui"

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.perf_counter()
        res = _get_res(ctx, params)
        win = res.resolve_window()
        if not win:
            return StepResult(ok=False, passed=False, error=f"未找到上位机窗口: {res.window_title!r}")
        link_off = res.log_watcher.mark()["link_button"]
        lay = _mg_layout(win)
        _click_tab(win, "devices")
        time.sleep(0.3)
        link_geom = res.log_watcher.parse_last_link_button(link_off)
        if not link_geom:
            _click_client_xy(win, lay["scp_row_x"] + 25, lay["scp_row_y"] + 29)
            time.sleep(0.3)
            link_geom = res.log_watcher.parse_last_link_button(link_off)
        if not link_geom:
            return StepResult(ok=False, passed=False, error="未找到断开设备按钮几何信息")
        if link_geom["text"] == "连接设备":
            return StepResult(ok=True, passed=True, actual="设备已处于断开状态", duration_ms=(time.perf_counter() - t0) * 1000)
        cx_screen, cy_screen = _client_origin_screen(int(win["hwnd"]))
        click_x = cx_screen + link_geom["cx"]
        click_y = cy_screen + link_geom["cy"]
        focus_window_by_hwnd(int(win["hwnd"]))
        _click_screen(click_x, click_y)
        time.sleep(0.4)
        after = res.log_watcher.parse_last_link_button(link_off)
        ok_state = after is None or after["text"] == "连接设备"
        return StepResult(
            ok=True,
            passed=ok_state,
            actual=f"已点击断开 ({click_x},{click_y}) -> {after['text'] if after else 'unknown'}",
            duration_ms=(time.perf_counter() - t0) * 1000,
            meta={"before": link_geom, "after": after},
        )


class ScpUiClickControlStep(StepPlugin):
    action = "scp_ui.click_control"
    group = "SCP 上位机"
    label = "点击 MS1000 业务按钮（带日志闭环校验）"
    description = (
        "点击设备配置页（MS1000.ui）的语义按钮，并在 qt5_comui_debug.log 校验 ButtonClicked 与 SetSCPAttributeVal result。"
    )
    color = "#7c3aed"
    lane = "channel"
    required_resource = "scp_ui"
    params_schema = {
        "type": "object",
        "properties": {
            "control": {"type": "string", "title": "控件名", "enum": ["trigger", "stop", "save", "reboot", "reset_stats"]},
            "switch_to_config": {"type": "boolean", "title": "操作前自动切到设备配置页", "default": True},
            "confirm_popup": {"type": "boolean", "title": "若弹出确认框(如一键重启)则按回车确认", "default": False},
            "repeat": {"type": "integer", "title": "连续点击次数", "default": 1, "minimum": 1, "maximum": 20},
            "interval_ms": {"type": "integer", "title": "连点间隔(ms)", "default": 120},
            "verify_log": {"type": "boolean", "title": "校验 qt5_comui_debug.log 事件", "default": True},
            "timeout_s": {"type": "number", "title": "等待日志超时(秒)", "default": 6.0},
        },
        "required": ["control"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.perf_counter()
        res = _get_res(ctx, params)
        win = res.resolve_window()
        if not win:
            return StepResult(ok=False, passed=False, error=f"未找到上位机窗口: {res.window_title!r}")
        ctrl_key = str(params["control"])
        ctrl = MS1000_CONTROLS[ctrl_key]
        if bool(params.get("switch_to_config", True)):
            _click_tab(win, "config")
            time.sleep(0.2)
        offsets = res.log_watcher.mark()
        repeat = max(1, int(params.get("repeat", 1)))
        interval_s = max(0, int(params.get("interval_ms", 120))) / 1000.0
        tx = ty = 0
        # MS1000.ui 嵌入左侧栏后使用实测精确像素坐标（2560x1600 最大化 150% DPI 校验）：
        lay = _mg_layout(win)
        ms1000_btn_y = {"trigger": 258, "stop": 301, "save": 457, "reboot": 497, "reset_stats": int(round(lay["h"] * 0.696))}
        ms1000_btn_x = int(lay["left_w"] * 0.56)
        for idx in range(repeat):
            if ctrl_key in ms1000_btn_y:
                tx, ty = _click_client_xy(win, ms1000_btn_x, ms1000_btn_y[ctrl_key])
            else:
                tx, ty = _click_prop(win, ctrl["px"], ctrl["py"])
            if ctrl_key == "reboot" and bool(params.get("confirm_popup", False)):
                time.sleep(0.35)
                _send_hotkey("left")  # QMessageBox 默认焦点在 No
                time.sleep(0.08)
                _send_hotkey("enter")
            if idx + 1 < repeat and interval_s > 0:
                time.sleep(interval_s)

        if not bool(params.get("verify_log", True)):
            return StepResult(
                ok=True, passed=True,
                actual=f"已点击 {ctrl['label']} x{repeat} @ ({tx},{ty})",
                duration_ms=(time.perf_counter() - t0) * 1000,
            )

        timeout_s = float(params.get("timeout_s", 6.0))
        btn_pat = re.compile(rf"ButtonClicked sender={re.escape(ctrl['object_name'])}\b")
        matched_btn = res.log_watcher.wait_for("comui", offsets["comui"], btn_pat, timeout_s=timeout_s)
        comui_text, _ = res.log_watcher.read_since("comui", offsets["comui"])
        anomalies = res.log_watcher.scan_anomalies(offsets)
        ok_cnt = len(re.findall(rf"SetSCPAttributeVal result attr={re.escape(ctrl['attr'])} ok=1", comui_text))
        fail_cnt = len(re.findall(rf"SetSCPAttributeVal result attr={re.escape(ctrl['attr'])} ok=0", comui_text))
        passed = bool(matched_btn) and fail_cnt == 0 and not anomalies
        errs: list[str] = []
        if not matched_btn:
            errs.append(f"未在 qt5_comui_debug.log 看到 ButtonClicked sender={ctrl['object_name']}")
        if fail_cnt > 0:
            errs.append(f"SetSCPAttributeVal 失败 {fail_cnt} 次 (attr={ctrl['attr']})")
        if anomalies:
            errs.append(f"触发期间检测到 {len(anomalies)} 条上位机异常日志: {anomalies[0]['code']}")
        atts: list[Attachment] = []
        if not passed:
            _, _, png = _capture_window_png(win)
            atts.append(Attachment(name=f"ui_ctrl_fail_{ctrl_key}.png", content_type="image/png", content=png))
            if anomalies:
                atts.append(Attachment(name=f"ui_anomalies_{ctrl_key}.json", content_type="application/json", content=json.dumps(anomalies, ensure_ascii=False, indent=2)))
        return StepResult(
            ok=True,
            passed=passed,
            actual=f"{ctrl['label']} x{repeat} · ok={ok_cnt}, fail={fail_cnt}, anomalies={len(anomalies)}",
            error="; ".join(errs),
            duration_ms=(time.perf_counter() - t0) * 1000,
            attachments=atts,
            meta={"control": ctrl_key, "attr": ctrl["attr"], "pos": [tx, ty], "ok_count": ok_cnt, "fail_count": fail_cnt, "anomalies": anomalies},
        )


class ScpUiSetFieldStep(StepPlugin):
    action = "scp_ui.set_field"
    group = "SCP 上位机"
    label = "修改 MS1000 参数并校验回读"
    description = "修改曝光时间/增益/帧率/工作模式，并校验 qt5_comui_debug.log 中的 SetSCPAttributeVal 与 readback。"
    color = "#8b5cf6"
    lane = "channel"
    required_resource = "scp_ui"
    params_schema = {
        "type": "object",
        "properties": {
            "field": {"type": "string", "title": "参数字段", "enum": ["exposure", "gain", "fps", "work_mode"]},
            "value": {"type": "string", "title": "目标值（work_mode 传 视频流模式/触发模式）"},
            "switch_to_config": {"type": "boolean", "title": "操作前自动切到设备配置页", "default": True},
            "expect_readback": {"type": "string", "title": "期望回读值(可选，留空仅校验写入成功)", "default": ""},
            "timeout_s": {"type": "number", "title": "等待日志超时(秒)", "default": 5.0},
        },
        "required": ["field", "value"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.perf_counter()
        res = _get_res(ctx, params)
        win = res.resolve_window()
        if not win:
            return StepResult(ok=False, passed=False, error=f"未找到上位机窗口: {res.window_title!r}")
        field_key = str(params["field"])
        ctrl = MS1000_CONTROLS[field_key]
        value = str(params["value"])
        if bool(params.get("switch_to_config", True)):
            _click_tab(win, "config")
            time.sleep(0.2)
        offsets = res.log_watcher.mark()
        # 同步使用实测精确像素坐标
        lay = _mg_layout(win)
        ms1000_field_y = {"work_mode": 193, "exposure": 342, "gain": 380, "fps": 418}
        if field_key in ms1000_field_y:
            tx, ty = _click_client_xy(win, int(lay["left_w"] * 0.56), ms1000_field_y[field_key])
        else:
            tx, ty = _click_prop(win, ctrl["px"], ctrl["py"])
        time.sleep(0.15)
        if ctrl["class"] == "QComboBox":
            items = ctrl.get("items", [])
            if value not in items:
                return StepResult(ok=False, passed=False, error=f"{field_key} 不支持选项 {value!r}，可选: {items}")
            _send_hotkey("home")
            time.sleep(0.05)
            for _ in range(items.index(value)):
                _send_hotkey("down")
                time.sleep(0.05)
            _send_hotkey("enter")
        else:
            _send_hotkey("ctrl+a")
            time.sleep(0.05)
            _send_hotkey("backspace")
            time.sleep(0.05)
            _send_unicode_units(_utf16_units(value))
            time.sleep(0.05)
            _send_hotkey("enter")

        timeout_s = float(params.get("timeout_s", 5.0))
        rb_pat = re.compile(rf"SetSCPAttributeVal readback attr={re.escape(ctrl['attr'])} val=(?P<val>\S*)")
        matched = res.log_watcher.wait_for("comui", offsets["comui"], rb_pat, timeout_s=timeout_s)
        comui_text, _ = res.log_watcher.read_since("comui", offsets["comui"])
        m = rb_pat.search(comui_text)
        readback = m.group("val") if m else None
        ok_hit = f"SetSCPAttributeVal result attr={ctrl['attr']} ok=1" in comui_text
        expect_rb = str(params.get("expect_readback") or "")
        passed = bool(matched) and ok_hit and (not expect_rb or readback == expect_rb)
        err = ""
        if not ok_hit:
            err = f"未见到写入成功日志 (attr={ctrl['attr']})"
        elif expect_rb and readback != expect_rb:
            err = f"回读不符: 期望 {expect_rb!r}，实际 {readback!r}"
        return StepResult(
            ok=True,
            passed=passed,
            actual=f"{ctrl['label']} ← {value} (readback={readback})",
            error=err,
            duration_ms=(time.perf_counter() - t0) * 1000,
            output_var=readback,
            meta={"field": field_key, "attr": ctrl["attr"], "pos": [tx, ty], "readback": readback},
        )


class ScpUiToolbarActionStep(StepPlugin):
    action = "scp_ui.toolbar_action"
    group = "SCP 上位机"
    label = "执行图像区工具栏/右键命令"
    description = "通过 InspectorView 右键菜单执行工具栏命令（避开悬浮栏隐藏时机），并校验 SavedImage 落盘等副作用。"
    color = "#0891b2"
    lane = "channel"
    required_resource = "scp_ui"
    params_schema = {
        "type": "object",
        "properties": {
            "command": {"type": "string", "title": "命令", "enum": list(IMAGE_CONTEXT_MENU_ORDER.keys())},
            "wait_ms": {"type": "integer", "title": "执行后等待(ms)", "default": 600},
        },
        "required": ["command"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.perf_counter()
        res = _get_res(ctx, params)
        win = res.resolve_window()
        if not win:
            return StepResult(ok=False, passed=False, error=f"未找到上位机窗口: {res.window_title!r}")
        cmd_key = str(params["command"])
        item = IMAGE_CONTEXT_MENU_ORDER[cmd_key]
        saved_dir = res.app_dir / "SavedImage"
        before_saved = set(p.name for p in saved_dir.glob("*.png")) if saved_dir.is_dir() else set()

        ix, iy = TREE_ANCHORS["image_center"]
        _click_prop(win, ix, iy, button="right")
        time.sleep(0.2)
        for _ in range(int(item["index"]) + 1):
            _send_hotkey("down")
            time.sleep(0.04)
        _send_hotkey("enter")
        time.sleep(max(0.1, int(params.get("wait_ms", 600)) / 1000.0))

        meta: dict[str, Any] = {"command": cmd_key, "label": item["label"]}
        actual = f"已执行右键菜单: {item['label']}"
        passed = True
        if cmd_key == "save_current_image":
            after_saved = set(p.name for p in saved_dir.glob("*.png")) if saved_dir.is_dir() else set()
            new_files = sorted(after_saved - before_saved)
            meta["new_files"] = new_files
            passed = bool(new_files)
            actual += f" (新增 {len(new_files)} 张)"
            # 关闭提示框（默认确定）
            _send_hotkey("enter")
        return StepResult(ok=True, passed=passed, actual=actual, duration_ms=(time.perf_counter() - t0) * 1000, meta=meta)


class ScpUiAssertLogStep(StepPlugin):
    action = "scp_ui.assert_log"
    group = "SCP 上位机"
    label = "断言上位机原生日志"
    description = "读取 MGDevConfiger 的 GBK 日志增量（main/comui/devui/link_button/inspector），校验包含/不包含指定正则。"
    color = "#db2777"
    lane = "channel"
    required_resource = "scp_ui"
    params_schema = {
        "type": "object",
        "properties": {
            "channel": {"type": "string", "title": "日志通道", "enum": ["main", "comui", "devui", "link_button", "inspector"], "default": "main"},
            "bookmark": {"type": "string", "title": "起始基准名", "default": "scp_ui_base"},
            "contains": {"type": "string", "title": "期望包含正则(可选)", "default": ""},
            "not_contains": {"type": "string", "title": "禁止包含正则(可选)", "default": ""},
            "timeout_s": {"type": "number", "title": "等待包含出现的超时(秒)", "default": 2.0},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.perf_counter()
        res = _get_res(ctx, params)
        ch = str(params.get("channel") or "main")
        bm = _mark_key(res, ctx, str(params.get("bookmark") or "scp_ui_base"))
        off = int(bm.get(ch, 0))
        contains = str(params.get("contains") or "")
        not_contains = str(params.get("not_contains") or "")
        matched = ""
        if contains:
            hit = res.log_watcher.wait_for(ch, off, contains, timeout_s=float(params.get("timeout_s", 2.0)))
            if not hit:
                tail = res.log_watcher.read_tail_lines(ch, 6)
                return StepResult(
                    ok=True, passed=False,
                    actual=f"未命中 /{contains}/",
                    error=f"日志 {ch} 中未找到匹配 /{contains}/ 的记录",
                    duration_ms=(time.perf_counter() - t0) * 1000,
                    meta={"channel": ch, "offset": off, "tail": tail},
                )
            matched = hit
        text, _ = res.log_watcher.read_since(ch, off)
        if not_contains:
            m_bad = re.search(not_contains, text)
            if m_bad:
                return StepResult(
                    ok=True, passed=False,
                    actual=f"命中禁止项: {m_bad.group(0)[:100]}",
                    error=f"日志 {ch} 出现禁止匹配 /{not_contains}/",
                    duration_ms=(time.perf_counter() - t0) * 1000,
                    meta={"channel": ch, "bad_match": m_bad.group(0)},
                )
        return StepResult(
            ok=True,
            passed=True,
            actual=f"{ch}: 断言通过" + (f" ({matched[:60]})" if matched else f" (len={len(text)})"),
            duration_ms=(time.perf_counter() - t0) * 1000,
            meta={"channel": ch, "bytes_read": len(text), "matched": matched},
        )


class ScpUiCheckAnomaliesStep(StepPlugin):
    action = "scp_ui.check_anomalies"
    group = "SCP 上位机"
    label = "扫描上位机异常日志"
    description = "自动扫描 main 日志增量中的 msg(4)/non-ACK/invalid-length/未连接发送/超时/FD_CLOSE 等异常。"
    color = "#dc2626"
    lane = "channel"
    required_resource = "scp_ui"
    params_schema = {
        "type": "object",
        "properties": {
            "bookmark": {"type": "string", "title": "起始基准名", "default": "scp_ui_base"},
            "ignore_codes": {"type": "array", "title": "忽略的异常代码", "items": {"type": "string"}, "default": []},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.perf_counter()
        res = _get_res(ctx, params)
        bm = _mark_key(res, ctx, str(params.get("bookmark") or "scp_ui_base"))
        hits = res.log_watcher.scan_anomalies(bm, list(params.get("ignore_codes") or []))
        passed = not hits
        atts = []
        if hits:
            atts.append(Attachment(name="scp_ui_anomalies.json", content_type="application/json", content=json.dumps(hits, ensure_ascii=False, indent=2)))
        return StepResult(
            ok=True,
            passed=passed,
            actual=f"异常日志 {len(hits)} 条" + (f" ({hits[0]['code']})" if hits else ""),
            error=(f"检测到 {len(hits)} 条上位机异常日志: " + ", ".join(sorted({h['code'] for h in hits}))) if hits else "",
            duration_ms=(time.perf_counter() - t0) * 1000,
            output_var=hits,
            attachments=atts,
            meta={"anomalies": hits[:50]},
        )


class ScpUiSnapshotStep(StepPlugin):
    action = "scp_ui.get_ui_snapshot"
    group = "SCP 上位机"
    label = "采集上位机诊断快照"
    description = "抓取整窗 PNG、最近 main/comui 日志尾部、SavedImage 文件数与 .ui 控件清单作为证据包。"
    color = "#475569"
    lane = "channel"
    required_resource = "scp_ui"
    params_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "快照前缀", "default": "scp_ui_snap"},
            "include_ui_map": {"type": "boolean", "title": "附带实时解析的 MS1000.ui 控件表", "default": False},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.perf_counter()
        res = _get_res(ctx, params)
        name = str(params.get("name") or "scp_ui_snap")
        atts: list[Attachment] = []
        win = res.resolve_window()
        if win:
            cw, ch, png = _capture_window_png(win)
            atts.append(Attachment(name=f"{name}.png", content_type="image/png", content=png))
            dim = f"{cw}x{ch}"
        else:
            dim = "no-window"
        saved_dir = res.app_dir / "SavedImage"
        saved_count = len(list(saved_dir.glob("*.png"))) if saved_dir.is_dir() else 0
        diag: dict[str, Any] = {
            "window": win,
            "saved_image_count": saved_count,
            "main_tail": res.log_watcher.read_tail_lines("main", 10),
            "comui_tail": res.log_watcher.read_tail_lines("comui", 10),
        }
        if bool(params.get("include_ui_map", False)):
            diag["ms1000_controls"] = load_ui_controls(res.ui_dir / "MS1000.ui")
        atts.append(Attachment(name=f"{name}_diag.json", content_type="application/json", content=json.dumps(diag, ensure_ascii=False, indent=2)))
        return StepResult(
            ok=True,
            passed=True,
            actual=f"{dim} · SavedImage={saved_count}",
            duration_ms=(time.perf_counter() - t0) * 1000,
            attachments=atts,
            meta=diag,
        )


def register(registry: PluginRegistry) -> None:
    registry.register_resource(ScpUiResource)
    registry.register_step(ScpUiLaunchStep())
    registry.register_step(ScpUiCloseStep())
    registry.register_step(ScpUiSwitchTabStep())
    registry.register_step(ScpUiRefreshDevicesStep())
    registry.register_step(ScpUiConnectDeviceStep())
    registry.register_step(ScpUiDisconnectDeviceStep())
    registry.register_step(ScpUiClickControlStep())
    registry.register_step(ScpUiSetFieldStep())
    registry.register_step(ScpUiToolbarActionStep())
    registry.register_step(ScpUiAssertLogStep())
    registry.register_step(ScpUiCheckAnomaliesStep())
    registry.register_step(ScpUiSnapshotStep())
