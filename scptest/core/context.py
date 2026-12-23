# -*- coding: utf-8 -*-
"""
运行上下文（RunContext）
统一托管：
  - 变量池与 {{var}} 模板插值
  - 多资源句柄（by name）及自动清理
  - 快照与 Diff 记录
  - 事件分发（驱动 ResultListener）
"""
from __future__ import annotations

import re
from typing import Any

from .contracts import Attachment, Metric, ResourcePlugin, ResultListener

_VAR_RE = re.compile(r"\{\{\s*([A-Za-z0-9_.\u4e00-\u9fa5]+)\s*\}\}")


class RunContext:
    def __init__(
        self,
        run_id: str,
        resources: dict[str, ResourcePlugin] | None = None,
        listeners: list[ResultListener] | None = None,
        initial_vars: dict[str, Any] | None = None,
        interface_items: list[dict[str, Any]] | None = None,
    ) -> None:
        self.run_id = run_id
        self.resources: dict[str, ResourcePlugin] = dict(resources or {})
        self.listeners: list[ResultListener] = list(listeners or [])
        self.vars: dict[str, Any] = {"last": ""}
        if initial_vars:
            self.vars.update(initial_vars)
        self.interface_items: list[dict[str, Any]] = list(interface_items or [])
        self.snapshots: dict[str, dict[str, Any]] = {}
        self.last_ok: bool = True

    def get_resource(self, name: str | None = None) -> ResourcePlugin:
        if name and name in self.resources:
            return self.resources[name]
        if "default" in self.resources:
            return self.resources["default"]
        if len(self.resources) == 1:
            return next(iter(self.resources.values()))
        raise KeyError(f"运行上下文中未找到资源: {name or 'default'}")

    def interpolate(self, value: Any) -> Any:
        """递归替换字符串 / 列表 / 字典中的 {{var}} 占位符。"""
        if isinstance(value, str):
            if "{{" not in value:
                return value
            return _VAR_RE.sub(lambda m: str(self.vars.get(m.group(1), m.group(0))), value)
        if isinstance(value, list):
            return [self.interpolate(v) for v in value]
        if isinstance(value, dict):
            return {k: self.interpolate(v) for k, v in value.items()}
        return value

    def log(self, channel: str, message: str) -> None:
        for lis in self.listeners:
            lis.on_log(self.run_id, channel, message)

    def emit_step(self, record: dict[str, Any]) -> None:
        for lis in self.listeners:
            lis.on_step_end(self.run_id, record)

    def emit_metric(self, metric: Metric, step_no: int) -> None:
        for lis in self.listeners:
            lis.on_metric(self.run_id, metric, step_no)

    def emit_attachment(self, attachment: Attachment, step_no: int) -> list[str]:
        saved: list[str] = []
        for lis in self.listeners:
            out = lis.on_attachment(self.run_id, step_no, attachment)
            if out:
                saved.append(out)
        return saved

    def emit_start(self, manifest: dict[str, Any], plan_snapshot: dict[str, Any]) -> None:
        for lis in self.listeners:
            lis.on_run_start(self.run_id, manifest, plan_snapshot)

    def emit_end(
        self,
        summary: dict[str, Any],
        diff: list[dict[str, Any]],
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        outputs: dict[str, Any] = {}
        for lis in self.listeners:
            res = lis.on_run_end(self.run_id, summary, diff, extra)
            if isinstance(res, dict):
                outputs.update(res)
        return outputs
