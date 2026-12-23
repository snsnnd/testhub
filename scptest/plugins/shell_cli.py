# -*- coding: utf-8 -*-
"""通用命令行执行插件（适用于纯软件 CLI 工具、脚本、构建与运维检查）。"""
from __future__ import annotations

import subprocess
import time
from typing import Any

from ..core.contracts import Metric, StepPlugin, StepResult
from ..core.registry import PluginRegistry


class ShellExecStep(StepPlugin):
    action = "shell.exec"
    group = "系统与命令"
    label = "执行命令"
    color = "#334155"
    lane = "channel"
    params_schema = {
        "type": "object",
        "properties": {
            "command": {"type": "string", "title": "命令（支持 {{var}}）"},
            "cwd": {"type": "string", "title": "工作目录（可选）"},
            "timeout_s": {"type": "number", "title": "超时(秒)", "default": 30},
            "expect_exit_code": {"type": "integer", "title": "期望退出码", "default": 0},
            "expect_contains": {"type": "string", "title": "输出包含（可选）"},
        },
        "required": ["command"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        cmd = str(params.get("command") or "").strip()
        cwd = str(params.get("cwd") or "").strip() or None
        timeout_s = float(params.get("timeout_s", 30))
        expect_code = int(params.get("expect_exit_code", 0))
        expect_contains = str(params.get("expect_contains") or "")

        t0 = time.perf_counter()
        try:
            proc = subprocess.run(
                cmd,
                shell=True,
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=timeout_s,
            )
            dt = (time.perf_counter() - t0) * 1000.0
            stdout = (proc.stdout or "").strip()
            stderr = (proc.stderr or "").strip()
            code_ok = proc.returncode == expect_code
            body_ok = (not expect_contains) or (expect_contains in stdout or expect_contains in stderr)
            passed = code_ok and body_ok
            err = ""
            if not code_ok:
                err = f"退出码期望 {expect_code}，实际 {proc.returncode}" + (f": {stderr[:120]}" if stderr else "")
            elif not body_ok:
                err = f"输出未包含 '{expect_contains}'"
            return StepResult(
                ok=True,
                passed=passed,
                actual=stdout or stderr or f"exit={proc.returncode}",
                error=err,
                duration_ms=dt,
                output_var=stdout,
                metrics={"exit_code": proc.returncode, "latency_ms": round(dt, 2)},
                measurements=[Metric(name="shell_latency", value=round(dt, 2), unit="ms", passed=True)],
                meta={"exit_code": proc.returncode},
            )
        except subprocess.TimeoutExpired:
            return StepResult(ok=False, passed=False, error=f"命令执行超时 (>{timeout_s}s)")
        except Exception as exc:
            return StepResult(ok=False, passed=False, error=str(exc))


def register(registry: PluginRegistry) -> None:
    registry.register_step(ShellExecStep())
