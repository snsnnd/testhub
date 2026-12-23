# -*- coding: utf-8 -*-
"""
06 算法指标回归对比：标准样本图库 KPI 跑分
- 输出分类别读码率、误码率、P50/P95/Max 耗时
- 与基线 JSON（如 baselines/v2.8.24-t.json）自动对比，列出退化样本清单 & 生成分组对比图 HTML
"""
from __future__ import annotations

import json
import statistics
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from ..charts_html import render_kpi_report
from ..protocol import ROOT_DIR, SCPClient
from ..repro import create_run_dir, make_step_rec, write_bundle

BASELINES_DIR = ROOT_DIR / "baselines"

# 内置 56 张标准代表样本（无真实副屏/图库时直接跑通完整分组对比与退化 Diff）
DEFAULT_SAMPLE_MANIFEST = (
    [{"name": f"c128_{i:02d}.png", "category": "1D-Code128", "expect": f"C128-{1000+i}"} for i in range(1, 11)]
    + [{"name": f"qr_{i:02d}.png", "category": "2D-QR", "expect": f"QR-2026-{i:02d}"} for i in range(1, 11)]
    + [{"name": f"dm_{i:02d}.png", "category": "2D-DM", "expect": f"DM-{2000+i}"} for i in range(1, 9)]
    + [{"name": f"inv_{i:02d}.png", "category": "黑底白码", "expect": f"INV-{3000+i}"} for i in range(1, 9)]
    + [{"name": f"noqz_{i:02d}.png", "category": "缺静区", "expect": f"NOQZ-{4000+i}"} for i in range(1, 9)]
    + [{"name": f"blur_{i:02d}.png", "category": "模糊", "expect": f"BLUR-{5000+i}"} for i in range(1, 7)]
    + [{"name": f"semi_{i:02d}.png", "category": "含分号码", "expect": f"ABC;{6000+i};END"} for i in range(1, 5)]
)


def _calc_metrics(samples: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(samples)
    ok_cnt = sum(1 for s in samples if s["status"] == "OK")
    mis_cnt = sum(1 for s in samples if s["status"] == "MISREAD")
    lats = sorted(s["ms"] for s in samples) or [0.0]

    by_cat: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for s in samples:
        by_cat[s["category"]].append(s)

    categories = {}
    for cat, items in by_cat.items():
        c_ok = sum(1 for x in items if x["status"] == "OK")
        c_lats = sorted(x["ms"] for x in items) or [0.0]
        categories[cat] = {
            "total": len(items),
            "ok": c_ok,
            "decode_rate": round(c_ok / len(items) * 100, 1),
            "p50_ms": round(statistics.median(c_lats), 1),
            "p95_ms": round(c_lats[min(len(c_lats) - 1, int(len(c_lats) * 0.95))], 1),
            "max_ms": round(max(c_lats), 1),
        }

    return {
        "total": total,
        "ok": ok_cnt,
        "misread": mis_cnt,
        "decode_rate": round(ok_cnt / total * 100, 1) if total else 0.0,
        "misread_rate": round(mis_cnt / total * 100, 2) if total else 0.0,
        "p50_ms": round(statistics.median(lats), 1),
        "p95_ms": round(lats[min(len(lats) - 1, int(len(lats) * 0.95))], 1),
        "max_ms": round(max(lats), 1),
        "categories": categories,
    }


def run(
    client: SCPClient,
    baseline_name: str,
    save_baseline: str,
    is_mock: bool,
    cmdline: str,
    tag: str = "",
) -> dict[str, Any]:
    run_id, run_dir = create_run_dir("06_kpi", tag)
    t_all = time.perf_counter()
    identity = client.read_identity()
    before = client.snapshot_params()

    results: list[dict[str, Any]] = []
    steps: list[dict[str, Any]] = []
    for idx, sp in enumerate(DEFAULT_SAMPLE_MANIFEST, 1):
        arg = f"{sp['category']}|{sp['expect']}|{sp['name']}"
        r = client.exec_action("trigger", arg)
        got = (r.get("value") or "").strip()
        if got == sp["expect"]:
            st = "OK"
        elif got in ("", "NR"):
            st = "NR"
        else:
            st = "MISREAD"
        ms = float(r.get("duration_ms", 0))
        results.append({
            "name": sp["name"],
            "category": sp["category"],
            "expect": sp["expect"],
            "actual": got,
            "status": st,
            "ms": ms,
        })
        steps.append(make_step_rec(
            idx, "kpi_sample", sp["name"], sp["category"], "eq", sp["expect"],
            st == "OK", got, st == "OK", "" if st == "OK" else f"状态={st}", ms,
        ))

    metrics = _calc_metrics(results)

    # 读取基线对比
    baseline_data = None
    regressed_samples: list[dict[str, Any]] = []
    improved_samples: list[dict[str, Any]] = []
    if baseline_name:
        bp = BASELINES_DIR / (baseline_name if baseline_name.endswith(".json") else f"{baseline_name}.json")
        if bp.is_file():
            baseline_data = json.loads(bp.read_text(encoding="utf-8"))
            base_map = {x["name"]: x for x in baseline_data.get("samples", [])}
            for cur in results:
                prev = base_map.get(cur["name"])
                if not prev:
                    continue
                if prev["status"] == "OK" and cur["status"] != "OK":
                    regressed_samples.append({**cur, "base_status": prev["status"], "base_ms": prev["ms"]})
                elif prev["status"] != "OK" and cur["status"] == "OK":
                    improved_samples.append({**cur, "base_status": prev["status"], "base_ms": prev["ms"]})

    # 可选保存新基线
    if save_baseline:
        BASELINES_DIR.mkdir(parents=True, exist_ok=True)
        out_p = BASELINES_DIR / (save_baseline if save_baseline.endswith(".json") else f"{save_baseline}.json")
        out_p.write_text(json.dumps({
            "name": save_baseline,
            "fw_version": identity.get("fw_version", ""),
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "metrics": metrics,
            "samples": results,
        }, ensure_ascii=False, indent=2), encoding="utf-8")

    # 判定是否回归
    base_rate = baseline_data["metrics"]["decode_rate"] if baseline_data else None
    rate_delta = round(metrics["decode_rate"] - base_rate, 1) if base_rate is not None else None
    failed_flag = (rate_delta is not None and rate_delta < -3.0) or (metrics["misread"] > 0)

    summary = {
        "total": metrics["total"],
        "passed": metrics["ok"],
        "failed": metrics["total"] - metrics["ok"],
        "decode_rate": metrics["decode_rate"],
        "misread_rate": metrics["misread_rate"],
        "p50_ms": metrics["p50_ms"],
        "p95_ms": metrics["p95_ms"],
        "max_ms": metrics["max_ms"],
        "baseline": baseline_name if baseline_data else "",
        "baseline_decode_rate": base_rate,
        "decode_rate_delta": rate_delta,
        "regressed_count": len(regressed_samples),
        "improved_count": len(improved_samples),
        "overall_passed": not failed_flag,
        "duration_ms": round((time.perf_counter() - t_all) * 1000, 1),
    }

    extra = {
        "metrics": metrics,
        "baseline_metrics": baseline_data["metrics"] if baseline_data else None,
        "baseline_name": baseline_name if baseline_data else "",
        "regressed_samples": regressed_samples,
        "improved_samples": improved_samples,
        "samples": results,
    }
    html = render_kpi_report(run_id, identity, summary, extra)
    return write_bundle(
        run_id, run_dir, "06_kpi", cmdline, identity,
        client.host, client.port, is_mock, before, before,
        steps, client.async_logs, summary, extra_data=extra, html_report=html,
    )
