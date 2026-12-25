# -*- coding: utf-8 -*-
"""性能测试插件 (perf) 与离线 SVG 图表报告模块单元测试。"""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path

import yaml

from scptest.core.context import CancelToken, RunContext
from scptest.core.engine import GenericEngine
from scptest.core.registry import PluginRegistry
from scptest.core.storage import LocalFileStorage
from scptest.plugins.perf.stats import compare_metrics, linear_slope_per_min, percentile, summarize_series
from scptest.plugins.perf.steps import (
    PerfCompareBaselineStep,
    PerfHostMonitorStartStep,
    PerfHostMonitorStopStep,
    PerfRecordSeriesStep,
)
from scptest.plugins.reporters import HtmlReportListener
from scptest.plugins.reporters.charts import (
    extract_charts,
    render_bar_chart_svg,
    render_charts_section,
    render_histogram_svg,
    render_line_chart_svg,
)


class TestPerfAndCharts(unittest.TestCase):
    def test_registry_discovers_perf_without_errors(self) -> None:
        reg = PluginRegistry()
        reg.discover_package("scptest.plugins")
        self.assertEqual(reg.list_load_errors(), [])
        expected = {
            "perf.host_monitor_start",
            "perf.host_monitor_stop",
            "perf.ssh_monitor_start",
            "perf.ssh_monitor_stop",
            "perf.decode_benchmark",
            "perf.compare_baseline",
            "perf.record_series",
        }
        registered = {s["action"] for s in reg.list_steps()}
        self.assertTrue(expected.issubset(registered))

    def test_stats_math_and_baseline_compare(self) -> None:
        vals = [10.0, 20.0, 30.0, 40.0, 50.0, 100.0]
        self.assertEqual(percentile(vals, 50), 30.0)
        self.assertEqual(percentile(vals, 95), 100.0)
        # 60s 内从 100 涨到 110 -> +10/min
        slope = linear_slope_per_min([0.0, 30.0, 60.0], [100.0, 105.0, 110.0])
        self.assertAlmostEqual(slope, 10.0, places=2)
        st = summarize_series(vals, [0, 10, 20, 30, 40, 50])
        self.assertEqual(st["count"], 6)
        self.assertGreater(st["slope_per_min"], 0)

        cmp_res = compare_metrics(
            {"p95_ms": 100.0, "ok_rate_pct": 99.0},
            {"p95_ms": 130.0, "ok_rate_pct": 98.0},
            max_regress_pct=15.0,
        )
        self.assertFalse(cmp_res["passed"])
        self.assertEqual(len(cmp_res["regressions"]), 1)
        self.assertEqual(cmp_res["regressions"][0]["key"], "p95_ms")

    def test_host_monitor_live_current_process(self) -> None:
        ctx = RunContext(run_id="pm1", resources={}, cancel_token=CancelToken())
        r1 = PerfHostMonitorStartStep().execute(ctx, {"name": "self", "process_name": "", "pid": os.getpid(), "interval_s": 0.15})
        self.assertTrue(r1.passed)
        time.sleep(0.45)
        r2 = PerfHostMonitorStopStep().execute(ctx, {"name": "self", "max_hung_count": 0})
        self.assertTrue(r2.passed)
        self.assertGreaterEqual(r2.output_var["samples"], 1)
        self.assertTrue(r2.meta.get("charts"))
        self.assertEqual(len(r2.attachments), 2)

    def test_record_series_and_compare_baseline_steps(self) -> None:
        ctx = RunContext(run_id="ps1", resources={}, cancel_token=CancelToken())
        for i in range(4):
            sr = PerfRecordSeriesStep().execute(ctx, {"name": "lat_ms", "value": 100 + i * 10, "unit": "ms", "flush": i == 3})
            self.assertTrue(sr.passed)
        self.assertEqual(len(sr.meta["charts"]), 1)

        with tempfile.TemporaryDirectory() as tmp:
            bf = Path(tmp) / "base.json"
            bf.write_text(json.dumps({"p95_ms": 500.0, "ok_rate_pct": 99.0}), encoding="utf-8")
            cr = PerfCompareBaselineStep().execute(ctx, {"baseline_file": str(bf), "current": {"p95_ms": 520.0, "ok_rate_pct": 99.0}})
            self.assertTrue(cr.passed)
            self.assertEqual(cr.meta["charts"][0]["type"], "bar")

    def test_svg_charts_and_html_report_embedding(self) -> None:
        line_svg = render_line_chart_svg({
            "type": "line", "title": "t", "unit": "ms", "limit_max": 100,
            "series": [{"name": "lat", "x": [1, 2, 3], "values": [20, 50, 90]}],
        })
        self.assertIn("<svg", line_svg)
        self.assertIn("polyline", line_svg)
        hist_svg = render_histogram_svg({"type": "histogram", "values": [10, 20, 20, 30, 50, 90], "unit": "ms"})
        self.assertIn("<rect", hist_svg)
        bar_svg = render_bar_chart_svg({"type": "bar", "items": [{"label": "p95", "baseline": 100, "current": 120, "regressed": True, "delta_pct": 20.0}]})
        self.assertIn("+20.0%", bar_svg)

        # HtmlReportListener 自动从 measurements 派生图表并写入 charts.json 与 report.html
        with tempfile.TemporaryDirectory() as tmp:
            lis = HtmlReportListener(storage=LocalFileStorage(Path(tmp)), project_id="p1")
            lis.on_run_start("r1", {"plan_name": "Perf Demo", "mode": "once", "project_id": "p1"}, {})
            metrics = [{"step_no": i, "name": "decode_latency", "value": 400 + i * 25, "unit": "ms", "limit_max": 800} for i in range(1, 8)]
            charts = extract_charts([], metrics)
            self.assertGreaterEqual(len(charts), 2)
            self.assertIn("性能与趋势图表", render_charts_section(charts))
            for m in metrics:
                from scptest.core.contracts import Metric
                lis.on_metric("r1", Metric(name=m["name"], value=m["value"], unit=m["unit"], limit_max=m["limit_max"]), m["step_no"])
            out = lis.on_run_end("r1", {"overall_passed": True, "status": "passed", "passed": 7, "total": 7, "pass_rate": 100, "duration_ms": 1200}, [])
            html_text = Path(out["report_html"]).read_text(encoding="utf-8")
            self.assertIn("性能与趋势图表", html_text)
            self.assertIn("<svg", html_text)
            self.assertTrue((Path(out["report_html"]).parent / "charts.json").is_file())

    def test_generic_perf_flow_validates_cleanly(self) -> None:
        reg = PluginRegistry()
        reg.discover_package("scptest.plugins")
        plan = {
            "id": "demo_perf_flow",
            "name": "通用性能测试示例",
            "steps": [
                {"id": "m1", "action": "perf.host_monitor_start", "label": "开始宿主机监控", "params": {"interval_s": 0.5}},
                {"id": "w1", "action": "control.wait", "label": "等待采样", "params": {"seconds": 0.2}},
                {"id": "m2", "action": "perf.host_monitor_stop", "label": "结束宿主机监控", "params": {}},
            ],
        }
        res = GenericEngine(reg).validate_plan(plan)
        errors = res.get("errors", []) if isinstance(res, dict) else list(res)
        self.assertEqual(errors, [], f"perf flow 校验失败: {errors}")


if __name__ == "__main__":
    unittest.main()
