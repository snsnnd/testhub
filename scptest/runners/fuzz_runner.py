# -*- coding: utf-8 -*-
"""04 异常与脏数据：批量注入非法值，断言设备拒绝且不崩溃、后续正常读码。"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import yaml

from ..charts_html import render_generic_report
from ..protocol import SCPClient, resolve_param
from ..repro import compute_diff, create_run_dir, eval_expect, make_step_rec, write_bundle


def run(client: SCPClient, suite_path: Path, is_mock: bool, cmdline: str, tag: str = "") -> dict[str, Any]:
    data = yaml.safe_load(suite_path.read_text(encoding="utf-8")) or {}
    run_id, run_dir = create_run_dir("04_fuzz", tag or suite_path.stem)
    t_all = time.perf_counter()
    identity = client.read_identity()
    before = client.snapshot_params()
    steps: list[dict[str, Any]] = []
    passed_cnt = failed_cnt = 0

    for idx, item in enumerate(data.get("cases", []), 1):
        target = str(item["target"])
        val = str(item["value"])
        expect_op = str(item.get("expect_op", "fail"))
        note = str(item.get("note", ""))
        t0 = time.perf_counter()
        try:
            comp, attr = resolve_param(target)
            r = client.set_attr(comp, attr, val)
            tx, rx, ok = r.get("tx_hex", ""), r.get("rx_hex", ""), r["ok"]
            actual = r.get("value", "") if ok else r.get("error", "")
        except Exception as e:
            tx = rx = ""
            ok, actual = False, f"异常: {e}"
        dt = (time.perf_counter() - t0) * 1000
        passed, err = eval_expect(expect_op, "", ok, actual)
        if passed:
            passed_cnt += 1
        else:
            failed_cnt += 1
        steps.append(make_step_rec(idx, "fuzz_set_param", target, val, expect_op, "", ok, actual, passed, err, dt, tx, rx, note))

    # 存活 + 正常读码收尾
    t0 = time.perf_counter()
    ra = client.exec_action("trigger", "QR:STILL_ALIVE_OK")
    alive_ok = ra.get("ok", False) and "STILL_ALIVE_OK" in ra.get("value", "")
    if alive_ok:
        passed_cnt += 1
    else:
        failed_cnt += 1
    steps.append(make_step_rec(
        len(steps) + 1, "post_fuzz_alive", "QR:STILL_ALIVE_OK", "", "contains", "STILL_ALIVE_OK",
        ra.get("ok", False), ra.get("value", "").rstrip("\r\n"), alive_ok,
        "" if alive_ok else "脏数据后读码异常", (time.perf_counter() - t0) * 1000, ra.get("tx_hex", ""), ra.get("rx_hex", ""), "确认未崩溃",
    ))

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
    html = render_generic_report(run_id, f"04 异常与脏数据 Fuzz — {data.get('name', suite_path.stem)}", identity, summary, steps, diff)
    return write_bundle(
        run_id, run_dir, "04_fuzz", cmdline, identity,
        client.host, client.port, is_mock, before, after,
        steps, client.async_logs, summary, html_report=html,
    )
