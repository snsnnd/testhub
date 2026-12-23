# -*- coding: utf-8 -*-
"""07 边界值与参数耦合矩阵：执行 suites/coupling_matrix.yaml。"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import yaml

from ..charts_html import render_generic_report
from ..protocol import SCPClient
from ..repro import compute_diff, create_run_dir, write_bundle
from .flow_runner import execute_steps


def run(client: SCPClient, suite_path: Path, is_mock: bool, cmdline: str, tag: str = "") -> dict[str, Any]:
    data = yaml.safe_load(suite_path.read_text(encoding="utf-8")) or {}
    run_id, run_dir = create_run_dir("07_matrix", tag or suite_path.stem)
    t_all = time.perf_counter()
    identity = client.read_identity()
    before = client.snapshot_params()
    all_steps: list[dict[str, Any]] = []
    passed_cnt = failed_cnt = 0

    for grp in data.get("scenarios", []):
        gname = grp.get("name", "scenario")
        steps, p_c, f_c = execute_steps(client, grp.get("steps", []))
        for s in steps:
            s["step_no"] = len(all_steps) + 1
            s["note"] = f"[{gname}] {s['note']}".strip()
            all_steps.append(s)
        passed_cnt += p_c
        failed_cnt += f_c

    after = client.snapshot_params()
    diff = compute_diff(before, after)
    total = len(all_steps)
    summary = {
        "total": total,
        "passed": passed_cnt,
        "failed": failed_cnt,
        "pass_rate": round(passed_cnt / total * 100, 1) if total else 0.0,
        "duration_ms": round((time.perf_counter() - t_all) * 1000, 1),
    }
    html = render_generic_report(run_id, f"07 边界值与参数耦合矩阵 — {data.get('name', suite_path.stem)}", identity, summary, all_steps, diff)
    return write_bundle(
        run_id, run_dir, "07_matrix", cmdline, identity,
        client.host, client.port, is_mock, before, after,
        all_steps, client.async_logs, summary, html_report=html,
    )
