# -*- coding: utf-8 -*-
"""
拟人操作插件（human）资源与 8 个原子步骤：
  - HumanResource   管理操作员画像(fast/normal/cautious/slow)、随机种子(seed)、目标窗口
  - human.move      贝塞尔曲线 + 缓动 + 微抖 + 可选过冲回正移动鼠标
  - human.hover     自然移动到目标并悬停（触发 tooltip / 悬浮工具栏）
  - human.click     移动 -> 瞄准停顿 -> 按住保持 -> 抬起（左/右/双击拟人节奏）
  - human.drag      拟人拖拽（适合拖动 ROI 框、滑块、分割条）
  - human.type      逐字输入（支持中文、标点停顿、可选错字退格重输模拟）
  - human.hotkey    错峰按下修饰键 -> 保持 -> 倒序抬起
  - human.scroll    分格滚轮滚动（带不均匀间隔）
  - human.think     截断对数正态思考/阅读停顿
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import math
import random
import time
from typing import Any

from ...core.contracts import ResourcePlugin, StepPlugin, StepResult
from ...core.registry import PluginRegistry
from ..desktop import (
    _IS_WIN,
    _MOUSEEVENTF_LEFTDOWN,
    _MOUSEEVENTF_LEFTUP,
    _MOUSEEVENTF_RIGHTDOWN,
    _MOUSEEVENTF_RIGHTUP,
    _VK_MAP,
    _INPUT,
    _INPUT_UNION,
    _MOUSEINPUT,
    _require_win,
    _send_unicode_units,
    _send_vk,
    _utf16_units,
    _window_entry,
    find_window,
    focus_window_by_hwnd,
)
from ..desktop.input_lock import InputLockManager
from .motion import (
    PROFILES,
    cubic_bezier_path,
    estimate_move_duration_ms,
    get_profile,
    sample_click_hold_ms,
    sample_dblclick_gap_ms,
    sample_dwell_ms,
    sample_think_ms,
    sample_typing_delays_ms,
    step_sleep_schedule,
)

_MOUSEEVENTF_WHEEL = 0x0800
_WHEEL_DELTA = 120


def _mouse_event_flag(flag: int, mouse_data: int = 0) -> None:
    inp = _INPUT(
        type=0,
        u=_INPUT_UNION(mi=_MOUSEINPUT(dx=0, dy=0, mouseData=mouse_data, dwFlags=flag, time=0, dwExtraInfo=None)),
    )
    ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))


def _cursor_pos() -> tuple[int, int]:
    pt = wt.POINT(0, 0)
    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
    return int(pt.x), int(pt.y)


def _sleep_cancelable(ctx: Any, ms: float) -> bool:
    """可被取消令牌中断的睡眠；返回 True 表示被取消。"""
    sec = max(0.0, ms / 1000.0)
    if sec <= 0:
        return False
    tok = getattr(ctx, "cancel_token", None) if ctx else None
    if tok is not None and hasattr(tok, "wait"):
        return bool(tok.wait(sec))
    time.sleep(sec)
    return False


class HumanResource(ResourcePlugin):
    resource_type = "human"
    display_name = "拟人操作执行器 (Human-Like)"
    description = "模拟真实操作员的鼠标轨迹、按键保持、逐字输入节奏与思考停顿；支持固定 seed 复现"
    exclusive = True
    config_schema = {
        "type": "object",
        "properties": {
            "profile": {"type": "string", "title": "操作员画像", "enum": list(PROFILES.keys()), "default": "normal"},
            "seed": {"type": "integer", "title": "随机种子(留空每次不同，填整数可复现)"},
            "speed_scale": {"type": "number", "title": "速度倍率(1.0=标准，<1更快，>1更慢)"},
            "window_title": {"type": "string", "title": "默认相对窗口标题(可选)", "default": ""},
            "dpi_aware": {"type": "boolean", "title": "启用 DPI 感知坐标", "default": True},
            "auto_lock_input": {"type": "boolean", "title": "运行期间锁定物理键鼠（ESC 解锁）", "default": False},
        },
    }

    def __init__(self) -> None:
        self.profile_name: str = "normal"
        self.speed_scale: float | None = None
        self.seed: int | None = None
        self.rng: random.Random = random.Random()
        self.window_title: str = ""
        self.active_hwnd: int = 0

    def connect(self, config: dict[str, Any]) -> None:
        if _IS_WIN:
            _require_win()
        self.profile_name = str(config.get("profile") or "normal")
        sc = config.get("speed_scale")
        self.speed_scale = float(sc) if sc not in (None, "") else None
        seed_cfg = config.get("seed")
        self.seed = int(seed_cfg) if seed_cfg not in (None, "") else None
        self.rng = random.Random(self.seed)
        self.window_title = str(config.get("window_title") or "")
        if _IS_WIN and self.window_title:
            win = find_window(self.window_title)
            self.active_hwnd = int(win["hwnd"]) if win else 0
        if _IS_WIN and bool(config.get("auto_lock_input", False)):
            lr = InputLockManager.get().lock(owner=self, max_duration_s=1800)
            if not lr.get("ok"):
                raise RuntimeError(f"human 自动锁定输入失败: {lr.get('error')}")

    def disconnect(self) -> None:
        try:
            InputLockManager.get().unlock(reason="disconnect", owner=self)
        except Exception:
            pass
        self.active_hwnd = 0

    def identity(self) -> dict[str, Any]:
        return {
            "resource_type": "human",
            "profile": self.profile_name,
            "seed": self.seed,
            "speed_scale": self.speed_scale,
            "window_title": self.window_title,
        }

    def effective_profile(self, params: dict[str, Any]) -> dict[str, Any]:
        pname = str(params.get("profile") or self.profile_name)
        sc = params.get("speed_scale")
        scale = float(sc) if sc not in (None, "") else self.speed_scale
        return get_profile(pname, scale)

    def resolve_window(self, params: dict[str, Any]) -> dict[str, Any] | None:
        _require_win()
        wt_q = str(params.get("window_title") or "").strip()
        if wt_q:
            return find_window(wt_q)
        if self.active_hwnd and ctypes.windll.user32.IsWindow(self.active_hwnd):
            entry = _window_entry(self.active_hwnd)
            if entry:
                return entry
        if self.window_title:
            win = find_window(self.window_title)
            if win:
                self.active_hwnd = int(win["hwnd"])
            return win
        return None


def _get_human(ctx: Any, params: dict[str, Any]) -> HumanResource:
    rn = str(params.get("resource") or "default")
    res = ctx.resources.get(rn) if ctx else None
    if isinstance(res, HumanResource):
        return res
    for obj in (ctx.resources.values() if ctx else ()):
        if isinstance(obj, HumanResource):
            return obj
    # 未声明 human 资源时提供临时默认实例（方便与 desktop/scp_ui 混用！）
    tmp = HumanResource()
    tmp.connect(params)
    return tmp


def _resolve_target_xy(
    hres: HumanResource,
    params: dict[str, Any],
    x_key: str = "x",
    y_key: str = "y",
    *,
    focus: bool = True,
) -> tuple[int, int, dict[str, Any] | None]:
    tx, ty = int(params[x_key]), int(params[y_key])
    win = hres.resolve_window(params)
    if win is None:
        if params.get("window_title") or hres.window_title:
            raise RuntimeError(f"未找到目标窗口: {params.get('window_title') or hres.window_title!r}")
        return tx, ty, None
    if focus:
        focus_window_by_hwnd(int(win["hwnd"]))
        win = _window_entry(int(win["hwnd"])) or win
    if bool(params.get("proportional", False)):
        tx = int(win["x"]) + int(round(int(win["width"]) * (tx / 1000.0)))
        ty = int(win["y"]) + int(round(int(win["height"]) * (ty / 1000.0)))
    else:
        tx += int(win["x"])
        ty += int(win["y"])
    return tx, ty, win


def _glide_to(ctx: Any, hres: HumanResource, tx: int, ty: int, prof: dict[str, Any], overshoot: bool | None = None) -> tuple[int, float, bool]:
    """返回 (轨迹点数, 预计耗时ms, 是否被取消)。"""
    sx, sy = _cursor_pos()
    dist = math.hypot(tx - sx, ty - sy)
    pts = cubic_bezier_path(sx, sy, tx, ty, hres.rng, profile=prof, overshoot=overshoot)
    total_ms = estimate_move_duration_ms(dist, prof, hres.rng)
    sleeps = step_sleep_schedule(len(pts), total_ms, hres.rng)
    user32 = ctypes.windll.user32
    for (px, py), wait_ms in zip(pts, sleeps):
        user32.SetCursorPos(px, py)
        if _sleep_cancelable(ctx, wait_ms):
            return len(pts), total_ms, True
    return len(pts), total_ms, False


def _add_jitter_xy(tx: int, ty: int, hres: HumanResource, jitter_px: int) -> tuple[int, int]:
    if jitter_px <= 0:
        return tx, ty
    return tx + hres.rng.randint(-jitter_px, jitter_px), ty + hres.rng.randint(-jitter_px, jitter_px)


# ---------------- 8 个拟人原子步骤 ----------------

class HumanMoveStep(StepPlugin):
    action = "human.move"
    group = "拟人操作"
    label = "拟人移动鼠标"
    description = "按三次贝塞尔曲线、缓入缓出、手部微抖与可选过冲回正平滑移动鼠标。"
    color = "#0ea5e9"
    lane = "channel"
    params_schema = {
        "type": "object",
        "properties": {
            "x": {"type": "integer", "title": "目标 X"},
            "y": {"type": "integer", "title": "目标 Y"},
            "window_title": {"type": "string", "title": "相对窗口标题(可选)", "default": ""},
            "proportional": {"type": "boolean", "title": "千分比窗口坐标(0~1000‰)", "default": False},
            "jitter_px": {"type": "integer", "title": "落点随机偏差半径(px)", "default": 2},
            "overshoot": {"type": "boolean", "title": "强制开启/关闭过冲回正"},
            "profile": {"type": "string", "title": "覆盖操作员画像", "enum": list(PROFILES.keys())},
        },
        "required": ["x", "y"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        _require_win()
        t0 = time.perf_counter()
        hres = _get_human(ctx, params)
        prof = hres.effective_profile(params)
        tx, ty, _ = _resolve_target_xy(hres, params)
        tx, ty = _add_jitter_xy(tx, ty, hres, max(0, int(params.get("jitter_px", 2))))
        ov = bool(params["overshoot"]) if "overshoot" in params else None
        n_pts, est_ms, cancelled = _glide_to(ctx, hres, tx, ty, prof, overshoot=ov)
        if cancelled:
            return StepResult(ok=False, passed=False, error="拟人移动被取消")
        return StepResult(
            ok=True,
            passed=True,
            actual=f"({tx},{ty}) · {n_pts} pts",
            duration_ms=(time.perf_counter() - t0) * 1000,
            meta={"target": [tx, ty], "points": n_pts, "est_ms": est_ms, "profile": prof["label"]},
        )


class HumanHoverStep(StepPlugin):
    action = "human.hover"
    group = "拟人操作"
    label = "拟人悬停"
    description = "平滑移动到目标后自然停留，适合测试 Qt Enter/Leave 悬浮工具栏与提示框。"
    color = "#06b6d4"
    lane = "channel"
    params_schema = {
        "type": "object",
        "properties": {
            "x": {"type": "integer", "title": "目标 X"},
            "y": {"type": "integer", "title": "目标 Y"},
            "dwell_ms": {"type": "number", "title": "悬停时长(ms)", "default": 600},
            "window_title": {"type": "string", "title": "相对窗口标题(可选)", "default": ""},
            "proportional": {"type": "boolean", "title": "千分比窗口坐标(0~1000‰)", "default": False},
            "profile": {"type": "string", "title": "覆盖操作员画像", "enum": list(PROFILES.keys())},
        },
        "required": ["x", "y"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        _require_win()
        t0 = time.perf_counter()
        hres = _get_human(ctx, params)
        prof = hres.effective_profile(params)
        tx, ty, _ = _resolve_target_xy(hres, params)
        n_pts, _, cancelled = _glide_to(ctx, hres, tx, ty, prof)
        if cancelled:
            return StepResult(ok=False, passed=False, error="拟人悬停被取消")
        dwell = float(params.get("dwell_ms", 600)) * hres.rng.uniform(0.88, 1.18)
        if _sleep_cancelable(ctx, dwell):
            return StepResult(ok=False, passed=False, error="拟人悬停被取消")
        return StepResult(
            ok=True,
            passed=True,
            actual=f"hover({tx},{ty}) {dwell:.0f}ms",
            duration_ms=(time.perf_counter() - t0) * 1000,
            meta={"target": [tx, ty], "points": n_pts, "dwell_ms": round(dwell, 1)},
        )


class HumanClickStep(StepPlugin):
    action = "human.click"
    group = "拟人操作"
    label = "拟人鼠标点击"
    description = "曲线移动 -> 落点前瞄准停顿 -> 按住(65~135ms) -> 抬起，可选点击后思考停顿。"
    color = "#6366f1"
    lane = "channel"
    params_schema = {
        "type": "object",
        "properties": {
            "x": {"type": "integer", "title": "目标 X"},
            "y": {"type": "integer", "title": "目标 Y"},
            "button": {"type": "string", "title": "按键", "enum": ["left", "right", "double"], "default": "left"},
            "window_title": {"type": "string", "title": "相对窗口标题(可选)", "default": ""},
            "proportional": {"type": "boolean", "title": "千分比窗口坐标(0~1000‰)", "default": False},
            "jitter_px": {"type": "integer", "title": "落点随机偏差半径(px)", "default": 2},
            "post_think": {"type": "boolean", "title": "点击后模拟人工观察停顿", "default": False},
            "profile": {"type": "string", "title": "覆盖操作员画像", "enum": list(PROFILES.keys())},
        },
        "required": ["x", "y"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        _require_win()
        t0 = time.perf_counter()
        hres = _get_human(ctx, params)
        prof = hres.effective_profile(params)
        tx, ty, _ = _resolve_target_xy(hres, params)
        tx, ty = _add_jitter_xy(tx, ty, hres, max(0, int(params.get("jitter_px", 2))))
        n_pts, _, cancelled = _glide_to(ctx, hres, tx, ty, prof)
        if cancelled or _sleep_cancelable(ctx, sample_dwell_ms(hres.rng, prof)):
            return StepResult(ok=False, passed=False, error="拟人点击被取消")

        btn = str(params.get("button") or "left")
        hold_ms = sample_click_hold_ms(hres.rng, prof)
        if btn == "right":
            _mouse_event_flag(_MOUSEEVENTF_RIGHTDOWN)
            _sleep_cancelable(ctx, hold_ms)
            _mouse_event_flag(_MOUSEEVENTF_RIGHTUP)
        elif btn == "double":
            _mouse_event_flag(_MOUSEEVENTF_LEFTDOWN)
            _sleep_cancelable(ctx, hold_ms * 0.85)
            _mouse_event_flag(_MOUSEEVENTF_LEFTUP)
            _sleep_cancelable(ctx, sample_dblclick_gap_ms(hres.rng, prof))
            _mouse_event_flag(_MOUSEEVENTF_LEFTDOWN)
            _sleep_cancelable(ctx, hold_ms * 0.90)
            _mouse_event_flag(_MOUSEEVENTF_LEFTUP)
        else:
            _mouse_event_flag(_MOUSEEVENTF_LEFTDOWN)
            _sleep_cancelable(ctx, hold_ms)
            _mouse_event_flag(_MOUSEEVENTF_LEFTUP)

        think_ms = 0.0
        if bool(params.get("post_think", False)):
            think_ms = sample_think_ms(hres.rng, prof)
            _sleep_cancelable(ctx, think_ms)

        return StepResult(
            ok=True,
            passed=True,
            actual=f"{btn}@({tx},{ty}) hold={hold_ms:.0f}ms",
            duration_ms=(time.perf_counter() - t0) * 1000,
            meta={"target": [tx, ty], "button": btn, "points": n_pts, "hold_ms": hold_ms, "post_think_ms": think_ms},
        )


class HumanDragStep(StepPlugin):
    action = "human.drag"
    group = "拟人操作"
    label = "拟人拖拽"
    description = "平滑移动到起点 -> 按住稳停 -> 曲线拖到终点 -> 稳停抬起（适合 ROI 框/滑块/分割条）。"
    color = "#8b5cf6"
    lane = "channel"
    params_schema = {
        "type": "object",
        "properties": {
            "x": {"type": "integer", "title": "起点 X"},
            "y": {"type": "integer", "title": "起点 Y"},
            "to_x": {"type": "integer", "title": "终点 X"},
            "to_y": {"type": "integer", "title": "终点 Y"},
            "window_title": {"type": "string", "title": "相对窗口标题(可选)", "default": ""},
            "proportional": {"type": "boolean", "title": "千分比窗口坐标(0~1000‰)", "default": False},
            "profile": {"type": "string", "title": "覆盖操作员画像", "enum": list(PROFILES.keys())},
        },
        "required": ["x", "y", "to_x", "to_y"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        _require_win()
        t0 = time.perf_counter()
        hres = _get_human(ctx, params)
        prof = hres.effective_profile(params)
        sx, sy, _ = _resolve_target_xy(hres, params, "x", "y")
        ex, ey, _ = _resolve_target_xy(hres, params, "to_x", "to_y", focus=False)
        _, _, cancelled = _glide_to(ctx, hres, sx, sy, prof, overshoot=False)
        if cancelled or _sleep_cancelable(ctx, sample_dwell_ms(hres.rng, prof)):
            return StepResult(ok=False, passed=False, error="拟人拖拽被取消")
        _mouse_event_flag(_MOUSEEVENTF_LEFTDOWN)
        try:
            if _sleep_cancelable(ctx, hres.rng.uniform(90.0, 180.0)):
                return StepResult(ok=False, passed=False, error="拟人拖拽被取消")
            # 拖拽比空手移动稍慢一些
            drag_prof = dict(prof)
            drag_prof["move_base_ms"] = float(prof["move_base_ms"]) * 1.45
            drag_prof["move_per_px_ms"] = float(prof["move_per_px_ms"]) * 1.35
            n_pts, _, cancelled = _glide_to(ctx, hres, ex, ey, drag_prof, overshoot=False)
            _sleep_cancelable(ctx, hres.rng.uniform(70.0, 150.0))
        finally:
            _mouse_event_flag(_MOUSEEVENTF_LEFTUP)
        if cancelled:
            return StepResult(ok=False, passed=False, error="拟人拖拽被取消")
        return StepResult(
            ok=True,
            passed=True,
            actual=f"drag ({sx},{sy})->({ex},{ey}) · {n_pts} pts",
            duration_ms=(time.perf_counter() - t0) * 1000,
            meta={"from": [sx, sy], "to": [ex, ey], "points": n_pts},
        )


class HumanTypeStep(StepPlugin):
    action = "human.type"
    group = "拟人操作"
    label = "拟人逐字输入"
    description = "按真实打字节拍逐字输入（标点/换行/中文/大写自动放慢），可选模拟输错退格重输。"
    color = "#7c3aed"
    lane = "channel"
    params_schema = {
        "type": "object",
        "properties": {
            "text": {"type": "string", "title": "输入文本"},
            "press_enter": {"type": "boolean", "title": "输完后按回车", "default": False},
            "typo_prob": {"type": "number", "title": "模拟错字并退格改正概率(0~0.3)", "default": 0.0, "minimum": 0, "maximum": 0.3},
            "profile": {"type": "string", "title": "覆盖操作员画像", "enum": list(PROFILES.keys())},
        },
        "required": ["text"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        _require_win()
        t0 = time.perf_counter()
        hres = _get_human(ctx, params)
        prof = hres.effective_profile(params)
        text = str(params["text"])
        typo_prob = max(0.0, min(0.3, float(params.get("typo_prob", 0.0))))
        delays = sample_typing_delays_ms(text, hres.rng, prof)
        typos = 0
        for ch, d_ms in zip(text, delays):
            if typo_prob > 0 and ch.isascii() and ch.isalnum() and hres.rng.random() < typo_prob:
                wrong = hres.rng.choice("asdfjklqwe")
                if wrong == ch:
                    wrong = "x"
                _send_unicode_units(_utf16_units(wrong))
                typos += 1
                _sleep_cancelable(ctx, hres.rng.uniform(140.0, 320.0))
                _send_vk(_VK_MAP["backspace"], False)
                _sleep_cancelable(ctx, hres.rng.uniform(45.0, 95.0))
                _send_vk(_VK_MAP["backspace"], True)
                _sleep_cancelable(ctx, hres.rng.uniform(90.0, 210.0))
            _send_unicode_units(_utf16_units(ch))
            if _sleep_cancelable(ctx, d_ms):
                return StepResult(ok=False, passed=False, error="拟人输入被取消")
        if bool(params.get("press_enter", False)):
            _sleep_cancelable(ctx, hres.rng.uniform(110.0, 280.0))
            _send_vk(_VK_MAP["enter"], False)
            _sleep_cancelable(ctx, hres.rng.uniform(45.0, 95.0))
            _send_vk(_VK_MAP["enter"], True)
        return StepResult(
            ok=True,
            passed=True,
            actual=f"{len(text)} 字 (模拟错字修正 {typos} 次)",
            duration_ms=(time.perf_counter() - t0) * 1000,
            meta={"length": len(text), "typos_fixed": typos},
        )


class HumanHotkeyStep(StepPlugin):
    action = "human.hotkey"
    group = "拟人操作"
    label = "拟人组合键"
    description = "修饰键错峰按下、保持自然时长、倒序错峰抬起。"
    color = "#9333ea"
    lane = "channel"
    params_schema = {
        "type": "object",
        "properties": {
            "keys": {"type": "string", "title": "组合键(如 ctrl+s / alt+f4 / enter)"},
            "profile": {"type": "string", "title": "覆盖操作员画像", "enum": list(PROFILES.keys())},
        },
        "required": ["keys"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        _require_win()
        t0 = time.perf_counter()
        hres = _get_human(ctx, params)
        prof = hres.effective_profile(params)
        parts = [p.strip().lower() for p in str(params["keys"]).split("+") if p.strip()]
        vks: list[int] = []
        for p in parts:
            if p in _VK_MAP:
                vks.append(_VK_MAP[p])
            elif len(p) == 1 and p.isalnum():
                vks.append(ord(p.upper()))
            else:
                return StepResult(ok=False, passed=False, error=f"不支持的按键: {p!r}")
        for idx, vk in enumerate(vks):
            _send_vk(vk, False)
            if idx + 1 < len(vks):
                _sleep_cancelable(ctx, hres.rng.uniform(45.0, 120.0))
        _sleep_cancelable(ctx, sample_click_hold_ms(hres.rng, prof))
        for vk in reversed(vks):
            _send_vk(vk, True)
            _sleep_cancelable(ctx, hres.rng.uniform(25.0, 75.0))
        return StepResult(ok=True, passed=True, actual=str(params["keys"]), duration_ms=(time.perf_counter() - t0) * 1000)


class HumanScrollStep(StepPlugin):
    action = "human.scroll"
    group = "拟人操作"
    label = "拟人滚轮滚动"
    description = "按真实手指拨动滚轮的节奏分格滚动（正数向上，负数向下）。"
    color = "#14b8a6"
    lane = "channel"
    params_schema = {
        "type": "object",
        "properties": {
            "notches": {"type": "integer", "title": "滚动格数(正=上，负=下)", "default": -3},
            "profile": {"type": "string", "title": "覆盖操作员画像", "enum": list(PROFILES.keys())},
        },
        "required": ["notches"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        _require_win()
        t0 = time.perf_counter()
        hres = _get_human(ctx, params)
        notches = int(params["notches"])
        direction = 1 if notches >= 0 else -1
        for i in range(abs(notches)):
            _mouse_event_flag(_MOUSEEVENTF_WHEEL, mouse_data=(direction * _WHEEL_DELTA) & 0xFFFFFFFF)
            if i + 1 < abs(notches):
                if _sleep_cancelable(ctx, hres.rng.uniform(75.0, 210.0)):
                    return StepResult(ok=False, passed=False, error="拟人滚轮被取消")
        return StepResult(ok=True, passed=True, actual=f"scroll {notches} notches", duration_ms=(time.perf_counter() - t0) * 1000)


class HumanThinkStep(StepPlugin):
    action = "human.think"
    group = "拟人操作"
    label = "拟人思考/观察停顿"
    description = "按截断对数正态分布停顿，模拟操作员阅读结果或犹豫思考，替代死板的固定 sleep。"
    color = "#64748b"
    lane = "channel"
    params_schema = {
        "type": "object",
        "properties": {
            "min_ms": {"type": "number", "title": "最短停顿(ms，可选)"},
            "max_ms": {"type": "number", "title": "最长停顿(ms，可选)"},
            "reason": {"type": "string", "title": "停顿语义说明(仅用于报告)", "default": ""},
            "profile": {"type": "string", "title": "覆盖操作员画像", "enum": list(PROFILES.keys())},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.perf_counter()
        hres = _get_human(ctx, params)
        prof = hres.effective_profile(params)
        lo = float(params["min_ms"]) if params.get("min_ms") not in (None, "") else None
        hi = float(params["max_ms"]) if params.get("max_ms") not in (None, "") else None
        wait_ms = sample_think_ms(hres.rng, prof, lo, hi)
        if _sleep_cancelable(ctx, wait_ms):
            return StepResult(ok=False, passed=False, error="拟人停顿被取消")
        reason = str(params.get("reason") or "")
        return StepResult(
            ok=True,
            passed=True,
            actual=f"think {wait_ms:.0f}ms" + (f" ({reason})" if reason else ""),
            duration_ms=(time.perf_counter() - t0) * 1000,
            meta={"wait_ms": wait_ms, "reason": reason, "profile": prof["label"]},
        )


def register(registry: PluginRegistry) -> None:
    registry.register_resource(HumanResource)
    registry.register_step(HumanMoveStep())
    registry.register_step(HumanHoverStep())
    registry.register_step(HumanClickStep())
    registry.register_step(HumanDragStep())
    registry.register_step(HumanTypeStep())
    registry.register_step(HumanHotkeyStep())
    registry.register_step(HumanScrollStep())
    registry.register_step(HumanThinkStep())
