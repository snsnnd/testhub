# -*- coding: utf-8 -*-
"""
统一测试方案 (Profile) 存储库 — 覆盖 01～07 全部测试类型
每个方案存成人类可读的 profiles/<id>.yaml，完整记录“怎么测 / 测谁 / 参数与阈值 / 步骤流”
运行时完整快照进 runs/<id>/profile_snapshot.yaml，确保记录不只是数据，而是可 1:1 复现的完整过程！
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any

import yaml

from .protocol import ROOT_DIR

PROFILES_DIR = ROOT_DIR / "profiles"

PROFILE_TYPES = {
    "01_params": "01 接口完整性检查",
    "02_flow": "02 端到端链路 (积木流)",
    "03_stress": "03 压力与极端工况",
    "04_fuzz": "04 异常与脏数据 Fuzz",
    "05_persist": "05 持久化与掉电恢复",
    "06_kpi": "06 算法 KPI 跑分对比",
    "07_matrix": "07 边界值与耦合矩阵",
}


def _default_profiles() -> list[dict[str, Any]]:
    return [
        {
            "id": "p01_params_full",
            "type": "01_params",
            "name": "全量用户接口读通与契约检查",
            "description": "基于所选导入的接口库版本，遍历全部参数验证读通性与名称契约。",
            "target": {"mode": "mock", "ip": "192.168.124.88", "port": 18066, "interface_version": "FW_V2.8.25-t-c_ZIP"},
            "config": {"filter_section": "", "check_non_empty": False, "timeout_ms": 3500},
        },
        {
            "id": "p02_flow_semicolon",
            "type": "02_flow",
            "name": "含分号条码与前后缀端到端链路",
            "description": "使用积木步骤校验含 `;` 条码在前缀拼接后不被截断。",
            "target": {"mode": "mock", "ip": "192.168.124.88", "port": 18066, "interface_version": "V2.8.25-t-c_default"},
            "config": {
                "steps": [
                    {"action": "connect_check", "target": "", "value": "", "expect_op": "ok", "expect_val": "", "on_fail": "stop", "note": "检查在线与版本"},
                    {"action": "set_param", "target": "s6.条码信息前缀", "value": "SN:", "expect_op": "ok", "expect_val": "", "on_fail": "continue", "note": "加前缀"},
                    {"action": "set_param", "target": "s6.条码信息后缀", "value": "", "expect_op": "ok", "expect_val": "", "on_fail": "continue", "note": "清空后缀"},
                    {"action": "trigger_decode", "target": "CODE128:ABC;123456;END", "value": "", "expect_op": "eq", "expect_val": "SN:ABC;123456;END", "on_fail": "continue", "note": "分号后不得丢"},
                    {"action": "set_param", "target": "s6.条码信息前缀", "value": "", "expect_op": "ok", "expect_val": "", "on_fail": "continue", "note": "还原前缀"},
                    {"action": "set_param", "target": "s6.条码信息后缀", "value": "0D", "expect_op": "ok", "expect_val": "", "on_fail": "continue", "note": "还原后缀"},
                ]
            },
        },
        {
            "id": "p03_stress_led_mem",
            "type": "03_stress",
            "name": "高频连续触发与灯灭/内存压测",
            "description": "配置触发次数、间隔、样本内容及告警阈值（内存增量、灯常亮、P95 耗时）。",
            "target": {"mode": "mock", "ip": "192.168.124.88", "port": 18066, "interface_version": "V2.8.25-t-c_default"},
            "config": {
                "count": 45,
                "interval_ms": 15,
                "sample_code": "CODE128:STRESS_FRAME",
                "check_led": True,
                "max_mem_delta_mb": 8.0,
                "max_p95_ms": 120.0,
                "min_decode_rate": 95.0,
                "image_loop_limit": 1500,
                "note": "真机复现灯常亮建议设 interval=500ms、count=3600 (30min)",
            },
        },
        {
            "id": "p04_fuzz_dirty",
            "type": "04_fuzz",
            "name": "枚举/布尔/数值/IP/正则脏数据 Fuzz",
            "description": "批量写入非法类型/越界值，要求设备拒绝且不崩溃，收尾可正常读码。",
            "target": {"mode": "mock", "ip": "192.168.124.88", "port": 18066, "interface_version": "V2.8.25-t-c_default"},
            "config": {
                "cases": [
                    {"target": "s1.触发信号模式", "value": "99", "expect_op": "fail", "note": "枚举写整数 99"},
                    {"target": "s1.工作模式", "value": "999", "expect_op": "fail", "note": "工作模式写非法整数"},
                    {"target": "s1.读码超时时间_ms", "value": "-100", "expect_op": "fail", "note": "负数超时"},
                    {"target": "s1.读码超时时间_ms", "value": "abc", "expect_op": "fail", "note": "文字超时"},
                    {"target": "s15.新IP地址", "value": "999.999.999.999", "expect_op": "fail", "note": "非法 IPv4"},
                    {"target": "s7.正则表达式0", "value": "([unclosed", "expect_op": "fail", "note": "语法错误正则"},
                    {"target": "s1.瞄准灯使能", "value": "2", "expect_op": "fail", "note": "布尔写整数 2"},
                ]
            },
        },
        {
            "id": "p05_persist_reboot",
            "type": "05_persist",
            "name": "未保存回滚 / 保存保留 / QR训练重启保留",
            "description": "验证掉电重启前后配置持久化与 V2.8.25.t.c 二维码训练个数不归零。",
            "target": {"mode": "mock", "ip": "192.168.124.88", "port": 18066, "interface_version": "V2.8.25-t-c_default"},
            "config": {
                "steps": [
                    {"action": "set_param", "target": "s6.读码失败反馈信息", "value": "TEMP_NG", "expect_op": "ok", "note": "临时改不保存"},
                    {"action": "power_cycle", "target": "", "value": "200", "expect_op": "ok", "note": "断电重启"},
                    {"action": "get_param", "target": "s6.读码失败反馈信息", "value": "", "expect_op": "eq", "expect_val": "NR", "note": "未保存回滚"},
                    {"action": "set_param", "target": "s6.读码失败反馈信息", "value": "SAVED_NG", "expect_op": "ok", "note": "修改"},
                    {"action": "save_config", "target": "", "value": "", "expect_op": "ok", "note": "保存"},
                    {"action": "power_cycle", "target": "", "value": "200", "expect_op": "ok", "note": "断电重启"},
                    {"action": "get_param", "target": "s6.读码失败反馈信息", "value": "", "expect_op": "eq", "expect_val": "SAVED_NG", "note": "保存后保留"},
                    {"action": "set_param", "target": "s5.参数复位", "value": "true", "expect_op": "ok", "note": "清空样本"},
                    {"action": "set_param", "target": "s5.采样并训练", "value": "true", "expect_op": "ok", "note": "训练1"},
                    {"action": "set_param", "target": "s5.采样并训练", "value": "true", "expect_op": "ok", "note": "训练2"},
                    {"action": "save_config", "target": "", "value": "", "expect_op": "ok", "note": "保存"},
                    {"action": "power_cycle", "target": "", "value": "200", "expect_op": "ok", "note": "断电重启"},
                    {"action": "get_param", "target": "s5.训练样本个数", "value": "", "expect_op": "eq", "expect_val": "2", "note": "重启不归零"},
                    {"action": "set_param", "target": "s6.读码失败反馈信息", "value": "NR", "expect_op": "ok", "note": "还原"},
                    {"action": "save_config", "target": "", "value": "", "expect_op": "ok", "note": "保存还原"},
                ]
            },
        },
        {
            "id": "p06_kpi_zm_regress",
            "type": "06_kpi",
            "name": "算法解码库 KPI 回归跑分",
            "description": "配置对比基线、允许退化门限、是否严控误码为 0 与样本分类。",
            "target": {"mode": "mock", "ip": "192.168.124.88", "port": 18066, "interface_version": "V2.8.25-t-c_default"},
            "config": {
                "baseline": "v2.8.24-t",
                "save_baseline": "",
                "max_rate_drop_pct": 3.0,
                "forbid_misread": True,
                "categories": ["1D-Code128", "2D-QR", "2D-DM", "黑底白码", "缺静区", "模糊", "含分号码"],
            },
        },
        {
            "id": "p07_matrix_coupling",
            "type": "07_matrix",
            "name": "QR 训练上限与曝光边界耦合矩阵",
            "description": "多组边界与参数联动场景，逐组执行并记录。",
            "target": {"mode": "mock", "ip": "192.168.124.88", "port": 18066, "interface_version": "V2.8.25-t-c_default"},
            "config": {
                "scenarios": [
                    {
                        "name": "QR 训练第 6 次上限拦截",
                        "steps": [
                            {"action": "set_param", "target": "s5.参数复位", "value": "true", "expect_op": "ok"},
                            {"action": "set_param", "target": "s5.采样并训练", "value": "true", "expect_op": "ok"},
                            {"action": "set_param", "target": "s5.采样并训练", "value": "true", "expect_op": "ok"},
                            {"action": "set_param", "target": "s5.采样并训练", "value": "true", "expect_op": "ok"},
                            {"action": "set_param", "target": "s5.采样并训练", "value": "true", "expect_op": "ok"},
                            {"action": "set_param", "target": "s5.采样并训练", "value": "true", "expect_op": "ok"},
                            {"action": "set_param", "target": "s5.采样并训练", "value": "true", "expect_op": "fail", "note": "第 6 个应被拒绝"},
                            {"action": "get_param", "target": "s5.训练样本个数", "value": "", "expect_op": "eq", "expect_val": "5"},
                        ],
                    },
                    {
                        "name": "曝光 0.12 边界写入与还原",
                        "steps": [
                            {"action": "set_param", "target": "s2.曝光时间_ms", "value": "0.12", "expect_op": "ok"},
                            {"action": "get_param", "target": "s2.曝光时间_ms", "value": "", "expect_op": "eq", "expect_val": "0.12"},
                            {"action": "set_param", "target": "s2.曝光时间_ms", "value": "0.24", "expect_op": "ok"},
                        ],
                    },
                ]
            },
        },
    ]


def ensure_seed_profiles() -> None:
    PROFILES_DIR.mkdir(parents=True, exist_ok=True)
    if list(PROFILES_DIR.glob("*.yaml")):
        return
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for p in _default_profiles():
        p["updated_at"] = now
        (PROFILES_DIR / f"{p['id']}.yaml").write_text(
            yaml.safe_dump(p, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )


def list_profiles(ptype: str = "") -> list[dict[str, Any]]:
    ensure_seed_profiles()
    out = []
    for f in sorted(PROFILES_DIR.glob("*.yaml")):
        try:
            d = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
            d["id"] = d.get("id") or f.stem
            if ptype and d.get("type") != ptype:
                continue
            out.append(d)
        except Exception:
            pass
    out.sort(key=lambda x: (x.get("type", "99"), x.get("id", "")))
    return out


def get_profile(pid: str) -> dict[str, Any]:
    ensure_seed_profiles()
    p = PROFILES_DIR / (pid if pid.endswith(".yaml") else f"{pid}.yaml")
    if not p.is_file():
        raise FileNotFoundError(f"测试方案不存在: {pid}")
    return yaml.safe_load(p.read_text(encoding="utf-8")) or {}


def save_profile(data: dict[str, Any]) -> dict[str, Any]:
    PROFILES_DIR.mkdir(parents=True, exist_ok=True)
    raw_id = str(data.get("id") or f"{data.get('type','custom')}_{datetime.now().strftime('%H%M%S')}")
    pid = re.sub(r"[^0-9A-Za-z._\-\u4e00-\u9fa5]+", "_", raw_id).strip("_")
    data["id"] = pid
    data["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    p = PROFILES_DIR / f"{pid}.yaml"
    p.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return data


def delete_profile(pid: str) -> None:
    p = PROFILES_DIR / (pid if pid.endswith(".yaml") else f"{pid}.yaml")
    if p.is_file() and p.resolve().parent == PROFILES_DIR.resolve():
        p.unlink()
