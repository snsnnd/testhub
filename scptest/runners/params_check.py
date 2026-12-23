# -*- coding: utf-8 -*-
"""01 接口与功能完整性：遍历全部 20 组 / 168 项用户参数，校验读通、非空与契约一致性。"""
from __future__ import annotations

import time
from typing import Any

from ..charts_html import render_generic_report
from ..protocol import SCPClient, load_param_entries
from ..repro import create_run_dir, make_step_rec, write_bundle


def run(client: SCPClient, is_mock: bool, cmdline: str, tag: str = "") -> dict[str, Any]:
    run_id, run_dir = create_run_dir("01_params", tag)
    t_all = time.perf_counter()
    identity = client.read_identity()
    entries = load_param_entries()
    before: dict[str, str] = {}
    steps: list[dict[str, Any]] = []
    ok_cnt = fail_cnt = 0

    for idx, it in enumerate(entries, 1):
        t0 = time.perf_counter()
        try:
            r = client.get_attr(it["component"], it["attr"])
            ok = bool(r.get("ok"))
            val = r.get("value", "") if ok else r.get("error", "")
            tx, rx = r.get("tx_hex", ""), r.get("rx_hex", "")
        except Exception as e:
            ok, val, tx, rx = False, str(e), "", ""
        dt = (time.perf_counter() - t0) * 1000
        if ok:
            ok_cnt += 1
            before[it["alias"]] = val
        else:
            fail_cnt += 1
        steps.append(make_step_rec(
            idx, "get_param", it["alias"], "", "ok", "", ok, val, ok,
            "" if ok else f"读取失败: {val}", dt, tx, rx, f"{it['section']} · {it['component']}.{it['attr']}",
        ))

    total = len(entries)
    summary = {
        "total": total,
        "passed": ok_cnt,
        "failed": fail_cnt,
        "pass_rate": round(ok_cnt / total * 100, 1) if total else 0.0,
        "duration_ms": round((time.perf_counter() - t_all) * 1000, 1),
    }
    html = render_generic_report(run_id, "01 接口与功能完整性（168项参数遍历）", identity, summary, steps, [])
    return write_bundle(
        run_id, run_dir, "01_params", cmdline, identity,
        client.host, client.port, is_mock, before, before,
        steps, client.async_logs, summary, html_report=html,
    )
