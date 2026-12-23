# -*- coding: utf-8 -*-
"""02 端到端链路：执行积木式 YAML 流程（flows/*.yaml）。"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import yaml

from ..charts_html import render_generic_report
from ..protocol import SCPClient, resolve_param
from ..repro import compute_diff, create_run_dir, eval_expect, make_step_rec, write_bundle


def execute_steps(
    client: SCPClient,
    step_defs: list[dict[str, Any]],
    iface_items: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], int, int]:
    steps: list[dict[str, Any]] = []
    passed_cnt = failed_cnt = 0
    for idx, s in enumerate(step_defs, 1):
        action = str(s.get("action", "")).strip()
        target = str(s.get("target", "") or "")
        val = str(s.get("value", "") if s.get("value") is not None else "")
        op = str(s.get("expect_op", "ok") or "ok")
        exp = str(s.get("expect_val", "") if s.get("expect_val") is not None else "")
        on_fail = str(s.get("on_fail", "continue") or "continue")
        note = str(s.get("note", "") or "")

        t0 = time.perf_counter()
        tx = rx = actual = ""
        ok = False
        try:
            if action == "connect_check":
                r1 = client.get_attr("C语言脚本组件-1", "设备号")
                r2 = client.get_attr("C语言脚本组件-1", "当前固件版本号")
                tx, rx = r1.get("tx_hex", ""), r1.get("rx_hex", "")
                ok = r1["ok"] and r2["ok"]
                actual = f"fw={r2.get('value')} id={r1.get('value')}"
            elif action == "get_param":
                c, a = resolve_param(target, iface_items)
                r = client.get_attr(c, a)
                tx, rx, ok = r.get("tx_hex", ""), r.get("rx_hex", ""), r["ok"]
                actual = r.get("value", "") if ok else r.get("error", "")
            elif action == "set_param":
                c, a = resolve_param(target, iface_items)
                r = client.set_attr(c, a, val)
                tx, rx, ok = r.get("tx_hex", ""), r.get("rx_hex", ""), r["ok"]
                actual = r.get("value", "") if ok else r.get("error", "")
            elif action == "trigger_decode":
                r = client.exec_action("trigger", target)
                tx, rx, ok = r.get("tx_hex", ""), r.get("rx_hex", ""), r["ok"]
                actual = r.get("value", "").rstrip("\r\n")
            elif action == "save_config":
                r = client.exec_action("save", "")
                tx, rx, ok = r.get("tx_hex", ""), r.get("rx_hex", ""), r["ok"]
                actual = r.get("value", "")
            elif action == "power_cycle":
                r = client.exec_action("power_cycle", "")
                tx, rx, ok = r.get("tx_hex", ""), r.get("rx_hex", ""), r["ok"]
                actual = r.get("value", "")
                time.sleep(min(int(val) if val.isdigit() else 200, 5000) / 1000.0)
            elif action == "factory_reset":
                r = client.exec_action("factory_reset", "")
                tx, rx, ok = r.get("tx_hex", ""), r.get("rx_hex", ""), r["ok"]
                actual = r.get("value", "")
            elif action == "check_led":
                r = client.exec_action("check_led", "")
                tx, rx, ok = r.get("tx_hex", ""), r.get("rx_hex", ""), r["ok"]
                actual = r.get("value", "")
            elif action == "check_alive":
                r = client.get_attr("C语言脚本组件-1", "设备型号")
                tx, rx, ok = r.get("tx_hex", ""), r.get("rx_hex", ""), r["ok"]
                actual = f"在线({r.get('value','')})" if ok else r.get("error", "")
            elif action == "sleep_ms":
                ms = int(val) if val.isdigit() else 200
                time.sleep(min(ms, 10000) / 1000.0)
                ok, actual = True, f"等待 {ms}ms"
            else:
                ok, actual = False, f"未知动作: {action}"
        except Exception as e:
            ok, actual = False, f"异常: {e}"

        dt = (time.perf_counter() - t0) * 1000
        passed, err = eval_expect(op, exp, ok, actual)
        if passed:
            passed_cnt += 1
        else:
            failed_cnt += 1
        steps.append(make_step_rec(idx, action, target, val, op, exp, ok, actual, passed, err, dt, tx, rx, note))
        if not passed and on_fail == "stop":
            break
    return steps, passed_cnt, failed_cnt


def run(client: SCPClient, flow_path: Path, is_mock: bool, cmdline: str, tag: str = "") -> dict[str, Any]:
    data = yaml.safe_load(flow_path.read_text(encoding="utf-8")) or {}
    flow_name = data.get("name", flow_path.stem)
    run_id, run_dir = create_run_dir("02_flow", tag or flow_path.stem)
    t_all = time.perf_counter()
    identity = client.read_identity()
    before = client.snapshot_params()

    steps, passed_cnt, failed_cnt = execute_steps(client, data.get("steps", []))

    after = client.snapshot_params()
    diff = compute_diff(before, after)
    total = len(steps)
    summary = {
        "flow_name": flow_name,
        "flow_file": str(flow_path),
        "total": total,
        "passed": passed_cnt,
        "failed": failed_cnt,
        "pass_rate": round(passed_cnt / total * 100, 1) if total else 0.0,
        "duration_ms": round((time.perf_counter() - t_all) * 1000, 1),
    }
    html = render_generic_report(run_id, f"02 端到端链路 — {flow_name}", identity, summary, steps, diff)
    return write_bundle(
        run_id, run_dir, "02_flow", cmdline, identity,
        client.host, client.port, is_mock, before, after,
        steps, client.async_logs, summary, extra_data={"flow": data}, html_report=html,
    )
