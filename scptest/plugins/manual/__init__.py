# -*- coding: utf-8 -*-
"""
通用人工确认/走查步骤插件（借鉴 OpenHTF UserInput Plug）
让原“08 人工走查”可以作为普通积木嵌入任意自动化测试流程中：
  - 支持 auto_result（供 CI / 无头环境自动通过或跳过）
  - 交互环境下在终端等待人工输入 y/n 及备注
"""
from __future__ import annotations

import sys
from typing import Any

from ...core.contracts import StepPlugin, StepResult
from ...core.registry import PluginRegistry


class ManualCheckStep(StepPlugin):
    action = "manual.check"
    group = "人工走查"
    label = "人工确认"
    color = "#d97706"
    lane = "manual"
    ports = ["pass", "fail"]
    params_schema = {
        "type": "object",
        "properties": {
            "prompt": {"type": "string", "title": "检查项说明"},
            "auto_result": {"type": "string", "title": "非交互模式默认结果（可选）", "enum": ["", "pass", "fail"]},
        },
        "required": ["prompt"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        prompt = str(params.get("prompt") or "请确认当前状态是否符合预期")
        auto_result = str(params.get("auto_result") or "").strip().lower()

        if auto_result in ("pass", "fail"):
            passed = auto_result == "pass"
            return StepResult(
                ok=True,
                passed=passed,
                actual=f"auto:{auto_result}",
                error="" if passed else f"人工检查预设未通过: {prompt}",
                next_port="pass" if passed else "fail",
                meta={"prompt": prompt, "mode": "auto"},
            )

        if not sys.stdin.isatty():
            return StepResult(
                ok=True,
                passed=False,
                actual="non-interactive",
                error=f"需要人工确认但当前为非交互环境: {prompt}",
                next_port="fail",
                meta={"prompt": prompt, "mode": "non-interactive"},
            )

        ans = input(f"[人工确认] {prompt} (y/n): ").strip().lower()
        passed = ans in ("y", "yes", "ok", "1", "pass")
        return StepResult(
            ok=True,
            passed=passed,
            actual=ans,
            error="" if passed else "人工判定未通过",
            next_port="pass" if passed else "fail",
            meta={"prompt": prompt, "mode": "interactive"},
        )


PACK_META = {
    "id": "manual",
    "name": "人工走查",
    "description": "需人工确认视觉/物理结果的交互步骤",
    "order": 60,
}


def register(registry: PluginRegistry) -> None:
    registry.register_step(ManualCheckStep())
