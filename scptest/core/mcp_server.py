# -*- coding: utf-8 -*-
"""
通用轻量 MCP Server（Model Context Protocol, JSON-RPC 2.0 over stdio）
借鉴 OpenTAP 的 AI-Composable 理念，零新增第三方依赖：
直接向 AI Agent 暴露内核能力：
  - list_plugins    发现所有已注册插件与 JSON Schema
  - run_plan        执行通用测试计划（支持 Mock）
  - list_runs       列出历史运行记录
  - inspect_run     读取指定运行的汇总、失败步骤与状态 Diff
  - detect_importer 识别并预览接口导入结果
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from ..protocol import ROOT_DIR
from .engine import GenericEngine
from .registry import PluginRegistry, get_default_registry
from .storage import LocalFileStorage

PROTOCOL_VERSION = "2024-11-05"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_plugins",
        "description": "列出所有已注册的步骤、资源、导入器与监听器插件及其 params_schema。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "run_plan",
        "description": "使用通用执行引擎运行一个测试计划，并自动生成复现包与离线 HTML 报告。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "plan": {"type": "object", "description": "符合 GenericEngine 格式的测试计划对象"},
                "use_mock": {"type": "boolean", "description": "是否启用 Mock 资源", "default": True},
                "mock_options": {"type": "object", "description": "可选 Mock 配置（如故障注入）"},
            },
            "required": ["plan"],
        },
    },
    {
        "name": "list_runs",
        "description": "列出最近的历史测试运行记录。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "default": "default"},
                "limit": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "inspect_run",
        "description": "读取指定 run_id 的证据包（manifest/summary/failed_steps/config_diff），用于失败定位。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "project_id": {"type": "string", "default": "default"},
            },
            "required": ["run_id"],
        },
    },
]


class TestHubMCPServer:
    def __init__(self, registry: PluginRegistry | None = None, root_dir: Path | None = None) -> None:
        self.registry = registry or get_default_registry()
        self.storage = LocalFileStorage(root_dir or ROOT_DIR)
        self.engine = GenericEngine(self.registry)

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        args = arguments or {}
        if name == "list_plugins":
            return self.registry.describe_all()

        if name == "run_plan":
            plan = args.get("plan")
            if not isinstance(plan, dict):
                raise ValueError("plan 必须为 JSON 对象")
            listeners = [
                self.registry.create_listener(lid)
                for lid in ("repro_bundle", "html_report")
                if lid in self.registry.describe_all()["listeners"]
            ]
            res = self.engine.run(
                plan,
                listeners=listeners,
                use_mock=bool(args.get("use_mock", True)),
                mock_options=args.get("mock_options"),
                command_line=f"mcp:run_plan({plan.get('id', 'custom')})",
            )
            return {
                "run_id": res["run_id"],
                "summary": res["summary"],
                "repro_dir": res.get("repro_dir", ""),
                "report_html": res.get("report_html", ""),
            }

        if name == "list_runs":
            project_id = str(args.get("project_id") or "default")
            limit = max(1, int(args.get("limit", 20)))
            return {"runs": self.storage.list_runs(project_id)[:limit]}

        if name == "inspect_run":
            run_id = str(args.get("run_id") or "")
            project_id = str(args.get("project_id") or "default")
            runs_dir = self.storage._kind_dir("runs", project_id).resolve()
            rdir = (runs_dir / run_id).resolve()
            if rdir == runs_dir or not rdir.is_relative_to(runs_dir):
                raise ValueError(f"非法 run_id: {run_id!r}")
            if not rdir.is_dir():
                raise FileNotFoundError(f"找不到运行记录: {run_id}")

            def _rj(fname: str, default: Any) -> Any:
                p = rdir / fname
                return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else default

            steps = []
            sp = rdir / "steps.jsonl"
            if sp.is_file():
                for line in sp.read_text(encoding="utf-8").splitlines():
                    if line.strip():
                        steps.append(json.loads(line))
            failed_steps = [s for s in steps if not s.get("passed", True)]
            return {
                "run_id": run_id,
                "manifest": _rj("manifest.json", {}),
                "summary": _rj("summary.json", {}),
                "config_diff": _rj("config_diff.json", []),
                "failed_steps": failed_steps,
                "total_steps": len(steps),
                "repro_dir": str(rdir),
            }

        raise KeyError(f"未知 MCP 工具: {name}")

    def handle_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        method = msg.get("method")
        msg_id = msg.get("id")
        params = msg.get("params") or {}

        if method == "notifications/initialized":
            return None

        try:
            if method == "initialize":
                result: Any = {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "scptest-mcp", "version": "0.1.0"},
                }
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                payload = self.call_tool(str(params.get("name") or ""), params.get("arguments"))
                result = {
                    "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
                    "isError": False,
                }
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }
            return {"jsonrpc": "2.0", "id": msg_id, "result": result}
        except Exception as exc:
            if method == "tools/call":
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": str(exc)}],
                        "isError": True,
                    },
                }
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32000, "message": str(exc)},
            }

    def serve_stdio(self) -> None:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception:
                continue
            resp = self.handle_message(msg)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()


def main() -> None:
    TestHubMCPServer().serve_stdio()


if __name__ == "__main__":
    main()
