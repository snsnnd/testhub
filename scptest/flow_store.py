# -*- coding: utf-8 -*-
"""
项目级流程库（projects/<project_id>/flows/*.yaml）— 直接存储 GenericEngine 原生 Plan/Graph 格式。
零硬件依赖、零旧版兼容层。
"""
from __future__ import annotations

import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from .core import default_root_dir, project_subdir

ROOT_DIR = default_root_dir()

# 内置由引擎直接解释执行的控制节点元数据
BUILTIN_NODE_SPECS: list[dict[str, Any]] = [
    {
        "action": "control.loop",
        "group": "控制与断言",
        "label": "循环",
        "description": "图级循环节点（body 循环体 / done 完成后）",
        "color": "#7c3aed",
        "lane": "control",
        "ports": ["body", "done"],
        "required_resource": None,
        "params_schema": {
            "type": "object",
            "properties": {
                "count": {"type": "integer", "title": "循环次数", "default": 3},
                "var": {"type": "string", "title": "循环变量名", "default": "i"},
            },
            "required": ["count"],
        },
    },
    {
        "action": "control.call_flow",
        "group": "控制与断言",
        "label": "调用子流程",
        "description": "复用已有子流程（支持 flow_id 或内联 subflows）",
        "color": "#6366f1",
        "lane": "control",
        "ports": ["pass", "fail"],
        "required_resource": None,
        "params_schema": {
            "type": "object",
            "properties": {
                "flow_id": {"type": "string", "title": "子流程 ID"},
                "isolate_vars": {"type": "boolean", "title": "隔离子流程变量", "default": False},
            },
            "required": ["flow_id"],
        },
    },
    {
        "action": "control.for_each",
        "group": "控制与断言",
        "label": "遍历集合",
        "description": "遍历列表或 JSON 数组（body 循环体 / done 完成后）",
        "color": "#7c3aed",
        "lane": "control",
        "ports": ["body", "done"],
        "required_resource": None,
        "params_schema": {
            "type": "object",
            "properties": {
                "items": {"title": "列表或 {{var}}"},
                "var": {"type": "string", "title": "当前项变量名", "default": "item"},
                "index_var": {"type": "string", "title": "索引变量名(1起)", "default": "index"},
                "max_items": {"type": "integer", "title": "最大遍历数", "default": 200},
            },
            "required": ["items"],
        },
    },
    {
        "action": "control.while",
        "group": "控制与断言",
        "label": "条件循环",
        "description": "当安全表达式为真时重复执行（支持轮询等待，带上限保护）",
        "color": "#6d28d9",
        "lane": "control",
        "ports": ["body", "done"],
        "required_resource": None,
        "params_schema": {
            "type": "object",
            "properties": {
                "condition": {"type": "string", "title": "条件表达式（如 count < 5）"},
                "max_iters": {"type": "integer", "title": "最大次数", "default": 50},
                "var": {"type": "string", "title": "轮次变量名", "default": "i"},
                "interval_ms": {"type": "integer", "title": "轮询间隔(ms)", "default": 0},
            },
            "required": ["condition"],
        },
    },
]

PORT_LABELS: dict[str, str] = {
    "out": "",
    "always": "",
    "body": "循环体",
    "done": "完成后",
    "true": "满足",
    "false": "不满足",
    "pass": "通过",
    "fail": "失败",
}


def _safe_id(s: str) -> str:
    return re.sub(r"[^0-9A-Za-z._\-\u4e00-\u9fa5]+", "_", s.strip()).strip("_") or "flow"


def flows_dir(project_id: str) -> Path:
    return project_subdir(ROOT_DIR, project_id, "flows")


def runs_dir(project_id: str) -> Path:
    return project_subdir(ROOT_DIR, project_id, "runs")


def _flow_path(fid: str, project_id: str) -> Path:
    fd = flows_dir(project_id)
    safe = _safe_id(fid)
    p = (fd / f"{safe}.yaml").resolve()
    if p.parent != fd.resolve():
        raise ValueError(f"非法流程 ID: {fid!r}")
    return p


def _infer_category(d: dict[str, Any], fid: str, name: str, tags: list[str]) -> str:
    explicit = str(d.get("category") or "").strip()
    if explicit:
        return explicit
    hay = f"{fid} {name} {' '.join(tags)}".lower()
    if any(k in hay for k in ("destructive", "isolation", "破坏", "隔离")):
        return "破坏性隔离"
    if any(k in hay for k in ("ui", "desktop", "上位机", "mgdev", "human")):
        return "上位机 UI"
    if any(k in hay for k in ("perf", "stress", "kpi", "bench", "压测", "性能")):
        return "性能与压测"
    if any(k in hay for k in ("persist", "reboot", "upgrade", "持久化", "重启", "升级")):
        return "持久化与恢复"
    if any(k in hay for k in ("fuzz", "dirty", "boundary", "torture", "脏", "边界", "异常")):
        return "边界与异常"
    if any(k in hay for k in ("interface", "modbus", "protocol", "framing", "接口", "协议", "控制命令")):
        return "接口与协议"
    if any(k in hay for k in ("e2e", "biz", "regex", "timing", "ledger", "业务", "时序", "组合", "正则", "五本账", "production")):
        return "业务功能"
    return "其他"


def list_flows(q: str = "", project_id: str = "hub") -> list[dict[str, Any]]:
    fd = flows_dir(project_id)
    if not fd.is_dir():
        return []
    ql = q.strip().lower()
    out: list[dict[str, Any]] = []
    for p in sorted(fd.glob("*.yaml")):
        try:
            d = yaml.safe_load(p.read_text(encoding="utf-8-sig")) or {}
        except Exception:
            continue
        fid = str(d.get("id") or p.stem)
        name = str(d.get("name") or fid)
        desc = str(d.get("description") or "")
        tags = [str(t) for t in (d.get("tags") or []) if t]
        category = _infer_category(d, fid, name, tags)
        if ql and ql not in f"{fid} {name} {desc} {category} {' '.join(tags)}".lower():
            continue
        nodes = d.get("nodes") or []
        steps = d.get("steps") or []
        edges = d.get("edges") or []
        node_count = len(nodes) if nodes else len(steps)
        edge_count = len(edges) if nodes else max(0, len(steps) - 1)
        has_branch = any(e.get("port") not in ("", "out", "always", None) for e in edges)
        is_destructive = any(str(t).lower() in ("destructive", "danger") for t in tags) or category == "破坏性隔离"
        out.append({
            "id": fid,
            "project_id": project_id,
            "name": name,
            "description": desc,
            "category": category,
            "tags": tags,
            "destructive": is_destructive,
            "node_count": node_count,
            "edge_count": edge_count,
            "has_branch": has_branch,
            "updated_at": d.get("updated_at") or datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
        })
    return out


def load_flow(fid: str, project_id: str = "hub") -> dict[str, Any]:
    p = _flow_path(fid, project_id)
    if not p.is_file():
        raise FileNotFoundError(f"项目 {project_id} 中找不到流程: {fid}")
    d = yaml.safe_load(p.read_text(encoding="utf-8-sig")) or {}
    d.setdefault("id", fid)
    d["project_id"] = project_id
    d.setdefault("name", fid)
    d.setdefault("description", "")
    d.setdefault("mode", "once")
    d.setdefault("resources", {})
    d.setdefault("nodes", [])
    d.setdefault("edges", [])
    return d


def save_flow(data: dict[str, Any], project_id: str = "hub") -> dict[str, Any]:
    fd = flows_dir(project_id)
    fd.mkdir(parents=True, exist_ok=True)
    fid = _safe_id(str(data.get("id") or data.get("name") or "flow"))
    payload = dict(data)
    payload["id"] = fid
    payload["project_id"] = project_id
    payload.setdefault("name", fid)
    payload.setdefault("mode", "once")
    payload.setdefault("resources", {})
    payload.setdefault("nodes", [])
    payload.setdefault("edges", [])
    payload["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _flow_path(fid, project_id).write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return payload


def delete_flow(fid: str, project_id: str = "hub") -> bool:
    p = _flow_path(fid, project_id)
    if not p.is_file():
        return False
    p.unlink()
    return True


def list_flow_reports(project_id: str = "hub") -> list[dict[str, Any]]:
    rd = runs_dir(project_id)
    if not rd.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for d in sorted(rd.iterdir(), reverse=True):
        if not d.is_dir() or not (d / "manifest.json").is_file():
            continue
        if (d / "results.json").is_file():
            continue
        try:
            m = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
            s = json.loads((d / "summary.json").read_text(encoding="utf-8")) if (d / "summary.json").is_file() else {}
            out.append({
                "run_id": d.name,
                "flow_id": m.get("plan_id", ""),
                "flow_name": m.get("plan_name", d.name),
                "mode": m.get("mode", "once"),
                "finished_at": m.get("started_at", ""),
                "summary": s,
                "has_report": (d / "report.html").is_file(),
            })
        except Exception:
            continue
    return out


def load_flow_report(run_id: str, project_id: str = "hub") -> dict[str, Any] | None:
    rd = runs_dir(project_id)
    d = (rd / run_id).resolve()
    if not d.is_dir() or d.parent != rd.resolve():
        return None
    mp = d / "manifest.json"
    if not mp.is_file():
        return None
    manifest = json.loads(mp.read_text(encoding="utf-8"))
    summary = json.loads((d / "summary.json").read_text(encoding="utf-8")) if (d / "summary.json").is_file() else {}
    diff = json.loads((d / "config_diff.json").read_text(encoding="utf-8")) if (d / "config_diff.json").is_file() else []
    steps: list[dict[str, Any]] = []
    sp = d / "steps.jsonl"
    if sp.is_file():
        for line in sp.read_text(encoding="utf-8").splitlines():
            if line.strip():
                steps.append(json.loads(line))
    return {
        "run_id": run_id,
        "manifest": manifest,
        "summary": summary,
        "config_diff": diff,
        "steps": steps,
        "has_report": (d / "report.html").is_file(),
    }


def delete_flow_report(run_id: str, project_id: str = "hub") -> bool:
    rd = runs_dir(project_id)
    d = (rd / run_id).resolve()
    if not d.is_dir() or d.parent != rd.resolve():
        return False
    shutil.rmtree(d, ignore_errors=True)
    return True
