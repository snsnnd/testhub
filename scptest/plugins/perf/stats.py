# -*- coding: utf-8 -*-
"""纯数学性能统计与基线回归判定（跨平台可单测）。"""
from __future__ import annotations

import math
import statistics
from typing import Any


def percentile(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = max(0, min(len(s) - 1, math.ceil((p / 100.0) * len(s)) - 1))
    return round(float(s[idx]), 2)


def linear_slope_per_min(times_s: list[float], values: list[float]) -> float:
    """最小二乘线性回归斜率，单位：<y_unit> / min（用于内存/句柄泄漏检测）。"""
    if len(times_s) < 2 or len(values) < 2:
        return 0.0
    n = min(len(times_s), len(values))
    xs = [float(t) / 60.0 for t in times_s[:n]]
    ys = [float(v) for v in values[:n]]
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    denom = sum((x - mean_x) ** 2 for x in xs)
    if denom <= 1e-12:
        return 0.0
    numer = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
    return round(numer / denom, 3)


def summarize_series(vals: list[float], times_s: list[float] | None = None) -> dict[str, float]:
    clean = [float(v) for v in vals if v is not None and math.isfinite(float(v))]
    if not clean:
        return {"count": 0, "min": 0.0, "avg": 0.0, "max": 0.0, "p50": 0.0, "p95": 0.0, "p99": 0.0, "std": 0.0, "slope_per_min": 0.0}
    slope = linear_slope_per_min(times_s, clean) if times_s and len(times_s) == len(clean) else 0.0
    return {
        "count": len(clean),
        "min": round(min(clean), 2),
        "avg": round(sum(clean) / len(clean), 2),
        "max": round(max(clean), 2),
        "p50": percentile(clean, 50),
        "p95": percentile(clean, 95),
        "p99": percentile(clean, 99),
        "std": round(statistics.pstdev(clean), 2) if len(clean) > 1 else 0.0,
        "slope_per_min": slope,
    }


def compare_metrics(
    baseline: dict[str, float],
    current: dict[str, float],
    *,
    max_regress_pct: float = 15.0,
    lower_is_worse: list[str] | None = None,
    keys: list[str] | None = None,
) -> dict[str, Any]:
    """比较基线与当前 KPI 指标，返回退化列表与对比柱状图规格。"""
    low_bad = set(lower_is_worse or ["ok_rate_pct", "throughput_fps", "pass_rate"])
    selected = list(keys) if keys else [k for k in sorted(baseline.keys()) if k in current]
    items: list[dict[str, Any]] = []
    regressions: list[dict[str, Any]] = []
    for k in selected:
        try:
            bv = float(baseline[k])
            cv = float(current[k])
        except Exception:
            continue
        if abs(bv) < 1e-9:
            delta_pct = 0.0 if abs(cv) < 1e-9 else 100.0
        else:
            delta_pct = (cv - bv) / abs(bv) * 100.0
        is_low_bad = k in low_bad
        regress_pct = (-delta_pct) if is_low_bad else delta_pct
        regressed = regress_pct > max_regress_pct
        row = {
            "key": k,
            "label": k,
            "baseline": round(bv, 2),
            "current": round(cv, 2),
            "delta_pct": round(delta_pct, 2),
            "regressed": regressed,
            "direction": "lower_is_worse" if is_low_bad else "higher_is_worse",
        }
        items.append(row)
        if regressed:
            regressions.append(row)
    return {
        "passed": len(regressions) == 0,
        "regressions": regressions,
        "items": items,
        "chart": {
            "type": "bar",
            "title": "KPI 基线回归对比",
            "subtitle": f"最大允许退化 {max_regress_pct:g}%",
            "items": items,
            "summary": f"对比 {len(items)} 项指标 · 退化超限 {len(regressions)} 项",
        },
    }
