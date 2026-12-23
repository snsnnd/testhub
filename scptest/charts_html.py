# -*- coding: utf-8 -*-
"""
独立离线 HTML 数据图报告生成器（零外部 CDN，纯内联 SVG）
- 03 压测报告：内存/CPU 双曲线、耗时序列 + P95 线、存图数量曲线、异常/灯常亮事件时间轴
- 06 KPI 报告：分类别读码率分组柱状对比图、分类别 P95 耗时分组对比图、退化/改善样本 Diff 表
- 通用报告：步骤明细、HEX 报文折叠、参数前后 Diff
"""
from __future__ import annotations

import html
from typing import Any

_BASE_CSS = """
body{font-family:system-ui,-apple-system,"Microsoft YaHei",sans-serif;background:#f4f6f9;color:#0f172a;margin:0;padding:24px;line-height:1.45;font-size:13px}
.wrap{max-width:1280px;margin:0 auto}
.card{background:#fff;border:1px solid #e2e8f0;border-radius:10px;padding:16px 18px;margin-bottom:14px;box-shadow:0 1px 2px rgba(15,23,42,.04)}
h1{margin:0 0 6px;font-size:20px} h2{margin:0 0 10px;font-size:14.5px;font-weight:600}
.meta{color:#475569;font-size:12.5px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin-bottom:14px}
.kpi{background:#fff;border:1px solid #e2e8f0;border-radius:10px;padding:12px 14px}
.kpi .lbl{font-size:11.5px;color:#64748b}
.kpi .val{font-size:22px;font-weight:700;margin-top:4px;font-variant-numeric:tabular-nums}
.kpi .sub{font-size:11px;color:#64748b;margin-top:2px}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:14px}
@media(max-width:960px){.grid2{grid-template-columns:1fr}}
table{width:100%;border-collapse:collapse;font-size:12px}
th,td{border-bottom:1px solid #e2e8f0;padding:7px 8px;text-align:left;vertical-align:top}
th{background:#f8fafc;color:#475569;font-weight:600}
.pass{background:#dcfce7;color:#15803d;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600}
.fail{background:#fee2e2;color:#b91c1c;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600}
.warn{background:#fef3c7;color:#b45309;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600}
code{background:#f1f5f9;padding:1px 4px;border-radius:4px;font-family:Consolas,monospace;font-size:11px}
.mono{font-family:Consolas,monospace;font-size:11.5px}
.legend{display:flex;gap:14px;font-size:11.5px;color:#475569;margin-bottom:6px;align-items:center}
.sw{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:4px}
"""


def _page(title: str, body: str) -> str:
    return f'<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><title>{html.escape(title)}</title><style>{_BASE_CSS}</style></head><body><div class="wrap">{body}</div></body></html>'


def _svg_line_chart(
    points_a: list[tuple[float, float]],
    color_a: str,
    label_a: str,
    unit: str = "",
    points_b: list[tuple[float, float]] | None = None,
    color_b: str = "#f59e0b",
    label_b: str = "",
    ref_line: tuple[float, str, str] | None = None,
    height: int = 210,
) -> str:
    if not points_a:
        return '<div style="color:#64748b;padding:24px;text-align:center">无采样数据</div>'
    W, H, PL, PR, PT, PB = 580, height, 48, 22, 18, 28
    xs = [p[0] for p in points_a]
    ys = [p[1] for p in points_a] + ([p[1] for p in points_b] if points_b else [])
    if ref_line:
        ys.append(ref_line[0])
    xmin, xmax = min(xs), max(xs)
    if xmax == xmin:
        xmax = xmin + 1
    ymin, ymax = min(ys), max(ys)
    pad = (ymax - ymin) * 0.12 if ymax > ymin else max(1.0, abs(ymax) * 0.15)
    ymin = max(0.0, ymin - pad) if min(ys) >= 0 else ymin - pad
    ymax = ymax + pad

    def sx(x: float) -> float:
        return PL + (x - xmin) / (xmax - xmin) * (W - PL - PR)

    def sy(y: float) -> float:
        return (H - PB) - (y - ymin) / (ymax - ymin) * (H - PT - PB)

    grid = []
    for i in range(4):
        v = ymin + (ymax - ymin) * i / 3
        yy = sy(v)
        grid.append(f'<line x1="{PL}" y1="{yy:.1f}" x2="{W-PR}" y2="{yy:.1f}" stroke="#e2e8f0" stroke-dasharray="3,3"/>')
        grid.append(f'<text x="{PL-6}" y="{yy+4:.1f}" text-anchor="end" font-size="10" fill="#64748b">{v:.1f}</text>')

    poly_a = " ".join(f"{sx(x):.1f},{sy(y):.1f}" for x, y in points_a)
    area_a = f"{sx(points_a[0][0]):.1f},{H-PB} {poly_a} {sx(points_a[-1][0]):.1f},{H-PB}"
    svg_parts = grid + [
        f'<polygon points="{area_a}" fill="{color_a}" fill-opacity="0.09"/>',
        f'<polyline points="{poly_a}" fill="none" stroke="{color_a}" stroke-width="2" stroke-linejoin="round"/>',
    ]
    if points_b:
        poly_b = " ".join(f"{sx(x):.1f},{sy(y):.1f}" for x, y in points_b)
        svg_parts.append(f'<polyline points="{poly_b}" fill="none" stroke="{color_b}" stroke-width="1.8" stroke-dasharray="4,2"/>')
    if ref_line:
        ry = sy(ref_line[0])
        svg_parts.append(f'<line x1="{PL}" y1="{ry:.1f}" x2="{W-PR}" y2="{ry:.1f}" stroke="{ref_line[1]}" stroke-width="1.3" stroke-dasharray="5,3"/>')
        svg_parts.append(f'<text x="{W-PR-4}" y="{ry-4:.1f}" text-anchor="end" font-size="10" fill="{ref_line[1]}">{html.escape(ref_line[2])}</text>')

    svg_parts.append(f'<text x="{PL}" y="{H-8}" font-size="10" fill="#64748b">#{int(xmin)}</text>')
    svg_parts.append(f'<text x="{W-PR}" y="{H-8}" text-anchor="end" font-size="10" fill="#64748b">#{int(xmax)} {html.escape(unit)}</text>')

    legend = f'<div class="legend"><span><i class="sw" style="background:{color_a}"></i>{html.escape(label_a)}</span>'
    if points_b and label_b:
        legend += f'<span><i class="sw" style="background:{color_b}"></i>{html.escape(label_b)}</span>'
    legend += '</div>'
    return legend + f'<svg viewBox="0 0 {W} {H}" style="width:100%;height:auto;display:block">{"".join(svg_parts)}</svg>'


def _svg_grouped_bars(
    labels: list[str],
    vals_cur: list[float],
    vals_base: list[float] | None,
    max_val: float | None = None,
    unit: str = "%",
    higher_is_better: bool = True,
) -> str:
    if not labels:
        return '<div style="color:#64748b;padding:24px;text-align:center">无分组数据</div>'
    W, H, PL, PR, PT, PB = 580, 235, 44, 16, 18, 46
    hi = max_val if max_val is not None else max(vals_cur + (vals_base or [0]) + [1]) * 1.15
    if hi <= 0:
        hi = 1.0
    n = len(labels)
    slot = (W - PL - PR) / n

    parts = []
    for i in range(4):
        v = hi * i / 3
        yy = (H - PB) - (v / hi) * (H - PT - PB)
        parts.append(f'<line x1="{PL}" y1="{yy:.1f}" x2="{W-PR}" y2="{yy:.1f}" stroke="#e2e8f0" stroke-dasharray="3,3"/>')
        parts.append(f'<text x="{PL-6}" y="{yy+4:.1f}" text-anchor="end" font-size="10" fill="#64748b">{v:.0f}</text>')

    for i, lbl in enumerate(labels):
        cx = PL + i * slot + slot / 2
        if vals_base is not None:
            bw = min(22, slot * 0.34)
            bv = vals_base[i]
            bh = (bv / hi) * (H - PT - PB)
            by = (H - PB) - bh
            parts.append(f'<rect x="{cx - bw - 1:.1f}" y="{by:.1f}" width="{bw:.1f}" height="{bh:.1f}" rx="2" fill="#94a3b8"><title>基线 {lbl}: {bv}{unit}</title></rect>')
            cv = vals_cur[i]
            ch = (cv / hi) * (H - PT - PB)
            cy = (H - PB) - ch
            worse = (cv < bv - 0.5) if higher_is_better else (cv > bv * 1.15)
            col = "#dc2626" if worse else "#0d9488"
            parts.append(f'<rect x="{cx + 1:.1f}" y="{cy:.1f}" width="{bw:.1f}" height="{ch:.1f}" rx="2" fill="{col}"><title>当前 {lbl}: {cv}{unit}</title></rect>')
            parts.append(f'<text x="{cx + 1 + bw/2:.1f}" y="{cy - 4:.1f}" text-anchor="middle" font-size="9.5" fill="{col}">{cv:.0f}</text>')
        else:
            bw = min(30, slot * 0.52)
            cv = vals_cur[i]
            ch = (cv / hi) * (H - PT - PB)
            cy = (H - PB) - ch
            parts.append(f'<rect x="{cx - bw/2:.1f}" y="{cy:.1f}" width="{bw:.1f}" height="{ch:.1f}" rx="2" fill="#0d9488"><title>{lbl}: {cv}{unit}</title></rect>')
            parts.append(f'<text x="{cx:.1f}" y="{cy - 4:.1f}" text-anchor="middle" font-size="9.5" fill="#0f766e">{cv:.0f}</text>')
        parts.append(f'<text x="{cx:.1f}" y="{H - PB + 16}" text-anchor="middle" font-size="10" fill="#334155">{html.escape(lbl)}</text>')

    legend = '<div class="legend">'
    if vals_base is not None:
        legend += '<span><i class="sw" style="background:#94a3b8"></i>基线版本</span>'
    legend += '<span><i class="sw" style="background:#0d9488"></i>当前版本 (正常/改善)</span><span><i class="sw" style="background:#dc2626"></i>当前版本 (退化)</span></div>'
    return legend + f'<svg viewBox="0 0 {W} {H}" style="width:100%;height:auto;display:block">{"".join(parts)}</svg>'


def render_stress_report(
    run_id: str,
    identity: dict[str, str],
    summary: dict[str, Any],
    series: list[dict[str, Any]],
    events: list[dict[str, Any]],
    diff: list[dict[str, Any]],
) -> str:
    mem_pts = [(p["idx"], p["mem_mb"]) for p in series]
    cpu_pts = [(p["idx"], p["cpu_pct"]) for p in series]
    lat_pts = [(p["idx"], p["latency_ms"]) for p in series]
    img_pts = [(p["idx"], float(p["saved_images"])) for p in series]

    st_badge = '<span class="pass">PASS</span>' if summary["overall_passed"] else '<span class="fail">FAIL</span>'
    ev_rows = "".join(
        f'<tr><td class="mono">#{e["idx"]}</td><td class="mono">{e["t_s"]}s</td>'
        f'<td><span class="{"fail" if e["type"]=="LED_STUCK" else "warn"}">{html.escape(e["type"])}</span></td>'
        f'<td>{html.escape(e["detail"])}</td></tr>'
        for e in events
    ) or '<tr><td colspan="4" style="color:#64748b">未检测到异常事件（无失败、无灯常亮、无严重耗时尖刺）</td></tr>'

    body = f"""
    <div class="card">
      <h1>{st_badge} 03 压力与极端工况报告</h1>
      <div class="meta">运行ID：<code>{html.escape(run_id)}</code> · 机型：<code>{html.escape(identity.get("model",""))}</code> · 固件：<code>{html.escape(identity.get("fw_version",""))}</code> · 设备号：<code>{html.escape(identity.get("device_id",""))}</code></div>
    </div>
    <div class="kpis">
      <div class="kpi"><div class="lbl">读码成功率</div><div class="val" style="color:#0d9488">{summary['decode_rate']}%</div><div class="sub">{summary['passed']}/{summary['total']} 次</div></div>
      <div class="kpi"><div class="lbl">耗时 P50 / P95 / Max</div><div class="val" style="font-size:18px">{summary['p50_ms']} / {summary['p95_ms']} / {summary['max_ms']}</div><div class="sub">毫秒 (ms)</div></div>
      <div class="kpi"><div class="lbl">灯常亮告警</div><div class="val" style="color:{'#b91c1c' if summary['led_stuck_count'] else '#15803d'}">{summary['led_stuck_count']}</div><div class="sub">曝光灯/瞄准灯检查</div></div>
      <div class="kpi"><div class="lbl">内存净变化</div><div class="val" style="color:{'#b91c1c' if summary['mem_leak_suspected'] else '#15803d'}">{'+' if summary['mem_delta_mb']>=0 else ''}{summary['mem_delta_mb']} MB</div><div class="sub">{summary['mem_start_mb']} → {summary['mem_end_mb']} MB</div></div>
    </div>
    <div class="grid2">
      <div class="card"><h2>① 内存 (MB) 与 CPU (%) 随触发次数曲线</h2>{_svg_line_chart(mem_pts, "#0d9488", "内存 (MB)", "触发次数", cpu_pts, "#f59e0b", "CPU (%)")}</div>
      <div class="card"><h2>② 单次触发耗时曲线 (ms)</h2>{_svg_line_chart(lat_pts, "#2563eb", "耗时 (ms)", "触发次数", ref_line=(summary['p95_ms'], "#dc2626", f"P95={summary['p95_ms']}ms"))}</div>
    </div>
    <div class="grid2">
      <div class="card"><h2>③ 存图数量曲线（1500 循环覆盖阈值）</h2>{_svg_line_chart(img_pts, "#7c3aed", "历史存图数", "触发次数", ref_line=(1500.0, "#dc2626", "循环上限 1500"))}</div>
      <div class="card"><h2>④ 异常 / 灯常亮事件时间轴 ({len(events)} 条)</h2>
        <div style="max-height:225px;overflow-y:auto"><table><thead><tr><th>序号</th><th>时间</th><th>类型</th><th>详情</th></tr></thead><tbody>{ev_rows}</tbody></table></div>
      </div>
    </div>
    """
    return _page(f"压测报告 {run_id}", body)


def render_kpi_report(
    run_id: str,
    identity: dict[str, str],
    summary: dict[str, Any],
    extra: dict[str, Any],
) -> str:
    cur_m = extra["metrics"]
    base_m = extra.get("baseline_metrics")
    cats = list(cur_m["categories"].keys())
    cur_rates = [cur_m["categories"][c]["decode_rate"] for c in cats]
    base_rates = [base_m["categories"][c]["decode_rate"] for c in cats] if base_m else None
    cur_p95 = [cur_m["categories"][c]["p95_ms"] for c in cats]
    base_p95 = [base_m["categories"][c]["p95_ms"] for c in cats] if base_m else None

    st_badge = '<span class="pass">PASS</span>' if summary["overall_passed"] else '<span class="fail">REGRESSION</span>'
    delta_txt = ""
    if summary.get("decode_rate_delta") is not None:
        d = summary["decode_rate_delta"]
        delta_txt = f"较基线 {extra['baseline_name']}: {'+' if d>=0 else ''}{d}%"

    reg_rows = "".join(
        f'<tr><td class="mono">{html.escape(x["name"])}</td><td>{html.escape(x["category"])}</td>'
        f'<td><span class="pass">{x["base_status"]}</span> ({x["base_ms"]}ms)</td>'
        f'<td><span class="fail">{x["status"]}</span> ({x["ms"]}ms)</td>'
        f'<td class="mono">{html.escape(x["expect"])} → {html.escape(x["actual"])}</td></tr>'
        for x in extra.get("regressed_samples", [])
    ) or '<tr><td colspan="5" style="color:#15803d">无退化样本（上一版能读的本版全部通过）</td></tr>'

    cat_rows = "".join(
        f'<tr><td><strong>{html.escape(c)}</strong></td><td class="mono">{cur_m["categories"][c]["ok"]}/{cur_m["categories"][c]["total"]}</td>'
        f'<td class="mono">{cur_m["categories"][c]["decode_rate"]}%</td>'
        f'<td class="mono">{base_m["categories"][c]["decode_rate"] if base_m else "-"}%</td>'
        f'<td class="mono">{cur_m["categories"][c]["p50_ms"]} / {cur_m["categories"][c]["p95_ms"]} / {cur_m["categories"][c]["max_ms"]} ms</td></tr>'
        for c in cats
    )

    body = f"""
    <div class="card">
      <h1>{st_badge} 06 算法指标回归对比报告 (KPI)</h1>
      <div class="meta">运行ID：<code>{html.escape(run_id)}</code> · 机型：<code>{html.escape(identity.get("model",""))}</code> · 固件：<code>{html.escape(identity.get("fw_version",""))}</code> · 基线：<code>{html.escape(extra.get("baseline_name") or "无")}</code></div>
    </div>
    <div class="kpis">
      <div class="kpi"><div class="lbl">总读码率</div><div class="val" style="color:{'#b91c1c' if not summary['overall_passed'] else '#0d9488'}">{summary['decode_rate']}%</div><div class="sub">{html.escape(delta_txt or f"{summary['passed']}/{summary['total']} 张")}</div></div>
      <div class="kpi"><div class="lbl">误码率</div><div class="val">{summary['misread_rate']}%</div><div class="sub">需严控为 0%</div></div>
      <div class="kpi"><div class="lbl">耗时 P50 / P95 / Max</div><div class="val" style="font-size:18px">{summary['p50_ms']} / {summary['p95_ms']} / {summary['max_ms']}</div><div class="sub">毫秒 (ms)</div></div>
      <div class="kpi"><div class="lbl">退化样本数</div><div class="val" style="color:{'#b91c1c' if summary['regressed_count'] else '#15803d'}">{summary['regressed_count']}</div><div class="sub">改善 {summary['improved_count']} 张</div></div>
    </div>
    <div class="grid2">
      <div class="card"><h2>① 分类别读码率对比 (%)</h2>{_svg_grouped_bars(cats, cur_rates, base_rates, max_val=105, unit="%", higher_is_better=True)}</div>
      <div class="card"><h2>② 分类别 P95 解码耗时对比 (ms)</h2>{_svg_grouped_bars(cats, cur_p95, base_p95, max_val=None, unit="ms", higher_is_better=False)}</div>
    </div>
    <div class="card"><h2>③ 退化样本 Diff（上一版 OK → 本版 FAIL）</h2>
      <table><thead><tr><th>样本图</th><th>类别</th><th>基线状态</th><th>当前状态</th><th>期望 → 实际</th></tr></thead><tbody>{reg_rows}</tbody></table>
    </div>
    <div class="card"><h2>④ 分类别明细统计</h2>
      <table><thead><tr><th>类别</th><th>通过/总数</th><th>当前读码率</th><th>基线读码率</th><th>耗时 P50 / P95 / Max</th></tr></thead><tbody>{cat_rows}</tbody></table>
    </div>
    """
    return _page(f"KPI 报告 {run_id}", body)


def render_generic_report(
    run_id: str,
    title: str,
    identity: dict[str, str],
    summary: dict[str, Any],
    steps: list[dict[str, Any]],
    diff: list[dict[str, Any]],
) -> str:
    st_badge = '<span class="pass">PASS</span>' if summary.get("failed", 0) == 0 else '<span class="fail">FAIL</span>'
    srows = "".join(
        f'<tr><td class="mono">{s["step_no"]}</td><td><code>{html.escape(s["action"])}</code></td>'
        f'<td class="mono">{html.escape(s["target"])}</td><td class="mono">{html.escape(str(s["value"]))}</td>'
        f'<td class="mono">{html.escape(str(s["actual"])[:110])}</td>'
        f'<td>{html.escape(s["expect_op"])} {html.escape(str(s["expect_val"]))}</td>'
        f'<td><span class="{"pass" if s["passed"] else "fail"}">{"PASS" if s["passed"] else "FAIL"}</span></td>'
        f'<td class="mono">{s["duration_ms"]}ms</td>'
        f'<td style="color:#b91c1c">{html.escape(s.get("error",""))}</td></tr>'
        for s in steps
    )
    drows = "".join(
        f'<tr><td class="mono">{html.escape(d["alias"])}</td><td>{html.escape(str(d["before"]))}</td><td>{html.escape(str(d["after"]))}</td></tr>'
        for d in diff
    ) or '<tr><td colspan="3" style="color:#64748b">运行前后设备参数一致</td></tr>'

    body = f"""
    <div class="card">
      <h1>{st_badge} {html.escape(title)}</h1>
      <div class="meta">运行ID：<code>{html.escape(run_id)}</code> · 机型：<code>{html.escape(identity.get("model",""))}</code> · 固件：<code>{html.escape(identity.get("fw_version",""))}</code> · 设备号：<code>{html.escape(identity.get("device_id",""))}</code> · 通过：{summary['passed']}/{summary['total']} ({summary.get('pass_rate',0)}%) · 耗时：{summary['duration_ms']}ms</div>
    </div>
    <div class="card"><h2>步骤执行明细</h2>
      <table><thead><tr><th>#</th><th>动作</th><th>目标</th><th>输入</th><th>实际返回</th><th>断言</th><th>结果</th><th>耗时</th><th>说明</th></tr></thead><tbody>{srows}</tbody></table>
    </div>
    <div class="card"><h2>参数变更 Diff</h2>
      <table><thead><tr><th>参数别名</th><th>运行前</th><th>运行后</th></tr></thead><tbody>{drows}</tbody></table>
    </div>
    """
    return _page(title, body)
