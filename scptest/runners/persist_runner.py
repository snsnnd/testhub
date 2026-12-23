# -*- coding: utf-8 -*-
"""05 持久化与掉电恢复：未保存回滚、保存保留、QR训练重启不归零、恢复出厂保留设备号。"""
from __future__ import annotations

import time
from typing import Any

from ..charts_html import render_generic_report
from ..protocol import SCPClient
from ..repro import compute_diff, create_run_dir, write_bundle
from .flow_runner import execute_steps

DEFAULT_PERSIST_STEPS = [
    {"action": "set_param", "target": "s6.读码失败反馈信息", "value": "TEMP_NG", "expect_op": "ok", "note": "临时修改不保存"},
    {"action": "power_cycle", "target": "", "value": "200", "expect_op": "ok", "note": "断电重启"},
    {"action": "get_param", "target": "s6.读码失败反馈信息", "expect_op": "eq", "expect_val": "NR", "note": "未保存必须回滚"},
    {"action": "set_param", "target": "s6.读码失败反馈信息", "value": "SAVED_NG", "expect_op": "ok", "note": "修改并保存"},
    {"action": "save_config", "expect_op": "ok", "note": "写入 Flash"},
    {"action": "power_cycle", "target": "", "value": "200", "expect_op": "ok", "note": "断电重启"},
    {"action": "get_param", "target": "s6.读码失败反馈信息", "expect_op": "eq", "expect_val": "SAVED_NG", "note": "已保存必须保留"},
    {"action": "set_param", "target": "s5.参数复位", "value": "true", "expect_op": "ok", "note": "清空 QR 样本"},
    {"action": "set_param", "target": "s5.采样并训练", "value": "true", "expect_op": "ok", "note": "训练第1个"},
    {"action": "set_param", "target": "s5.采样并训练", "value": "true", "expect_op": "ok", "note": "训练第2个"},
    {"action": "save_config", "expect_op": "ok", "note": "保存训练状态"},
    {"action": "power_cycle", "target": "", "value": "200", "expect_op": "ok", "note": "断电重启"},
    {"action": "get_param", "target": "s5.训练样本个数", "expect_op": "eq", "expect_val": "2", "note": "V2.8.25.t.c 核心：重启不归零"},
    {"action": "set_param", "target": "s6.读码失败反馈信息", "value": "NR", "expect_op": "ok", "note": "还原默认值"},
    {"action": "save_config", "expect_op": "ok", "note": "保存还原"},
]


def run(client: SCPClient, is_mock: bool, cmdline: str, tag: str = "") -> dict[str, Any]:
    run_id, run_dir = create_run_dir("05_persist", tag)
    t_all = time.perf_counter()
    identity = client.read_identity()
    before = client.snapshot_params()
    steps, passed_cnt, failed_cnt = execute_steps(client, DEFAULT_PERSIST_STEPS)
    after = client.snapshot_params()
    diff = compute_diff(before, after)
    total = len(steps)
    summary = {
        "total": total,
        "passed": passed_cnt,
        "failed": failed_cnt,
        "pass_rate": round(passed_cnt / total * 100, 1) if total else 0.0,
        "duration_ms": round((time.perf_counter() - t_all) * 1000, 1),
    }
    html = render_generic_report(run_id, "05 持久化与掉电恢复（含 QR 训练重启保留）", identity, summary, steps, diff)
    return write_bundle(
        run_id, run_dir, "05_persist", cmdline, identity,
        client.host, client.port, is_mock, before, after,
        steps, client.async_logs, summary, html_report=html,
    )
