# -*- coding: utf-8 -*-
"""
零依赖离线 SVG 性能与趋势图表渲染模块（供 HtmlReportListener 及 Web UI 共用）。
支持三种图表规格：
  - line      多序列折线图（网格、自动刻度、阈值虚线、数据点悬停 tooltip、统计摘要）
  - histogram 分布直方图（分桶柱状图、P50/P95/P99 竖线标记）
  - bar       基线 vs 当前对比柱状图（含退化/改善颜色标注）

同时支持自动从运行步骤的 measurements 中提炼趋势折线图与分布直方图，
让普通 repeat/loop 压测 Flow 无需额外配置也能自动生成图表。
"""
from __future__ import annotations

import html
import math
from typing import Any

_PALETTE = ("#2563eb", "#059669", "#d97706", "#dc2626", "#7c3aed", "#0891b2", "#db2777")


def _nice_bounds(lo: float, hi: float, ticks: int = 4) -> tuple[float, float, list[float]]:
    if not math.isfinite(lo) or not math.isfinite(hi):
        return 0.0, 1.0, [0.0, 0.5, 1.0]
    if abs(hi - lo) < 1e-9:
        pad = max(1.0, abs(hi) * 0.2)
        lo, hi = lo - pad, hi + pad
    if lo > 0 and lo < (hi - lo) * 0.45:
        lo = 0.0
    span = hi - lo
    raw_step = span / max(1, ticks)
    mag = 10 ** math.floor(math.log10(raw_step))
    norm = raw_step / mag
    if norm <= 1.0:
        step = 1.0 * mag
    elif norm <= 2.0:
        step = 2.0 * mag
    elif norm <= 2.5:
        step = 2.5 * mag
    elif norm <= 5.0:
        step = 5.0 * mag
    else:
        step = 10.0 * mag
    nice_lo = math.floor(lo / step) * step
    nice_hi = math.ceil(hi / step) * step
    vals: list[float] = []
    cur = nice_lo
    while cur <= nice_hi + step * 0.001 and len(vals) < 12:
        vals.append(round(cur, 4))
        cur += step
    return nice_lo, nice_hi, vals


def _fmt_num(v: float) -> str:
    if abs(v) >= 1000:
        return f"{v:.0f}"
    if abs(v) >= 100:
        return f"{v:.1f}"
    if abs(v) >= 1:
        return f"{v:.2f}".rstrip("0").rstrip(".")
    return f"{v:.3f}".rstrip("0").rstrip(".")


def _percentile(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = max(0, min(len(s) - 1, math.ceil((p / 100.0) * len(s)) - 1))
    return float(s[idx])


def render_line_chart_svg(chart: dict[str, Any], width: int = 760, height: int = 230) -> str:
    series_list = [s for s in (chart.get("series") or []) if s.get("values")]
    if not series_list:
        return ""
    unit = str(chart.get("unit") or "")
    x_label = str(chart.get("x_label") or "")
    pad_l, pad_r, pad_t, pad_b = 58, 18, 22, 34
    pw = width - pad_l - pad_r
    ph = height - pad_t - pad_b

    all_y: list[float] = []
    all_x: list[float] = []
    for s in series_list:
        ys = [float(v) for v in s["values"] if v is not None and math.isfinite(float(v))]
        xs = s.get("x") or list(range(1, len(s["values"]) + 1))
        all_y.extend(ys)
        all_x.extend(float(v) for v in xs[: len(s["values"])])
    if not all_y:
        return ""

    limit_max = chart.get("limit_max")
    limit_min = chart.get("limit_min")
    if limit_max is not None:
        all_y.append(float(limit_max))
    if limit_min is not None:
        all_y.append(float(limit_min))

    y_lo, y_hi, y_ticks = _nice_bounds(min(all_y), max(all_y), ticks=4)
    x_lo = min(all_x) if all_x else 0.0
    x_hi = max(all_x) if all_x else 1.0
    if abs(x_hi - x_lo) < 1e-9:
        x_hi = x_lo + 1.0

    def sx(x: float) -> float:
        return pad_l + (x - x_lo) / (x_hi - x_lo) * pw

    def sy(y: float) -> float:
        return pad_t + (1.0 - (y - y_lo) / (y_hi - y_lo)) * ph

    parts: list[str] = [
        f"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 {width} {height}' class='chart-svg' role='img'>"
    ]
    # Grid & Y labels
    for tv in y_ticks:
        yy = sy(tv)
        parts.append(f"<line x1='{pad_l}' y1='{yy:.1f}' x2='{width-pad_r}' y2='{yy:.1f}' stroke='#e2e8f0' stroke-width='1'/>")
        parts.append(
            f"<text x='{pad_l-8}' y='{yy+4:.1f}' text-anchor='end' fill='#64748b' font-size='10.5' font-family='Consolas,monospace'>{html.escape(_fmt_num(tv))}</text>"
        )
    # X labels (start / mid / end)
    for xv in (x_lo, (x_lo + x_hi) / 2.0, x_hi):
        xx = sx(xv)
        lbl = f"{_fmt_num(xv)}{x_label}"
        parts.append(
            f"<text x='{xx:.1f}' y='{height-10}' text-anchor='middle' fill='#64748b' font-size='10.5' font-family='Consolas,monospace'>{html.escape(lbl)}</text>"
        )
    # Threshold lines
    if limit_max is not None:
        ly = sy(float(limit_max))
        parts.append(f"<line x1='{pad_l}' y1='{ly:.1f}' x2='{width-pad_r}' y2='{ly:.1f}' stroke='#dc2626' stroke-width='1.2' stroke-dasharray='5,4'/>")
        parts.append(
            f"<text x='{width-pad_r-4}' y='{max(pad_t+10, ly-4):.1f}' text-anchor='end' fill='#dc2626' font-size='10'>上限 {_fmt_num(float(limit_max))}{html.escape(unit)}</text>"
        )
    if limit_min is not None:
        ly = sy(float(limit_min))
        parts.append(f"<line x1='{pad_l}' y1='{ly:.1f}' x2='{width-pad_r}' y2='{ly:.1f}' stroke='#d97706' stroke-width='1.2' stroke-dasharray='5,4'/>")
        parts.append(
            f"<text x='{width-pad_r-4}' y='{min(height-pad_b-4, ly+12):.1f}' text-anchor='end' fill='#d97706' font-size='10'>下限 {_fmt_num(float(limit_min))}{html.escape(unit)}</text>"
        )

    # Series polylines & dots
    for idx, s in enumerate(series_list):
        color = str(s.get("color") or _PALETTE[idx % len(_PALETTE)])
        xs = s.get("x") or list(range(1, len(s["values"]) + 1))
        ys = s["values"]
        pts: list[str] = []
        dots: list[str] = []
        sname = html.escape(str(s.get("name") or f"series-{idx+1}"))
        step_dot = max(1, len(ys) // 60)  # 点太多时降采样圆点，折线仍全量绘制
        for i, (xv, yv) in enumerate(zip(xs, ys)):
            if yv is None or not math.isfinite(float(yv)):
                continue
            cx, cy = sx(float(xv)), sy(float(yv))
            pts.append(f"{cx:.1f},{cy:.1f}")
            if i % step_dot == 0 or i == len(ys) - 1:
                tip = f"{sname} ({_fmt_num(float(xv))}{x_label}): {_fmt_num(float(yv))}{unit}"
                dots.append(f"<circle cx='{cx:.1f}' cy='{cy:.1f}' r='2.4' fill='{color}'><title>{html.escape(tip)}</title></circle>")
        if pts:
            parts.append(f"<polyline fill='none' stroke='{color}' stroke-width='1.9' points='{' '.join(pts)}'/>")
            parts.extend(dots)

    parts.append(f"<line x1='{pad_l}' y1='{pad_t+ph}' x2='{width-pad_r}' y2='{pad_t+ph}' stroke='#94a3b8' stroke-width='1'/>")
    parts.append("</svg>")
    return "".join(parts)


def render_histogram_svg(chart: dict[str, Any], width: int = 760, height: int = 210) -> str:
    raw_vals = [float(v) for v in (chart.get("values") or []) if v is not None and math.isfinite(float(v))]
    if len(raw_vals) < 2:
        return ""
    unit = str(chart.get("unit") or "")
    bins = max(4, min(20, int(chart.get("bins") or 10)))
    lo, hi = min(raw_vals), max(raw_vals)
    if abs(hi - lo) < 1e-9:
        lo -= 0.5
        hi += 0.5
    bw = (hi - lo) / bins
    counts = [0] * bins
    for v in raw_vals:
        b = min(bins - 1, max(0, int((v - lo) / bw)))
        counts[b] += 1
    max_c = max(counts) or 1

    pad_l, pad_r, pad_t, pad_b = 46, 18, 22, 34
    pw = width - pad_l - pad_r
    ph = height - pad_t - pad_b
    bar_w = pw / bins

    parts = [f"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 {width} {height}' class='chart-svg' role='img'>"]
    for t in range(0, 5):
        yv = max_c * t / 4.0
        yy = pad_t + (1.0 - t / 4.0) * ph
        parts.append(f"<line x1='{pad_l}' y1='{yy:.1f}' x2='{width-pad_r}' y2='{yy:.1f}' stroke='#e2e8f0' stroke-width='1'/>")
        parts.append(f"<text x='{pad_l-8}' y='{yy+4:.1f}' text-anchor='end' fill='#64748b' font-size='10.5' font-family='Consolas,monospace'>{int(round(yv))}</text>")
    for i, c in enumerate(counts):
        bh = (c / max_c) * ph
        bx = pad_l + i * bar_w + 2
        by = pad_t + ph - bh
        b_lo = lo + i * bw
        b_hi = b_lo + bw
        tip = f"{_fmt_num(b_lo)}~{_fmt_num(b_hi)}{unit}: {c} 次"
        parts.append(
            f"<rect x='{bx:.1f}' y='{by:.1f}' width='{max(2.0, bar_w-4):.1f}' height='{bh:.1f}' rx='2' fill='#3b82f6' fill-opacity='0.82'><title>{html.escape(tip)}</title></rect>"
        )
    # Percentile markers
    for label, p, col in (("P50", 50, "#059669"), ("P95", 95, "#d97706"), ("P99", 99, "#dc2626")):
        pv = _percentile(raw_vals, p)
        px = pad_l + ((pv - lo) / (hi - lo)) * pw
        parts.append(f"<line x1='{px:.1f}' y1='{pad_t}' x2='{px:.1f}' y2='{pad_t+ph}' stroke='{col}' stroke-width='1.5' stroke-dasharray='4,3'/>")
        parts.append(f"<text x='{px:.1f}' y='{pad_t-6}' text-anchor='middle' fill='{col}' font-size='10' font-weight='600'>{label}:{_fmt_num(pv)}</text>")
    parts.append(f"<text x='{pad_l}' y='{height-10}' fill='#64748b' font-size='10.5' font-family='Consolas,monospace'>{_fmt_num(lo)}{html.escape(unit)}</text>")
    parts.append(f"<text x='{width-pad_r}' y='{height-10}' text-anchor='end' fill='#64748b' font-size='10.5' font-family='Consolas,monospace'>{_fmt_num(hi)}{html.escape(unit)}</text>")
    parts.append(f"<line x1='{pad_l}' y1='{pad_t+ph}' x2='{width-pad_r}' y2='{pad_t+ph}' stroke='#94a3b8' stroke-width='1'/>")
    parts.append("</svg>")
    return "".join(parts)


def render_bar_chart_svg(chart: dict[str, Any], width: int = 760, height: int = 230) -> str:
    items = chart.get("items") or []
    if not items:
        return ""
    pad_l, pad_r, pad_t, pad_b = 58, 18, 24, 48
    pw = width - pad_l - pad_r
    ph = height - pad_t - pad_b
    vals: list[float] = [0.0]
    for it in items:
        vals.append(float(it.get("baseline", 0)))
        vals.append(float(it.get("current", 0)))
    y_lo, y_hi, y_ticks = _nice_bounds(min(vals), max(vals), ticks=4)
    span = y_hi - y_lo or 1.0
    gw = pw / len(items)
    bw = min(28.0, gw * 0.34)

    def sy(v: float) -> float:
        return pad_t + (1.0 - (v - y_lo) / span) * ph

    parts = [f"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 {width} {height}' class='chart-svg' role='img'>"]
    for tv in y_ticks:
        yy = sy(tv)
        parts.append(f"<line x1='{pad_l}' y1='{yy:.1f}' x2='{width-pad_r}' y2='{yy:.1f}' stroke='#e2e8f0' stroke-width='1'/>")
        parts.append(f"<text x='{pad_l-8}' y='{yy+4:.1f}' text-anchor='end' fill='#64748b' font-size='10.5' font-family='Consolas,monospace'>{html.escape(_fmt_num(tv))}</text>")
    y0 = sy(0.0)
    for i, it in enumerate(items):
        cx = pad_l + (i + 0.5) * gw
        bv = float(it.get("baseline", 0))
        cv = float(it.get("current", 0))
        regressed = bool(it.get("regressed", False))
        lbl = str(it.get("label") or "")
        by = sy(max(bv, 0.0))
        bh = abs(sy(bv) - y0)
        cy = sy(max(cv, 0.0))
        ch = abs(sy(cv) - y0)
        c_col = "#dc2626" if regressed else "#059669"
        parts.append(f"<rect x='{cx-bw-2:.1f}' y='{by:.1f}' width='{bw:.1f}' height='{max(1.0, bh):.1f}' rx='2' fill='#94a3b8'><title>{html.escape(lbl)} 基线: {_fmt_num(bv)}</title></rect>")
        parts.append(f"<rect x='{cx+2:.1f}' y='{cy:.1f}' width='{bw:.1f}' height='{max(1.0, ch):.1f}' rx='2' fill='{c_col}'><title>{html.escape(lbl)} 当前: {_fmt_num(cv)}</title></rect>")
        parts.append(f"<text x='{cx:.1f}' y='{height-24}' text-anchor='middle' fill='#334155' font-size='10.5'>{html.escape(lbl[:14])}</text>")
        if it.get("delta_pct") is not None:
            dp = float(it["delta_pct"])
            parts.append(f"<text x='{cx:.1f}' y='{height-10}' text-anchor='middle' fill='{c_col}' font-size='10' font-family='Consolas,monospace'>{dp:+.1f}%</text>")
    parts.append(f"<line x1='{pad_l}' y1='{y0:.1f}' x2='{width-pad_r}' y2='{y0:.1f}' stroke='#94a3b8' stroke-width='1'/>")
    parts.append("</svg>")
    return "".join(parts)


def render_chart_card(chart: dict[str, Any]) -> str:
    ctype = str(chart.get("type") or "line").lower()
    title = html.escape(str(chart.get("title") or "未命名图表"))
    subtitle = html.escape(str(chart.get("subtitle") or ""))
    if ctype == "histogram":
        svg = render_histogram_svg(chart)
        legend = "<span class='chart-leg'><i style='background:#3b82f6'></i>频次</span><span class='chart-leg'><i style='background:#059669'></i>P50</span><span class='chart-leg'><i style='background:#d97706'></i>P95</span><span class='chart-leg'><i style='background:#dc2626'></i>P99</span>"
    elif ctype == "bar":
        svg = render_bar_chart_svg(chart)
        legend = "<span class='chart-leg'><i style='background:#94a3b8'></i>基线</span><span class='chart-leg'><i style='background:#059669'></i>正常/改善</span><span class='chart-leg'><i style='background:#dc2626'></i>退化超限</span>"
    else:
        svg = render_line_chart_svg(chart)
        series = chart.get("series") or []
        legend = "".join(
            f"<span class='chart-leg'><i style='background:{html.escape(str(s.get('color') or _PALETTE[i % len(_PALETTE)]))}'></i>{html.escape(str(s.get('name') or f's{i+1}'))}</span>"
            for i, s in enumerate(series)
        )
    if not svg:
        return ""
    sub_html = f"<span class='muted'> · {subtitle}</span>" if subtitle else ""
    summary = str(chart.get("summary") or "")
    sum_html = f"<div class='chart-summary mono'>{html.escape(summary)}</div>" if summary else ""
    return (
        f"<div class='chart-card'>"
        f"<div class='chart-head'><div><b>{title}</b>{sub_html}</div><div class='chart-legends'>{legend}</div></div>"
        f"{svg}{sum_html}</div>"
    )


def extract_charts(
    steps: list[dict[str, Any]],
    metrics: list[dict[str, Any]],
    extra: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """收集显式图表规格，并从重复测量指标中自动派生趋势折线图与直方图。"""
    charts: list[dict[str, Any]] = []
    if isinstance(extra, dict) and isinstance(extra.get("charts"), list):
        charts.extend(c for c in extra["charts"] if isinstance(c, dict))
    for s in steps:
        meta = s.get("meta") or {}
        if isinstance(meta, dict) and isinstance(meta.get("charts"), list):
            charts.extend(c for c in meta["charts"] if isinstance(c, dict))

    # 若步骤没有显式吐出某指标图表，自动从 measurements 中聚合 (>= 3 个数值点)
    existing_titles = {str(c.get("title") or "") for c in charts}
    grouped: dict[str, list[dict[str, Any]]] = {}
    for m in metrics:
        val = m.get("value")
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            continue
        name = str(m.get("name") or "")
        if not name:
            continue
        grouped.setdefault(name, []).append(m)

    for name, items in grouped.items():
        if len(items) < 3:
            continue
        if any(name in t for t in existing_titles):
            continue
        vals = [round(float(it["value"]), 3) for it in items]
        unit = str(items[0].get("unit") or "")
        limit_max = next((it["limit_max"] for it in items if it.get("limit_max") is not None), None)
        p50 = _percentile(vals, 50)
        p95 = _percentile(vals, 95)
        avg = sum(vals) / len(vals)
        charts.append({
            "type": "line",
            "title": f"{name} 趋势曲线",
            "subtitle": f"自动采集 · {len(vals)} 点",
            "unit": unit,
            "x_label": "",
            "limit_max": limit_max,
            "series": [{"name": name, "x": list(range(1, len(vals) + 1)), "values": vals}],
            "summary": f"n={len(vals)} · avg={_fmt_num(avg)}{unit} · P50={_fmt_num(p50)}{unit} · P95={_fmt_num(p95)}{unit} · max={_fmt_num(max(vals))}{unit}",
        })
        if len(vals) >= 6:
            charts.append({
                "type": "histogram",
                "title": f"{name} 分布直方图",
                "subtitle": f"{len(vals)} 样本",
                "unit": unit,
                "values": vals,
                "summary": f"min={_fmt_num(min(vals))}{unit} · P50={_fmt_num(p50)}{unit} · P95={_fmt_num(p95)}{unit} · P99={_fmt_num(_percentile(vals, 99))}{unit}",
            })
    return charts


def render_charts_section(charts: list[dict[str, Any]]) -> str:
    cards = [render_chart_card(c) for c in charts]
    cards = [c for c in cards if c]
    if not cards:
        return ""
    return (
        "<div class='card'><h3 style='margin:0 0 12px;font-size:14px'>性能与趋势图表</h3>"
        f"<div class='charts-grid'>{''.join(cards)}</div></div>"
    )
