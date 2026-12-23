# -*- coding: utf-8 -*-
"""
超轻量专用积木流程编辑器（只服务 02 端到端链路 flows/*.yaml，零多余菜单）
启动方式：scptest editor
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse

from .mock_device import temporary_mock
from .protocol import ROOT_DIR, SCPClient, load_param_entries
from .runners import flow_runner

FLOWS_DIR = ROOT_DIR / "flows"
EDITOR_HTML = Path(__file__).resolve().parent / "web" / "editor.html"

BLOCKS = [
    {"action": "connect_check", "label": "连接与版本自检", "color": "#0284c7", "mode": "none", "hint": "无需填写"},
    {"action": "set_param", "label": "写入参数", "color": "#0f766e", "mode": "param", "hint": "搜索 168 项参数"},
    {"action": "get_param", "label": "读取参数", "color": "#0d9488", "mode": "param", "hint": "搜索 168 项参数"},
    {"action": "trigger_decode", "label": "触发读码", "color": "#2563eb", "mode": "text", "hint": "如 CODE128:ABC;123 或 EMPTY"},
    {"action": "save_config", "label": "保存配置", "color": "#4f46e5", "mode": "none", "hint": "写入 Flash"},
    {"action": "power_cycle", "label": "断电重启", "color": "#d97706", "mode": "none", "hint": "输入等待ms"},
    {"action": "check_led", "label": "灯灭检查", "color": "#059669", "mode": "none", "hint": "无需填写"},
    {"action": "check_alive", "label": "存活检查", "color": "#059669", "mode": "none", "hint": "无需填写"},
    {"action": "sleep_ms", "label": "等待延时", "color": "#64748b", "mode": "none", "hint": "输入毫秒数"},
]

app = FastAPI(title="scptest 链路积木编辑器")


@app.get("/", response_class=HTMLResponse)
def index():
    return HTMLResponse(EDITOR_HTML.read_text(encoding="utf-8"))


@app.get("/api/meta")
def meta():
    return {"blocks": BLOCKS, "params": load_param_entries()}


@app.get("/api/flows")
def list_flows():
    FLOWS_DIR.mkdir(parents=True, exist_ok=True)
    out = []
    for p in sorted(FLOWS_DIR.glob("*.yaml")):
        d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        out.append({"file": p.name, "name": d.get("name", p.stem), "step_count": len(d.get("steps", []))})
    return out


@app.get("/api/flows/{fname}")
def get_flow(fname: str):
    p = FLOWS_DIR / fname
    if not p.is_file() or p.resolve().parent != FLOWS_DIR.resolve():
        raise HTTPException(404, "流程文件不存在")
    return yaml.safe_load(p.read_text(encoding="utf-8")) or {}


@app.put("/api/flows/{fname}")
def save_flow(fname: str, payload: dict[str, Any]):
    if not fname.endswith(".yaml"):
        fname += ".yaml"
    p = FLOWS_DIR / fname
    if p.resolve().parent != FLOWS_DIR.resolve():
        raise HTTPException(400, "非法文件名")
    FLOWS_DIR.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return {"ok": True, "file": p.name}


@app.post("/api/flows/{fname}/run")
def run_flow_mock(fname: str):
    p = FLOWS_DIR / fname
    if not p.is_file():
        raise HTTPException(404, "请先保存流程再运行")
    with temporary_mock() as (host, port, _st):
        with SCPClient(host, port) as client:
            return flow_runner.run(client, p, is_mock=True, cmdline=f"scptest flow run flows/{fname} --mock --json")
