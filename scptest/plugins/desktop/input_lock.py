# -*- coding: utf-8 -*-
"""
desktop 插件的物理鼠标/键盘输入锁定（Windows 低级钩子）。

设计要点：
  - WH_KEYBOARD_LL + WH_MOUSE_LL 安装在专用消息循环线程；
  - 仅拦截物理（非 INJECTED）输入，插件自身的 SendInput 注入输入照常放行；
  - 锁定时物理 ESC keydown 永远触发紧急解锁（回调内只设置标记 + PostThreadMessage，零阻塞）；
  - 解锁路径：显式 desktop.unlock_input / 引擎 teardown / DesktopResource.disconnect /
    max_duration_s 超时 / 钩子异常 fail-open；
  - 安装任一钩子失败会回滚另一钩子，不存在半锁状态。
  - 非 Windows 下模块可安全导入，调用 lock() 返回明确错误。
"""
from __future__ import annotations

import ctypes
import sys
import threading
import time
from typing import Any

_IS_WIN = sys.platform == "win32"

# ---- Win32 常量（保持模块在非 Windows 平台可导入，纯函数可单测） ----
WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_MBUTTONDOWN = 0x0207
WM_MBUTTONUP = 0x0208
WM_MOUSEWHEEL = 0x020A
WM_XBUTTONDOWN = 0x020B
WM_XBUTTONUP = 0x020C
WM_MOUSEHWHEEL = 0x020E
WM_APP = 0x8000
WM_APP_UNLOCK = WM_APP + 1
LLKHF_INJECTED = 0x10
LLMHF_INJECTED = 0x01
VK_ESCAPE = 0x1B

_MOUSE_BUTTON_MSGS = frozenset({
    WM_LBUTTONDOWN, WM_LBUTTONUP,
    WM_RBUTTONDOWN, WM_RBUTTONUP,
    WM_MBUTTONDOWN, WM_MBUTTONUP,
    WM_XBUTTONDOWN, WM_XBUTTONUP,
})
_MOUSE_WHEEL_MSGS = frozenset({WM_MOUSEWHEEL, WM_MOUSEHWHEEL})


def decide_keyboard_event(
    wparam: int,
    vk_code: int,
    flags: int,
    *,
    block_keyboard: bool = True,
    allow_injected: bool = True,
    emergency_vk: int = VK_ESCAPE,
) -> str:
    """纯判定函数，返回 allow / block / emergency。"""
    injected = bool(int(flags) & LLKHF_INJECTED)
    if injected:
        return "allow" if allow_injected else "block"
    is_down = int(wparam) in (WM_KEYDOWN, WM_SYSKEYDOWN)
    if is_down and int(vk_code) == int(emergency_vk):
        return "emergency"
    if not block_keyboard:
        return "allow"
    return "block"


def decide_mouse_event(
    wparam: int,
    flags: int,
    *,
    block_mouse_move: bool = True,
    block_mouse_buttons: bool = True,
    block_mouse_wheel: bool = True,
    allow_injected: bool = True,
) -> str:
    """纯判定函数，返回 allow / block。"""
    injected = bool(int(flags) & LLMHF_INJECTED)
    if injected:
        return "allow" if allow_injected else "block"
    wp = int(wparam)
    if wp == WM_MOUSEMOVE:
        return "block" if block_mouse_move else "allow"
    if wp in _MOUSE_BUTTON_MSGS:
        return "block" if block_mouse_buttons else "allow"
    if wp in _MOUSE_WHEEL_MSGS:
        return "block" if block_mouse_wheel else "allow"
    return "allow"


# 仅在 Windows 下定义 Win32 结构 / API 原型
if _IS_WIN:
    import ctypes.wintypes as wt

    class _KBDLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("vkCode", wt.DWORD),
            ("scanCode", wt.DWORD),
            ("flags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ctypes.c_void_p),
        ]

    class _MSLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("pt", wt.POINT),
            ("mouseData", wt.DWORD),
            ("flags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ctypes.c_void_p),
        ]

    _HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wt.WPARAM, wt.LPARAM)
    _API: dict[str, Any] = {}
    _API_LOCK = threading.Lock()

    def _configure_api() -> dict[str, Any]:
        global _API
        with _API_LOCK:
            if _API:
                return _API
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            user32.SetWindowsHookExW.argtypes = [ctypes.c_int, _HOOKPROC, ctypes.c_void_p, wt.DWORD]
            user32.SetWindowsHookExW.restype = ctypes.c_void_p
            user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, wt.WPARAM, wt.LPARAM]
            user32.CallNextHookEx.restype = ctypes.c_ssize_t
            user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
            user32.UnhookWindowsHookEx.restype = wt.BOOL
            user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
            user32.GetMessageW.restype = ctypes.c_int
            user32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]
            user32.PostThreadMessageW.restype = wt.BOOL
            kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
            kernel32.GetModuleHandleW.restype = ctypes.c_void_p
            kernel32.GetCurrentThreadId.argtypes = []
            kernel32.GetCurrentThreadId.restype = wt.DWORD
            kernel32.GetLastError.argtypes = []
            kernel32.GetLastError.restype = wt.DWORD
            _API = {
                "user32": user32,
                "kernel32": kernel32,
                "HOOKPROC": _HOOKPROC,
                "KBDLLHOOKSTRUCT": _KBDLLHOOKSTRUCT,
                "MSLLHOOKSTRUCT": _MSLLHOOKSTRUCT,
                "MSG": wt.MSG,
            }
            return _API


class InputLockSession:
    def __init__(self, manager: "InputLockManager", owner: Any, options: dict[str, Any]) -> None:
        self.manager = manager
        self.owner = owner
        self.options = options
        self.lock = threading.RLock()
        self.active = True
        self.ready = threading.Event()
        self.hook_done = threading.Event()
        self.install_error = ""
        self.thread_id = 0
        self.kb_hook: Any = None
        self.mouse_hook: Any = None
        self.blocked_kb = 0
        self.blocked_mouse = 0
        self.started_at = time.time()
        self.ended_at = 0.0
        self.unlock_reason = ""
        self.exit_reason = ""
        self.timer: threading.Timer | None = None
        self.thread: threading.Thread | None = None
        self._finalized = False

    def request_unlock_from_hook(self, reason: str) -> None:
        """在低级钩子回调内调用：只做标记 + PostThreadMessage，禁止阻塞/日志/加锁。"""
        if not self.unlock_reason:
            self.unlock_reason = reason
        try:
            api = _API
            tid = self.thread_id
            if tid and api:
                api["user32"].PostThreadMessageW(tid, WM_APP_UNLOCK, 0, 0)
        except Exception:
            pass


class _HookThread(threading.Thread):
    def __init__(self, session: InputLockSession) -> None:
        super().__init__(daemon=True, name="scptest-input-lock-hooks")
        self._session = session
        self._kb_proc: Any = None
        self._mouse_proc: Any = None

    def run(self) -> None:
        api = _configure_api()
        user32 = api["user32"]
        kernel32 = api["kernel32"]
        try:
            self._kb_proc = api["HOOKPROC"](self._kb_callback)
            self._mouse_proc = api["HOOKPROC"](self._mouse_callback)
            hmod = kernel32.GetModuleHandleW(None)
            kb = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._kb_proc, hmod, 0)
            if not kb:
                err = kernel32.GetLastError()
                self._session.install_error = f"SetWindowsHookExW(WH_KEYBOARD_LL) 失败, GetLastError={err}"
                return
            self._session.kb_hook = kb
            mouse = user32.SetWindowsHookExW(WH_MOUSE_LL, self._mouse_proc, hmod, 0)
            if not mouse:
                err = kernel32.GetLastError()
                user32.UnhookWindowsHookEx(kb)
                self._session.kb_hook = None
                self._session.install_error = f"SetWindowsHookExW(WH_MOUSE_LL) 失败, GetLastError={err}"
                return
            self._session.mouse_hook = mouse
            self._session.thread_id = int(kernel32.GetCurrentThreadId())
            self._session.ready.set()

            msg = api["MSG"]()
            while True:
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                if msg.message == WM_APP_UNLOCK:
                    break
        except Exception as exc:  # pragma: no cover - Windows 平台异常路径
            self._session.install_error = f"{type(exc).__name__}: {exc}"
        finally:
            try:
                if self._session.kb_hook:
                    api["user32"].UnhookWindowsHookEx(self._session.kb_hook)
                    self._session.kb_hook = None
                if self._session.mouse_hook:
                    api["user32"].UnhookWindowsHookEx(self._session.mouse_hook)
                    self._session.mouse_hook = None
            except Exception:
                pass
            self._session.active = False
            if not self._session.ended_at:
                self._session.ended_at = time.time()
            if not self._session.unlock_reason:
                self._session.unlock_reason = self._session.exit_reason or "hook_exit"
            self._session.hook_done.set()
            if not self._session.ready.is_set():
                self._session.ready.set()
            try:
                self._session.manager._on_hook_thread_exit(self._session)
            except Exception:
                pass

    def _kb_callback(self, code: int, wparam: int, lparam: int) -> int:
        try:
            if code < 0 or not self._session.active:
                return _API["user32"].CallNextHookEx(self._session.kb_hook, code, wparam, lparam)
            info = ctypes.cast(lparam, ctypes.POINTER(_KBDLLHOOKSTRUCT)).contents
            opts = self._session.options
            action = decide_keyboard_event(
                int(wparam),
                int(info.vkCode),
                int(info.flags),
                block_keyboard=bool(opts.get("block_keyboard", True)),
                allow_injected=bool(opts.get("allow_injected", True)),
                emergency_vk=int(opts.get("emergency_vk", VK_ESCAPE)),
            )
            if action == "allow":
                return _API["user32"].CallNextHookEx(self._session.kb_hook, code, wparam, lparam)
            self._session.blocked_kb += 1
            if action == "emergency":
                # 仅设置解锁请求并投递线程消息，吞掉本次物理 ESC
                self._session.request_unlock_from_hook("emergency_esc")
            return 1
        except Exception:
            # fail-open：回调异常时立即请求解锁并放行事件
            try:
                self._session.request_unlock_from_hook("hook_error")
                return _API["user32"].CallNextHookEx(self._session.kb_hook, code, wparam, lparam)
            except Exception:
                return 0

    def _mouse_callback(self, code: int, wparam: int, lparam: int) -> int:
        try:
            if code < 0 or not self._session.active:
                return _API["user32"].CallNextHookEx(self._session.mouse_hook, code, wparam, lparam)
            info = ctypes.cast(lparam, ctypes.POINTER(_MSLLHOOKSTRUCT)).contents
            opts = self._session.options
            action = decide_mouse_event(
                int(wparam),
                int(info.flags),
                block_mouse_move=bool(opts.get("block_mouse_move", True)),
                block_mouse_buttons=bool(opts.get("block_mouse_buttons", True)),
                block_mouse_wheel=bool(opts.get("block_mouse_wheel", True)),
                allow_injected=bool(opts.get("allow_injected", True)),
            )
            if action == "allow":
                return _API["user32"].CallNextHookEx(self._session.mouse_hook, code, wparam, lparam)
            self._session.blocked_mouse += 1
            return 1
        except Exception:
            try:
                self._session.request_unlock_from_hook("hook_error")
                return _API["user32"].CallNextHookEx(self._session.mouse_hook, code, wparam, lparam)
            except Exception:
                return 0


class InputLockManager:
    """进程级输入锁单例，管理当前唯一锁定会话。"""

    _instance: "InputLockManager | None" = None
    _instance_lock = threading.Lock()

    @classmethod
    def get(cls) -> "InputLockManager":
        with cls._instance_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._session: InputLockSession | None = None
        self._last_unlock: dict[str, Any] | None = None

    def _status_of(self, s: InputLockSession) -> dict[str, Any]:
        now = s.ended_at or time.time()
        return {
            "locked": bool(s.active),
            "owner": type(s.owner).__name__ if s.owner is not None else None,
            "started_at": s.started_at,
            "duration_s": round(max(0.0, now - s.started_at), 3),
            "blocked_keyboard_events": s.blocked_kb,
            "blocked_mouse_events": s.blocked_mouse,
            "options": dict(s.options),
            "unlock_reason": s.unlock_reason,
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            s = self._session
            if s is None or not s.active:
                out: dict[str, Any] = {"locked": False}
                if self._last_unlock:
                    out["last_unlock"] = dict(self._last_unlock)
                if s is not None and s.active is False:
                    out.update({k: v for k, v in self._status_of(s).items() if k != "locked"})
                return out
            return self._status_of(s)

    def lock(
        self,
        owner: Any = None,
        *,
        block_keyboard: bool = True,
        block_mouse_move: bool = True,
        block_mouse_buttons: bool = True,
        block_mouse_wheel: bool = True,
        allow_injected: bool = True,
        emergency_key: str = "esc",
        max_duration_s: float = 1800,
    ) -> dict[str, Any]:
        if not _IS_WIN:
            return {"ok": False, "error": "输入锁定仅支持 Windows 桌面环境"}
        if not (block_keyboard or block_mouse_move or block_mouse_buttons or block_mouse_wheel):
            return {"ok": False, "error": "block_keyboard / block_mouse_* 不能全部为 false"}
        key = str(emergency_key or "esc").strip().lower()
        if key not in ("esc", "escape"):
            return {"ok": False, "error": f"不支持的紧急退出键: {emergency_key!r}（当前仅支持 esc）"}
        try:
            max_s = float(max_duration_s)
        except (TypeError, ValueError):
            return {"ok": False, "error": f"max_duration_s 非法: {max_duration_s!r}"}
        if max_s < 0:
            return {"ok": False, "error": "max_duration_s 不能为负数"}

        with self._lock:
            cur = self._session
            if cur is not None and cur.active:
                out = {"ok": True, "already_locked": True, **self._status_of(cur)}
                return out
            opts = {
                "block_keyboard": bool(block_keyboard),
                "block_mouse_move": bool(block_mouse_move),
                "block_mouse_buttons": bool(block_mouse_buttons),
                "block_mouse_wheel": bool(block_mouse_wheel),
                "allow_injected": bool(allow_injected),
                "emergency_key": "esc",
                "emergency_vk": VK_ESCAPE,
                "max_duration_s": max_s,
            }
            session = InputLockSession(self, owner, opts)
            self._session = session
            th = _HookThread(session)
            session.thread = th
            th.start()

        ready = session.ready.wait(timeout=3.0)
        if not ready or session.install_error:
            # 回滚/清理安装失败的会话，确保不留下半锁状态
            try:
                if session.thread_id and _IS_WIN and _API:
                    _API["user32"].PostThreadMessageW(session.thread_id, WM_APP_UNLOCK, 0, 0)
            except Exception:
                pass
            session.hook_done.wait(timeout=1.0)
            with self._lock:
                if self._session is session:
                    self._session = None
            err = session.install_error or "安装低级键盘/鼠标钩子超时"
            return {"ok": False, "error": err}

        if max_s > 0:
            timer = threading.Timer(max_s, lambda: self.unlock(reason="timeout"))
            timer.daemon = True
            session.timer = timer
            timer.start()

        with self._lock:
            if not session.active:
                return {"ok": False, "error": session.install_error or "钩子线程在锁定后立即退出"}
            return {"ok": True, "already_locked": False, **self._status_of(session)}

    def unlock(self, reason: str = "explicit", owner: Any = None) -> dict[str, Any]:
        with self._lock:
            s = self._session
            if s is None or not s.active:
                out: dict[str, Any] = {"ok": True, "already_unlocked": True, **self.status()}
                return out
            if not s.unlock_reason:
                s.unlock_reason = str(reason or "explicit")
            if s.timer is not None:
                try:
                    s.timer.cancel()
                except Exception:
                    pass
                s.timer = None
            tid = s.thread_id
            kb_hook = s.kb_hook
            mouse_hook = s.mouse_hook

        posted = False
        if tid and _IS_WIN:
            try:
                posted = bool(_API["user32"].PostThreadMessageW(tid, WM_APP_UNLOCK, 0, 0))
            except Exception:
                posted = False
        s.hook_done.wait(timeout=2.0)
        if not s.hook_done.is_set() and _IS_WIN:
            # 消息泵未响应时兜底直接摘钩，避免输入永久被锁
            try:
                if kb_hook:
                    _API["user32"].UnhookWindowsHookEx(kb_hook)
                if mouse_hook:
                    _API["user32"].UnhookWindowsHookEx(mouse_hook)
            except Exception:
                pass
            s.active = False
            if not s.ended_at:
                s.ended_at = time.time()
            s.hook_done.set()
            self._on_hook_thread_exit(s)
        if s.thread is not None and s.thread.is_alive() and s.thread is not threading.current_thread():
            s.thread.join(timeout=0.5)
        with self._lock:
            info = dict(self._last_unlock) if self._last_unlock else {
                "reason": s.unlock_reason,
                "blocked_keyboard_events": s.blocked_kb,
                "blocked_mouse_events": s.blocked_mouse,
                "duration_s": round(max(0.0, (s.ended_at or time.time()) - s.started_at), 3),
            }
            return {"ok": True, "already_unlocked": False, "locked": False, **info}

    def _on_hook_thread_exit(self, session: InputLockSession) -> None:
        with self._lock:
            if session._finalized:
                return
            session._finalized = True
            session.active = False
            if not session.ended_at:
                session.ended_at = time.time()
            if session.timer is not None:
                try:
                    session.timer.cancel()
                except Exception:
                    pass
                session.timer = None
            reason = session.unlock_reason or session.exit_reason or "hook_exit"
            if self._session is session:
                self._last_unlock = {
                    "reason": reason,
                    "blocked_keyboard_events": session.blocked_kb,
                    "blocked_mouse_events": session.blocked_mouse,
                    "duration_s": round(max(0.0, session.ended_at - session.started_at), 3),
                    "owner": type(session.owner).__name__ if session.owner is not None else None,
                }
                self._session = None
