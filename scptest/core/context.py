# -*- coding: utf-8 -*-
"""
运行上下文（RunContext）
统一托管：
  - 变量池与 {{var}} / {{a.b[0].c}} 模板插值（单占位符保留原始类型，支持 strict_vars）
  - 多资源句柄（by name）及资源锁
  - 快照与 Diff 记录
  - CancelToken 线程安全取消令牌（支持 wait() 可中断等待）
  - 事件分发（异常隔离的 ResultListener、Attachment 落盘与实时进度回调）
"""
from __future__ import annotations

import copy
import re
import threading
from typing import Any, Callable

from .contracts import Attachment, Metric, ResourcePlugin, ResultListener
from .expr import safe_eval_expr

_VAR_RE = re.compile(r"\{\{\s*([A-Za-z0-9_.\[\]\-\u4e00-\u9fa5]+)\s*\}\}")
_FULL_VAR_RE = re.compile(r"^\{\{\s*([A-Za-z0-9_.\[\]\-\u4e00-\u9fa5]+)\s*\}\}$")
_FULL_EXPR_RE = re.compile(r"^\{\{\s*(?:=|expr:)\s*(.+?)\s*\}\}$", re.DOTALL)
_INLINE_EXPR_RE = re.compile(r"\{\{\s*(?:=|expr:)\s*(.+?)\s*\}\}")
_PATH_SEG_RE = re.compile(r"([^\.\[\]]+)|\[(\d+)\]")
_MISSING = object()


def resolve_var_path(vars_map: dict[str, Any], expr: str) -> Any:
    """支持扁平键优先，其次按点号与数组下标（如 user.roles[0].name）读取嵌套变量。"""
    if expr in vars_map:
        return vars_map[expr]
    cur: Any = vars_map
    for m in _PATH_SEG_RE.finditer(expr):
        key, idx_s = m.group(1), m.group(2)
        if key is not None:
            if isinstance(cur, dict) and key in cur:
                cur = cur[key]
            else:
                return _MISSING
        elif idx_s is not None:
            idx = int(idx_s)
            if isinstance(cur, (list, tuple)) and 0 <= idx < len(cur):
                cur = cur[idx]
            else:
                return _MISSING
    return cur


class CancelToken:
    """线程安全的运行取消令牌（供 CLI Ctrl+C、Web UI 停止按钮、超时控制器使用）。"""

    def __init__(self) -> None:
        self._ev = threading.Event()
        self.reason: str = ""

    def cancel(self, reason: str = "用户取消") -> None:
        if not self.reason:
            self.reason = reason
        self._ev.set()

    def wait(self, timeout_s: float) -> bool:
        """可中断等待；若等待期间被取消立即返回 True，超时返回 False。"""
        if timeout_s <= 0:
            return self._ev.is_set()
        return self._ev.wait(timeout=timeout_s)

    @property
    def cancelled(self) -> bool:
        return self._ev.is_set()


class RunContext:
    def __init__(
        self,
        run_id: str,
        resources: dict[str, ResourcePlugin] | None = None,
        listeners: list[ResultListener] | None = None,
        initial_vars: dict[str, Any] | None = None,
        interface_items: list[dict[str, Any]] | None = None,
        cancel_token: CancelToken | None = None,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
        strict_vars: bool = False,
        env: str = "",
    ) -> None:
        self.run_id = run_id
        self.env = str(env or "").strip()
        self.resources: dict[str, ResourcePlugin] = dict(resources or {})
        self.resource_locks: dict[str, threading.RLock] = {
            name: threading.RLock() for name in self.resources
        }
        self.listeners: list[ResultListener] = list(listeners or [])
        self.vars: dict[str, Any] = {"last": ""}
        if initial_vars:
            self.vars.update(initial_vars)
        self.interface_items: list[dict[str, Any]] = list(interface_items or [])
        self.snapshots: dict[str, dict[str, Any]] = {}
        self.last_ok: bool = True
        self.cancel_token = cancel_token or CancelToken()
        self.on_progress = on_progress
        self.strict_vars = strict_vars
        self.listener_errors: list[str] = []
        self._emit_lock = threading.RLock()
        self._state_lock = threading.RLock()

    def spawn_branch(self) -> "RunContext":
        """为并行 fan-out 分支创建独立变量作用域（深拷贝可变容器，共享资源/监听器/取消令牌与锁）。"""
        cloned_vars: dict[str, Any] = {}
        for k, v in self.vars.items():
            try:
                cloned_vars[k] = copy.deepcopy(v)
            except Exception:
                cloned_vars[k] = v
        child = RunContext(
            run_id=self.run_id,
            resources=self.resources,
            listeners=self.listeners,
            initial_vars=cloned_vars,
            interface_items=self.interface_items,
            cancel_token=self.cancel_token,
            on_progress=self.on_progress,
            strict_vars=self.strict_vars,
        )
        child.resource_locks = self.resource_locks
        child.snapshots = self.snapshots
        child.listener_errors = self.listener_errors
        child._emit_lock = self._emit_lock
        child._state_lock = self._state_lock
        child.last_ok = self.last_ok
        return child

    def get_resource(self, name: str | None = None) -> ResourcePlugin:
        if name and name in self.resources:
            return self.resources[name]
        if not name:
            if "default" in self.resources:
                return self.resources["default"]
            if len(self.resources) == 1:
                return next(iter(self.resources.values()))
            if len(self.resources) > 1:
                names = ", ".join(sorted(self.resources))
                raise KeyError(f"存在多个资源（{names}）且无 'default'，请在节点显式指定 resource")
        raise KeyError(f"运行上下文中未找到资源: {name or 'default'}")

    def interpolate(self, value: Any) -> Any:
        """递归替换字符串 / 列表 / 字典中的 {{var}} 与 {{= expr}} 占位符。"""
        if isinstance(value, str):
            if "{{" not in value:
                return value
            m_expr = _FULL_EXPR_RE.match(value)
            if m_expr:
                return safe_eval_expr(m_expr.group(1), self.vars, strict=self.strict_vars)
            m_full = _FULL_VAR_RE.match(value)
            if m_full:
                resolved = resolve_var_path(self.vars, m_full.group(1))
                if resolved is _MISSING:
                    if self.strict_vars:
                        raise KeyError(f"未定义变量: {m_full.group(1)}")
                    return value
                return resolved

            def _repl_expr(m: re.Match[str]) -> str:
                return str(safe_eval_expr(m.group(1), self.vars, strict=self.strict_vars))

            def _repl(m: re.Match[str]) -> str:
                expr = m.group(1)
                resolved = resolve_var_path(self.vars, expr)
                if resolved is _MISSING:
                    if self.strict_vars:
                        raise KeyError(f"未定义变量: {expr}")
                    return m.group(0)
                return str(resolved)

            tmp = _INLINE_EXPR_RE.sub(_repl_expr, value)
            return _VAR_RE.sub(_repl, tmp)
        if isinstance(value, list):
            return [self.interpolate(v) for v in value]
        if isinstance(value, dict):
            return {k: self.interpolate(v) for k, v in value.items()}
        return value

    def _safe_notify(self, lis: ResultListener, hook: str, fn: Callable[[], Any]) -> Any:
        with self._emit_lock:
            try:
                return fn()
            except Exception as exc:
                lid = getattr(lis, "listener_id", "") or type(lis).__name__
                self.listener_errors.append(f"{lid}.{hook}: {exc}")
                return None

    def log(self, channel: str, message: str) -> None:
        for lis in self.listeners:
            self._safe_notify(lis, "on_log", lambda l=lis: l.on_log(self.run_id, channel, message))

    def emit_step_start(
        self,
        node_id: str,
        action: str,
        label: str,
        branch: str = "",
    ) -> None:
        for lis in self.listeners:
            self._safe_notify(
                lis,
                "on_step_start",
                lambda l=lis: l.on_step_start(self.run_id, node_id, action, label, branch),
            )

    def emit_step(self, record: dict[str, Any]) -> None:
        for lis in self.listeners:
            self._safe_notify(lis, "on_step_end", lambda l=lis: l.on_step_end(self.run_id, record))
        if self.on_progress is not None:
            meta = record.get("meta") or {}
            with self._emit_lock:
                try:
                    self.on_progress({
                        "phase": "end",
                        "run_id": self.run_id,
                        "step_no": record.get("step_no"),
                        "node_id": record.get("node_id"),
                        "action": record.get("action"),
                        "label": record.get("label", ""),
                        "branch": record.get("branch", ""),
                        "passed": record.get("passed"),
                        "skipped": bool(isinstance(meta, dict) and meta.get("skipped")),
                        "duration_ms": record.get("duration_ms"),
                        "actual": str(record.get("actual", ""))[:300],
                        "error": str(record.get("error", ""))[:300],
                    })
                except Exception:
                    pass

    def emit_metric(self, metric: Metric, step_no: int) -> None:
        for lis in self.listeners:
            self._safe_notify(lis, "on_metric", lambda l=lis: l.on_metric(self.run_id, metric, step_no))

    def emit_attachment(self, attachment: Attachment, step_no: int) -> list[str]:
        saved: list[str] = []
        for lis in self.listeners:
            out = self._safe_notify(
                lis, "on_attachment", lambda l=lis: l.on_attachment(self.run_id, step_no, attachment)
            )
            if out:
                saved.append(out)
        return saved

    def emit_start(self, manifest: dict[str, Any], plan_snapshot: dict[str, Any]) -> None:
        for lis in self.listeners:
            self._safe_notify(
                lis, "on_run_start", lambda l=lis: l.on_run_start(self.run_id, manifest, plan_snapshot)
            )

    def emit_end(
        self,
        summary: dict[str, Any],
        diff: list[dict[str, Any]],
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        outputs: dict[str, Any] = {}
        for lis in self.listeners:
            res = self._safe_notify(
                lis, "on_run_end", lambda l=lis: l.on_run_end(self.run_id, summary, diff, extra)
            )
            if isinstance(res, dict):
                outputs.update(res)
        return outputs
