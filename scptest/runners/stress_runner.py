# -*- coding: utf-8 -*-
"""03 压力与极端工况：高频触发 + 遥测曲线采集（内存/CPU/句柄/存图/耗时/灯灭事件）。"""
from __future__ import annotations

import csv
import json
import statistics
import time
from typing import Any

from ..charts_html import render_stress_report
from ..protocol import SCPClient
from ..repro import compute_diff, create_run_dir, make_step_rec, write_bundle


def run(
    client: SCPClient,
    count: int,
    interval_ms: int,
    sample_code: str,
    is_mock: bool,
    cmdline: str,
    tag: str = "",
) -> dict[str, Any]:
    run_id, run_dir = create_run_dir("03_stress", tag)
    t_all = time.perf_counter()
    identity = client.read_identity()
    before = client.snapshot_params()

    series: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []
    latencies: list[float] = []
    ok_cnt = fail_cnt = led_fail_cnt = 0

    for i in range(1, count + 1):
        elapsed_s = round(time.perf_counter() - t_all, 2)
        r = client.exec_action("trigger", sample_code)
        dt = float(r.get("duration_ms", 0))
        latencies.append(dt)
        ok = bool(r.get("ok")) and bool(r.get("value"))
        if ok:
            ok_cnt += 1
        else:
            fail_cnt += 1
            events.append({"idx": i, "t_s": elapsed_s, "type": "DECODE_FAIL", "detail": r.get("error") or "empty"})

        tel = client.exec_action("telemetry", "")
        mem_mb = cpu_pct = handles = saved_images = 0.0
        led_on = False
        if tel.get("ok"):
            try:
                td = json.loads(tel.get("value", "{}"))
                mem_mb = float(td.get("mem_mb", 0))
                cpu_pct = float(td.get("cpu_pct", 0))
                handles = int(td.get("handles", 0))
                saved_images = int(td.get("saved_images", 0))
                led_on = bool(td.get("led_on", False))
            except Exception:
                pass

        if led_on:
            led_fail_cnt += 1
            events.append({"idx": i, "t_s": elapsed_s, "type": "LED_STUCK", "detail": "曝光灯/瞄准灯常亮未熄灭"})
        if dt > 70:
            events.append({"idx": i, "t_s": elapsed_s, "type": "LATENCY_SPIKE", "detail": f"耗时尖刺 {dt}ms"})

        series.append({
            "idx": i,
            "t_s": elapsed_s,
            "latency_ms": round(dt, 2),
            "ok": ok,
            "cpu_pct": cpu_pct,
            "mem_mb": round(mem_mb, 2),
            "handles": handles,
            "saved_images": saved_images,
            "led_on": led_on,
        })
        if interval_ms > 0 and i < count:
            time.sleep(interval_ms / 1000.0)

    # 写入 CSV 方便二次分析
    csv_path = run_dir / "timeseries.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["idx", "t_s", "latency_ms", "ok", "cpu_pct", "mem_mb", "handles", "saved_images", "led_on"])
        w.writeheader()
        w.writerows(series)

    after = client.snapshot_params()
    diff = compute_diff(before, after)
    sl = sorted(latencies) if latencies else [0.0]
    p50 = round(statistics.median(sl), 1)
    p95 = round(sl[min(len(sl) - 1, int(len(sl) * 0.95))], 1)
    pmax = round(max(sl), 1)
    mem_start = series[0]["mem_mb"] if series else 0.0
    mem_end = series[-1]["mem_mb"] if series else 0.0
    mem_delta = round(mem_end - mem_start, 2)
    mem_leak = mem_delta > 8.0
    overall_pass = (fail_cnt == 0) and (led_fail_cnt == 0) and (not mem_leak)

    summary = {
        "total": count,
        "passed": ok_cnt,
        "failed": fail_cnt + (1 if led_fail_cnt else 0) + (1 if mem_leak else 0),
        "decode_rate": round(ok_cnt / count * 100, 1) if count else 0.0,
        "p50_ms": p50,
        "p95_ms": p95,
        "max_ms": pmax,
        "led_stuck_count": led_fail_cnt,
        "mem_start_mb": mem_start,
        "mem_end_mb": mem_end,
        "mem_delta_mb": mem_delta,
        "mem_leak_suspected": mem_leak,
        "overall_passed": overall_pass,
        "duration_ms": round((time.perf_counter() - t_all) * 1000, 1),
    }
    steps = [
        make_step_rec(1, "stress_trigger", sample_code, f"{count},{interval_ms}", "range", "95,100", ok_cnt / count * 100 >= 95, f"{summary['decode_rate']}%", ok_cnt / count * 100 >= 95, "", summary["duration_ms"]),
        make_step_rec(2, "check_led", "LED1-4/LASER", "", "eq", "0", led_fail_cnt == 0, str(led_fail_cnt), led_fail_cnt == 0, f"检测到 {led_fail_cnt} 次灯常亮" if led_fail_cnt else "", 0),
        make_step_rec(3, "check_mem_slope", "MVP_QApp", "", "range", "-5,8", not mem_leak, str(mem_delta), not mem_leak, f"内存净增长 +{mem_delta}MB，疑似泄漏" if mem_leak else "", 0),
    ]
    extra = {"series": series, "events": events}
    html = render_stress_report(run_id, identity, summary, series, events, diff)
    return write_bundle(
        run_id, run_dir, "03_stress", cmdline, identity,
        client.host, client.port, is_mock, before, after,
        steps, client.async_logs, summary, extra_data=extra, html_report=html,
    )
