# -*- coding: utf-8 -*-
"""通用控制流与断言插件（与任何硬件/软件协议无关）。"""
from __future__ import annotations

import time
from typing import Any

from ..core.contracts import StepPlugin, StepResult
from ..core.registry import PluginRegistry
from ..repro import eval_expect


class SetVarStep(StepPlugin):
    action = "control.set_var"
    group = "控制与断言"
    label = "设置变量"
    color = "#0891b2"
    lane = "control"
    params_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "变量名"},
            "value": {"type": "string", "title": "变量值（支持 {{var}}）"},
        },
        "required": ["name", "value"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        name = str(params.get("name") or "").strip()
        val = params.get("value", "")
        if not name:
            return StepResult(ok=False, passed=False, error="变量名不能为空")
        ctx.vars[name] = val
        return StepResult(ok=True, passed=True, actual=val, output_var=val)


class SleepStep(StepPlugin):
    action = "control.sleep"
    group = "控制与断言"
    label = "等待延时"
    color = "#64748b"
    lane = "control"
    params_schema = {
        "type": "object",
        "properties": {
            "ms": {"type": "integer", "title": "延时(ms)", "default": 100},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        ms = max(0, int(params.get("ms", 100)))
        time.sleep(ms / 1000.0)
        return StepResult(ok=True, passed=True, actual=f"{ms}ms")


class AssertStep(StepPlugin):
    action = "control.assert"
    group = "控制与断言"
    label = "条件断言"
    color = "#059669"
    lane = "control"
    ports = ["pass", "fail"]
    params_schema = {
        "type": "object",
        "properties": {
            "actual": {"type": "string", "title": "实际值（支持 {{var}}）"},
            "op": {"type": "string", "title": "比较符", "default": "eq", "enum": ["eq", "neq", "contains", "regex", "range", "not_empty", "ok", "fail"]},
            "expected": {"type": "string", "title": "期望值"},
        },
        "required": ["actual"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        actual = str(params.get("actual", ""))
        op = str(params.get("op") or "eq")
        expected = str(params.get("expected") if params.get("expected") is not None else "")
        passed, err = eval_expect(op, expected, True, actual)
        return StepResult(
            ok=True,
            passed=passed,
            actual=actual,
            error=err,
            next_port="pass" if passed else "fail",
        )


class BranchStep(StepPlugin):
    action = "control.branch"
    group = "控制与断言"
    label = "条件分支"
    color = "#7c3aed"
    lane = "control"
    ports = ["true", "false"]
    params_schema = {
        "type": "object",
        "properties": {
            "actual": {"type": "string", "title": "判断值"},
            "op": {"type": "string", "title": "比较符", "default": "eq"},
            "expected": {"type": "string", "title": "期望值"},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        actual = str(params.get("actual", ""))
        op = str(params.get("op") or "eq")
        expected = str(params.get("expected") if params.get("expected") is not None else "")
        matched, _ = eval_expect(op, expected, True, actual)
        return StepResult(ok=True, passed=True, actual=actual, next_port="true" if matched else "false")


class SnapshotStep(StepPlugin):
    action = "control.snapshot"
    group = "控制与断言"
    label = "状态快照"
    color = "#0284c7"
    lane = "control"
    params_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "快照名", "default": "base"},
            "resource": {"type": "string", "title": "资源名", "default": "default"},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        snap_name = str(params.get("name") or "base")
        res = ctx.get_resource(params.get("resource"))
        snap = res.snapshot()
        ctx.snapshots[snap_name] = snap
        return StepResult(ok=True, passed=True, actual=f"captured {len(snap)} keys")


class DiffCheckStep(StepPlugin):
    action = "control.diff_check"
    group = "控制与断言"
    label = "快照对比"
    color = "#0369a1"
    lane = "control"
    params_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "快照名", "default": "base"},
            "resource": {"type": "string", "title": "资源名", "default": "default"},
            "expect_changes": {"type": "integer", "title": "期望变更数", "default": 0},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        snap_name = str(params.get("name") or "base")
        expect_changes = int(params.get("expect_changes", 0))
        res = ctx.get_resource(params.get("resource"))
        before = ctx.snapshots.get(snap_name) or {}
        after = res.snapshot()
        changes = [k for k in set(before) | set(after) if before.get(k) != after.get(k)]
        passed = len(changes) == expect_changes
        return StepResult(
            ok=True,
            passed=passed,
            actual=len(changes),
            error="" if passed else f"期望变化 {expect_changes} 项，实际变化 {len(changes)} 项: {changes[:5]}",
            metrics={"diff_count": len(changes)},
        )


def register(registry: PluginRegistry) -> None:
    registry.register_step(SetVarStep())
    registry.register_step(SleepStep())
    registry.register_step(AssertStep())
    registry.register_step(BranchStep())
    registry.register_step(SnapshotStep())
    registry.register_step(DiffCheckStep())
