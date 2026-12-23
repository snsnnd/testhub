# -*- coding: utf-8 -*-
"""
流程库 (flows/*.yaml) — 节点连线图（Graph）模型
- 同时兼容旧版线性 `steps` YAML（加载时自动排版转换为 `nodes` + `edges`）
- 覆盖 4 大类原子积木：
  1. 接口与变量：读取参数 / 写入参数 / 存变量 / 快照 / 快照对比 / 自动还原
  2. 设备动作：连接自检 / 触发读码 / 保存配置 / 断电重启 / 灯灭检查 / 存活检查 / 遥测采集 / 恢复出厂
  3. 流程控制：循环 (body/done) / 条件分支 (true/false) / 等待延时
  4. 断言：变量/表达式断言 (pass/fail)
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from . import if_config
from .protocol import ROOT_DIR

FLOWS_DIR = ROOT_DIR / "flows"

ATOMS: list[dict[str, Any]] = [
    # 接口与变量
    {
        "action": "get_param", "group": "接口与变量", "label": "读取参数", "color": "#0d9488",
        "target_mode": "param", "target_hint": "从接口配置集选择", "value_hint": "无需填写",
        "default_op": "ok", "ports": ["out"], "has_var": True, "lane": "device",
    },
    {
        "action": "set_param", "group": "接口与变量", "label": "写入参数", "color": "#0f766e",
        "target_mode": "param", "target_hint": "从接口配置集选择", "value_hint": "写入值（支持 {{var}}）",
        "default_op": "ok", "ports": ["out"], "has_var": False, "lane": "device",
    },
    {
        "action": "save_var", "group": "接口与变量", "label": "设置变量", "color": "#0891b2",
        "target_mode": "none", "target_hint": "无需填写", "value_hint": "变量值（支持 {{last}}）",
        "default_op": "ok", "ports": ["out"], "has_var": True, "lane": "control",
    },
    {
        "action": "snapshot", "group": "接口与变量", "label": "参数快照", "color": "#0284c7",
        "target_mode": "text", "target_hint": "快照名，如 base", "value_hint": "无需填写",
        "default_op": "ok", "ports": ["out"], "has_var": False, "lane": "device",
    },
    {
        "action": "diff_check", "group": "接口与变量", "label": "对比快照", "color": "#0369a1",
        "target_mode": "text", "target_hint": "快照名，如 base", "value_hint": "期望变化数(默认0)",
        "default_op": "ok", "ports": ["out"], "has_var": False, "lane": "control",
    },
    {
        "action": "restore_all", "group": "接口与变量", "label": "自动还原", "color": "#059669",
        "target_mode": "none", "target_hint": "无需填写", "value_hint": "无需填写",
        "default_op": "ok", "ports": ["out"], "has_var": False, "lane": "device",
    },
    # 设备动作
    {
        "action": "connect_check", "group": "设备动作", "label": "连接自检", "color": "#2563eb",
        "target_mode": "none", "target_hint": "无需填写", "value_hint": "无需填写",
        "default_op": "ok", "ports": ["out"], "has_var": False, "lane": "device",
    },
    {
        "action": "trigger_decode", "group": "设备动作", "label": "触发读码", "color": "#1d4ed8",
        "target_mode": "text", "target_hint": "如 CODE128:ABC;123 或 EMPTY", "value_hint": "可选",
        "default_op": "eq", "ports": ["out"], "has_var": True, "lane": "channel",
    },
    {
        "action": "capture_image", "group": "设备动作", "label": "抓取图像", "color": "#0284c7",
        "target_mode": "text", "target_hint": "默认 图像检测器-4", "value_hint": "无需填写",
        "default_op": "ok", "ports": ["out"], "has_var": False, "lane": "channel",
    },
    {
        "action": "save_config", "group": "设备动作", "label": "保存配置", "color": "#4f46e5",
        "target_mode": "none", "target_hint": "无需填写", "value_hint": "无需填写",
        "default_op": "ok", "ports": ["out"], "has_var": False, "lane": "device",
    },
    {
        "action": "power_cycle", "group": "设备动作", "label": "断电重启", "color": "#d97706",
        "target_mode": "none", "target_hint": "无需填写", "value_hint": "等待上电(ms)，如 200",
        "default_op": "ok", "ports": ["out"], "has_var": False, "lane": "device",
    },
    {
        "action": "telemetry", "group": "设备动作", "label": "遥测采集", "color": "#0ea5e9",
        "target_mode": "none", "target_hint": "无需填写", "value_hint": "无需填写",
        "default_op": "ok", "ports": ["out"], "has_var": True, "lane": "channel",
    },
    {
        "action": "check_led", "group": "设备动作", "label": "灯灭检查", "color": "#10b981",
        "target_mode": "none", "target_hint": "无需填写", "value_hint": "无需填写",
        "default_op": "ok", "ports": ["out"], "has_var": False, "lane": "channel",
    },
    {
        "action": "check_alive", "group": "设备动作", "label": "存活检查", "color": "#10b981",
        "target_mode": "none", "target_hint": "无需填写", "value_hint": "无需填写",
        "default_op": "ok", "ports": ["out"], "has_var": False, "lane": "device",
    },
    {
        "action": "factory_reset", "group": "设备动作", "label": "恢复出厂", "color": "#dc2626",
        "target_mode": "none", "target_hint": "无需填写", "value_hint": "无需填写",
        "default_op": "ok", "ports": ["out"], "has_var": False, "lane": "device",
    },
    # 流程控制与断言
    {
        "action": "loop", "group": "控制与断言", "label": "循环", "color": "#7c3aed",
        "target_mode": "none", "target_hint": "无需填写", "value_hint": "循环次数，如 5",
        "default_op": "ok", "ports": ["body", "done"], "has_var": True, "lane": "control",
    },
    {
        "action": "condition", "group": "控制与断言", "label": "条件分支", "color": "#9333ea",
        "target_mode": "text", "target_hint": "左值（留空取 {{last}}）", "value_hint": "无需填写",
        "default_op": "contains", "ports": ["true", "false"], "has_var": False, "lane": "control",
    },
    {
        "action": "assert_expr", "group": "控制与断言", "label": "断言校验", "color": "#c026d3",
        "target_mode": "text", "target_hint": "被测值（留空取 {{last}}）", "value_hint": "无需填写",
        "default_op": "eq", "ports": ["out"], "has_var": False, "lane": "control",
    },
    {
        "action": "sleep_ms", "group": "控制与断言", "label": "等待延时", "color": "#64748b",
        "target_mode": "none", "target_hint": "无需填写", "value_hint": "毫秒数，如 200",
        "default_op": "ok", "ports": ["out"], "has_var": False, "lane": "control",
    },
]

ATOM_MAP = {a["action"]: a for a in ATOMS}

PORT_LABELS = {
    "out": "",
    "body": "循环体",
    "done": "完成后",
    "true": "满足",
    "false": "不满足",
}


def _default_if_cfg() -> str:
    cfgs = if_config.list_configs()
    return cfgs[0]["name"] if cfgs else ""


def _safe_id(s: str) -> str:
    return re.sub(r"[^0-9A-Za-z._\-\u4e00-\u9fa5]+", "_", s.strip()).strip("_") or "flow"


def steps_to_graph(steps: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """将旧版线性 steps 列表确定性转换为节点连线图（每行 4 个，S 形整齐折行）。"""
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, str]] = []
    cols = 4
    gx, gy = 264, 152
    sx, sy = 48, 56
    for i, s in enumerate(steps):
        row = i // cols
        col = i % cols
        if row % 2 == 1:
            col = (cols - 1) - col
        nid = f"n{i + 1}"
        nodes.append({
            "id": nid,
            "action": str(s.get("action", "sleep_ms")),
            "x": sx + col * gx,
            "y": sy + row * gy,
            "params": {
                "target": str(s.get("target", "") or ""),
                "value": str(s.get("value", "") if s.get("value") is not None else ""),
                "expect_op": str(s.get("expect_op", "ok") or "ok"),
                "expect_val": str(s.get("expect_val", "") if s.get("expect_val") is not None else ""),
                "var": str(s.get("var", "") or ""),
                "on_fail": str(s.get("on_fail", "continue") or "continue"),
                "note": str(s.get("note", "") or ""),
            },
        })
        if i > 0:
            edges.append({"from": f"n{i}", "port": "out", "to": nid})
    return nodes, edges


def _normalize_graph(d: dict[str, Any]) -> dict[str, Any]:
    """确保任何流程对象都带有合法的 nodes / edges。"""
    if isinstance(d.get("nodes"), list) and d.get("nodes"):
        nodes = []
        for idx, n in enumerate(d["nodes"], 1):
            p = n.get("params") if isinstance(n.get("params"), dict) else {}
            nodes.append({
                "id": str(n.get("id") or f"n{idx}"),
                "action": str(n.get("action") or "sleep_ms"),
                "x": int(round(float(n.get("x", 48 + (idx - 1) * 260)))),
                "y": int(round(float(n.get("y", 60)))),
                "params": {
                    "target": str(p.get("target", "") or ""),
                    "value": str(p.get("value", "") if p.get("value") is not None else ""),
                    "expect_op": str(p.get("expect_op", "ok") or "ok"),
                    "expect_val": str(p.get("expect_val", "") if p.get("expect_val") is not None else ""),
                    "var": str(p.get("var", "") or ""),
                    "on_fail": str(p.get("on_fail", "continue") or "continue"),
                    "note": str(p.get("note", "") or ""),
                },
            })
        valid_ids = {n["id"] for n in nodes}
        edges = []
        for e in (d.get("edges") or []):
            fr, to = str(e.get("from", "")), str(e.get("to", ""))
            if fr in valid_ids and to in valid_ids and fr != to:
                edges.append({
                    "from": fr,
                    "port": str(e.get("port") or "out"),
                    "to": to,
                })
        d["nodes"] = nodes
        d["edges"] = edges
    else:
        nodes, edges = steps_to_graph(d.get("steps") or [])
        d["nodes"] = nodes
        d["edges"] = edges
    return d


def _seed_templates() -> list[dict[str, Any]]:
    if_name = _default_if_cfg()
    return [
        {
            "id": "qr_limit_loop",
            "name": "QR 训练上限（循环 + 分支示例）",
            "interface_config": if_name,
            "description": "用循环节点连训 5 次，再验证第 6 次被拒绝且总数保持 5。",
            "nodes": [
                {"id": "n1", "action": "set_param", "x": 40, "y": 140, "params": {"target": "s5.参数复位", "value": "true", "expect_op": "ok", "expect_val": "", "var": "", "on_fail": "stop", "note": "先清空样本"}},
                {"id": "n2", "action": "loop", "x": 295, "y": 140, "params": {"target": "", "value": "5", "expect_op": "ok", "expect_val": "", "var": "i", "on_fail": "continue", "note": "连训 5 次"}},
                {"id": "n3", "action": "set_param", "x": 570, "y": 50, "params": {"target": "s5.采样并训练", "value": "true", "expect_op": "ok", "expect_val": "", "var": "", "on_fail": "continue", "note": "第 {{i}} 次训练"}},
                {"id": "n4", "action": "set_param", "x": 570, "y": 230, "params": {"target": "s5.采样并训练", "value": "true", "expect_op": "fail", "expect_val": "", "var": "", "on_fail": "continue", "note": "第 6 次必须拒绝"}},
                {"id": "n5", "action": "get_param", "x": 830, "y": 230, "params": {"target": "s5.训练样本个数", "value": "", "expect_op": "eq", "expect_val": "5", "var": "qr_cnt", "on_fail": "continue", "note": "核对总数保持 5"}},
                {"id": "n6", "action": "condition", "x": 1090, "y": 230, "params": {"target": "{{qr_cnt}}", "value": "", "expect_op": "eq", "expect_val": "5", "var": "", "on_fail": "continue", "note": "是否严格等于 5"}},
                {"id": "n7", "action": "telemetry", "x": 1360, "y": 140, "params": {"target": "", "value": "", "expect_op": "ok", "expect_val": "", "var": "tel", "on_fail": "continue", "note": "采一次设备状态"}},
                {"id": "n8", "action": "check_alive", "x": 1360, "y": 320, "params": {"target": "", "value": "", "expect_op": "ok", "expect_val": "", "var": "", "on_fail": "continue", "note": "异常时确认存活"}},
            ],
            "edges": [
                {"from": "n1", "port": "out", "to": "n2"},
                {"from": "n2", "port": "body", "to": "n3"},
                {"from": "n2", "port": "done", "to": "n4"},
                {"from": "n4", "port": "out", "to": "n5"},
                {"from": "n5", "port": "out", "to": "n6"},
                {"from": "n6", "port": "true", "to": "n7"},
                {"from": "n6", "port": "false", "to": "n8"},
            ],
        },
        {
            "id": "semicolon_auto_restore",
            "name": "含分号条码与自动还原",
            "interface_config": if_name,
            "description": "改前缀/后缀并触发含分号条码，最后用自动还原节点恢复原参数。",
            "nodes": [
                {"id": "n1", "action": "connect_check", "x": 40, "y": 120, "params": {"target": "", "value": "", "expect_op": "ok", "expect_val": "", "var": "", "on_fail": "stop", "note": "连接与版本"}},
                {"id": "n2", "action": "snapshot", "x": 295, "y": 120, "params": {"target": "base", "value": "", "expect_op": "ok", "expect_val": "", "var": "", "on_fail": "continue", "note": "保存运行前快照"}},
                {"id": "n3", "action": "set_param", "x": 550, "y": 120, "params": {"target": "s6.条码信息前缀", "value": "SN:", "expect_op": "ok", "expect_val": "", "var": "", "on_fail": "continue", "note": "加前缀"}},
                {"id": "n4", "action": "set_param", "x": 805, "y": 120, "params": {"target": "s6.条码信息后缀", "value": "", "expect_op": "ok", "expect_val": "", "var": "", "on_fail": "continue", "note": "清后缀"}},
                {"id": "n5", "action": "trigger_decode", "x": 295, "y": 280, "params": {"target": "CODE128:ABC;123456;END", "value": "", "expect_op": "eq", "expect_val": "SN:ABC;123456;END", "var": "barcode", "on_fail": "continue", "note": "分号后不得截断"}},
                {"id": "n6", "action": "restore_all", "x": 550, "y": 280, "params": {"target": "", "value": "", "expect_op": "ok", "expect_val": "", "var": "", "on_fail": "continue", "note": "一键还原所有改动"}},
                {"id": "n7", "action": "diff_check", "x": 805, "y": 280, "params": {"target": "base", "value": "0", "expect_op": "ok", "expect_val": "", "var": "", "on_fail": "continue", "note": "确认与快照一致"}},
            ],
            "edges": [
                {"from": "n1", "port": "out", "to": "n2"},
                {"from": "n2", "port": "out", "to": "n3"},
                {"from": "n3", "port": "out", "to": "n4"},
                {"from": "n4", "port": "out", "to": "n5"},
                {"from": "n5", "port": "out", "to": "n6"},
                {"from": "n6", "port": "out", "to": "n7"},
            ],
        },
        {
            "id": "dirty_value_fuzz",
            "name": "非法类型与脏数据注入测试",
            "interface_config": if_name,
            "description": "给接口注入错误枚举/布尔/负数/文字/非法IP/坏正则，验证设备拒绝且不崩溃。",
            "steps": [
                {"action": "set_param", "target": "s1.触发信号模式", "value": "99", "expect_op": "fail", "expect_val": "", "on_fail": "continue", "note": "枚举写整数 99"},
                {"action": "set_param", "target": "s1.工作模式", "value": "999", "expect_op": "fail", "expect_val": "", "on_fail": "continue", "note": "工作模式写非法整数"},
                {"action": "set_param", "target": "s1.读码超时时间_ms", "value": "-100", "expect_op": "fail", "expect_val": "", "on_fail": "continue", "note": "负数超时"},
                {"action": "set_param", "target": "s1.读码超时时间_ms", "value": "abc", "expect_op": "fail", "expect_val": "", "on_fail": "continue", "note": "文字超时"},
                {"action": "set_param", "target": "s15.新IP地址", "value": "999.999.999.999", "expect_op": "fail", "expect_val": "", "on_fail": "continue", "note": "非法 IPv4"},
                {"action": "set_param", "target": "s7.正则表达式0", "value": "([unclosed", "expect_op": "fail", "expect_val": "", "on_fail": "continue", "note": "语法错误正则"},
                {"action": "set_param", "target": "s1.瞄准灯使能", "value": "2", "expect_op": "fail", "expect_val": "", "on_fail": "continue", "note": "布尔写整数 2"},
                {"action": "check_alive", "target": "", "value": "", "expect_op": "ok", "expect_val": "", "on_fail": "stop", "note": "确认未崩溃断连"},
                {"action": "trigger_decode", "target": "QR:ALIVE_OK", "value": "", "expect_op": "contains", "expect_val": "ALIVE_OK", "on_fail": "continue", "note": "脏数据后读码正常"},
            ],
        },
        {
            "id": "persist_reboot",
            "name": "持久化与 QR 训练重启保留",
            "interface_config": if_name,
            "description": "验证未保存重启回滚、保存重启保留，以及 QR 训练个数重启不归零。",
            "steps": [
                {"action": "set_param", "target": "s6.读码失败反馈信息", "value": "TEMP_NG", "expect_op": "ok", "expect_val": "", "on_fail": "continue", "note": "临时修改不保存"},
                {"action": "power_cycle", "target": "", "value": "200", "expect_op": "ok", "expect_val": "", "on_fail": "stop", "note": "断电重启"},
                {"action": "get_param", "target": "s6.读码失败反馈信息", "value": "", "expect_op": "eq", "expect_val": "NR", "on_fail": "continue", "note": "未保存应回滚为 NR"},
                {"action": "set_param", "target": "s6.读码失败反馈信息", "value": "SAVED_NG", "expect_op": "ok", "expect_val": "", "on_fail": "continue", "note": "修改"},
                {"action": "save_config", "target": "", "value": "", "expect_op": "ok", "expect_val": "", "on_fail": "stop", "note": "保存到 Flash"},
                {"action": "power_cycle", "target": "", "value": "200", "expect_op": "ok", "expect_val": "", "on_fail": "stop", "note": "断电重启"},
                {"action": "get_param", "target": "s6.读码失败反馈信息", "value": "", "expect_op": "eq", "expect_val": "SAVED_NG", "on_fail": "continue", "note": "保存后必须保留"},
                {"action": "set_param", "target": "s5.参数复位", "value": "true", "expect_op": "ok", "expect_val": "", "on_fail": "continue", "note": "清空 QR 样本"},
                {"action": "set_param", "target": "s5.采样并训练", "value": "true", "expect_op": "ok", "expect_val": "", "on_fail": "continue", "note": "训练第 1 个"},
                {"action": "set_param", "target": "s5.采样并训练", "value": "true", "expect_op": "ok", "expect_val": "", "on_fail": "continue", "note": "训练第 2 个"},
                {"action": "save_config", "target": "", "value": "", "expect_op": "ok", "expect_val": "", "on_fail": "stop", "note": "保存训练状态"},
                {"action": "power_cycle", "target": "", "value": "200", "expect_op": "ok", "expect_val": "", "on_fail": "stop", "note": "断电重启"},
                {"action": "get_param", "target": "s5.训练样本个数", "value": "", "expect_op": "eq", "expect_val": "2", "on_fail": "continue", "note": "重启后不得归零"},
                {"action": "set_param", "target": "s6.读码失败反馈信息", "value": "NR", "expect_op": "ok", "expect_val": "", "on_fail": "continue", "note": "还原默认值"},
                {"action": "save_config", "target": "", "value": "", "expect_op": "ok", "expect_val": "", "on_fail": "continue", "note": "保存还原"},
            ],
        },
    ]


def ensure_seed_flows() -> None:
    FLOWS_DIR.mkdir(parents=True, exist_ok=True)
    if any(FLOWS_DIR.glob("*.yaml")):
        return
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for fl in _seed_templates():
        fl = _normalize_graph(fl)
        fl.pop("steps", None)
        fl["updated_at"] = now
        (FLOWS_DIR / f"{fl['id']}.yaml").write_text(
            yaml.safe_dump(fl, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )


def ensure_graph_examples() -> None:
    """若目录里尚无展示循环/分支或自动还原的新图模板，则补齐这两条示范流程。"""
    FLOWS_DIR.mkdir(parents=True, exist_ok=True)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for fl in _seed_templates()[:2]:
        p = FLOWS_DIR / f"{fl['id']}.yaml"
        if not p.exists():
            fl = _normalize_graph(fl)
            fl["updated_at"] = now
            p.write_text(yaml.safe_dump(fl, allow_unicode=True, sort_keys=False), encoding="utf-8")


def list_flows(q: str = "") -> list[dict[str, Any]]:
    ensure_seed_flows()
    ensure_graph_examples()
    kw = q.strip().lower()
    out = []
    for p in sorted(FLOWS_DIR.glob("*.yaml")):
        try:
            d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            fid = d.get("id") or p.stem
            name = d.get("name", p.stem)
            desc = d.get("description", "")
            if kw and kw not in f"{fid} {name} {desc}".lower():
                continue
            nodes = d.get("nodes") if isinstance(d.get("nodes"), list) else d.get("steps", [])
            has_branch = any(n.get("action") in ("loop", "condition") for n in (nodes or []))
            out.append({
                "id": fid,
                "file": p.name,
                "name": name,
                "description": desc,
                "interface_config": d.get("interface_config", ""),
                "node_count": len(nodes or []),
                "step_count": len(nodes or []),
                "has_branch": has_branch,
                "updated_at": d.get("updated_at", ""),
            })
        except Exception:
            pass
    out.sort(key=lambda x: (not x["has_branch"], x["id"]))
    return out


def load_flow(fid: str) -> dict[str, Any]:
    ensure_seed_flows()
    ensure_graph_examples()
    fname = fid if fid.endswith(".yaml") else f"{fid}.yaml"
    p = FLOWS_DIR / fname
    if not p.is_file() or p.resolve().parent != FLOWS_DIR.resolve():
        raise FileNotFoundError(f"流程不存在: {fid}")
    d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    d["id"] = d.get("id") or p.stem
    d["name"] = d.get("name") or d["id"]
    d["interface_config"] = d.get("interface_config") or _default_if_cfg()
    d["description"] = d.get("description") or ""
    return _normalize_graph(d)


def save_flow(data: dict[str, Any]) -> dict[str, Any]:
    FLOWS_DIR.mkdir(parents=True, exist_ok=True)
    fid = _safe_id(str(data.get("id") or f"flow_{datetime.now().strftime('%H%M%S')}"))
    norm = _normalize_graph({
        "id": fid,
        "name": str(data.get("name") or fid).strip(),
        "interface_config": str(data.get("interface_config") or _default_if_cfg()),
        "description": str(data.get("description") or "").strip(),
        "nodes": data.get("nodes"),
        "edges": data.get("edges"),
        "steps": data.get("steps"),
    })
    out = {
        "id": norm["id"],
        "name": norm["name"],
        "interface_config": norm["interface_config"],
        "description": norm["description"],
        "nodes": norm["nodes"],
        "edges": norm["edges"],
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    p = FLOWS_DIR / f"{fid}.yaml"
    p.write_text(yaml.safe_dump(out, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return out


def delete_flow(fid: str) -> None:
    fname = fid if fid.endswith(".yaml") else f"{fid}.yaml"
    p = FLOWS_DIR / fname
    if p.is_file() and p.resolve().parent == FLOWS_DIR.resolve():
        p.unlink()
