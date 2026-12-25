# -*- coding: utf-8 -*-
"""性能与资源监控原子步骤插件（perf.*）。"""
from __future__ import annotations

import csv
import io
import json
import socket
import time
from pathlib import Path
from typing import Any

from ...core.contracts import Attachment, Metric, StepPlugin, StepResult
from ...core.registry import PluginRegistry
from .monitors import HostProcessMonitor, SshDeviceMonitor
from .stats import compare_metrics, summarize_series


def _rows_to_csv(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return ""
    keys: list[str] = []
    for r in rows:
        for k in r.keys():
            if k not in keys:
                keys.append(k)
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=keys)
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue()


class PerfHostMonitorStartStep(StepPlugin):
    action = "perf.host_monitor_start"
    group = "性能测试"
    label = "启动本机/上位机性能监控"
    description = "在后台持续采样指定本机进程的 CPU%、内存 RSS、线程、句柄、GDI/USER 对象与未响应状态。"
    color = "#0ea5e9"
    lane = "monitor"
    params_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "监控会话名", "default": "host_mon"},
            "process_name": {"type": "string", "title": "进程名（可选）", "default": ""},
            "pid": {"type": "integer", "title": "指定 PID(可选)", "default": 0},
            "interval_s": {"type": "number", "title": "采样间隔(秒)", "default": 0.5},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.perf_counter()
        name = str(params.get("name") or "host_mon")
        mon = HostProcessMonitor(
            process_name=str(params.get("process_name") or ""),
            pid=int(params.get("pid") or 0),
            interval_s=float(params.get("interval_s", 0.5)),
        )
        info = mon.start()
        ctx.snapshots[f"__perf_host_{name}"] = mon
        return StepResult(
            ok=True,
            passed=True,
            actual=f"监控已启动 ({params.get('process_name') or info['pid']}, {mon.interval_s}s)",
            duration_ms=(time.perf_counter() - t0) * 1000,
            meta=info,
        )


class PerfHostMonitorStopStep(StepPlugin):
    action = "perf.host_monitor_stop"
    group = "性能测试"
    label = "停止本机/上位机性能监控并出图"
    description = "结束采样、计算 CPU/RSS/句柄/GDI 曲线与内存增长斜率，输出离线 SVG 图表与 CSV 附件。"
    color = "#0284c7"
    lane = "monitor"
    params_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "监控会话名", "default": "host_mon"},
            "max_cpu_pct": {"type": "number", "title": "最大允许 CPU%(可选)"},
            "max_rss_mb": {"type": "number", "title": "最大允许内存 MB(可选)"},
            "max_rss_slope_mb_per_min": {"type": "number", "title": "最大允许内存增长斜率 MB/min(泄漏门限)"},
            "max_hung_count": {"type": "integer", "title": "允许未响应次数", "default": 0},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.perf_counter()
        name = str(params.get("name") or "host_mon")
        mon = ctx.snapshots.pop(f"__perf_host_{name}", None)
        if not isinstance(mon, HostProcessMonitor):
            return StepResult(ok=False, passed=False, error=f"未找到运行中的本机监控会话: {name!r}")
        rows = mon.stop()
        alive_rows = [r for r in rows if r.get("alive")]
        ts = [r["t_s"] for r in alive_rows]
        cpu_vals = [r.get("cpu_pct", 0.0) for r in alive_rows]
        rss_vals = [r.get("rss_mb", 0.0) for r in alive_rows]
        gdi_vals = [r.get("gdi_objects", 0) for r in alive_rows]
        hdl_vals = [r.get("handles", 0) for r in alive_rows]
        hung_cnt = sum(1 for r in alive_rows if r.get("hung"))

        cpu_st = summarize_series(cpu_vals, ts)
        rss_st = summarize_series(rss_vals, ts)
        gdi_st = summarize_series(gdi_vals, ts)
        hdl_st = summarize_series(hdl_vals, ts)

        errs: list[str] = []
        if not alive_rows:
            errs.append("采样期间目标进程未运行")
        if params.get("max_cpu_pct") not in (None, "") and cpu_st["max"] > float(params["max_cpu_pct"]):
            errs.append(f"峰值 CPU {cpu_st['max']}% > 阈值 {params['max_cpu_pct']}%")
        if params.get("max_rss_mb") not in (None, "") and rss_st["max"] > float(params["max_rss_mb"]):
            errs.append(f"峰值 RSS {rss_st['max']}MB > 阈值 {params['max_rss_mb']}MB")
        if params.get("max_rss_slope_mb_per_min") not in (None, "") and rss_st["slope_per_min"] > float(params["max_rss_slope_mb_per_min"]):
            errs.append(f"内存增长斜率 {rss_st['slope_per_min']}MB/min > 阈值 {params['max_rss_slope_mb_per_min']}MB/min")
        if hung_cnt > int(params.get("max_hung_count", 0)):
            errs.append(f"检测到界面未响应 {hung_cnt} 次")

        charts: list[dict[str, Any]] = []
        if alive_rows:
            charts.append({
                "type": "line",
                "title": f"上位机/本机内存与 CPU 曲线 ({mon.process_name or mon.initial_seen_pid})",
                "subtitle": f"{len(alive_rows)} 点 · 重启 {mon.restarts} 次 · 未响应 {hung_cnt} 次",
                "x_label": "s",
                "unit": "",
                "limit_max": float(params["max_rss_mb"]) if params.get("max_rss_mb") not in (None, "") else None,
                "series": [
                    {"name": "RSS(MB)", "x": ts, "values": rss_vals, "color": "#2563eb"},
                    {"name": "CPU(%)", "x": ts, "values": cpu_vals, "color": "#d97706"},
                ],
                "summary": f"RSS avg={rss_st['avg']}MB max={rss_st['max']}MB slope={rss_st['slope_per_min']:+.2f}MB/min · CPU avg={cpu_st['avg']}% max={cpu_st['max']}%",
            })
            if any(gdi_vals) or any(hdl_vals):
                charts.append({
                    "type": "line",
                    "title": f"句柄与 GDI 对象曲线 ({mon.process_name or mon.initial_seen_pid})",
                    "subtitle": f"{len(alive_rows)} 点",
                    "x_label": "s",
                    "series": [
                        {"name": "Handles", "x": ts, "values": hdl_vals, "color": "#7c3aed"},
                        {"name": "GDI 对象", "x": ts, "values": gdi_vals, "color": "#059669"},
                    ],
                    "summary": f"Handles {hdl_st['min']:.0f}->{hdl_st['max']:.0f} · GDI {gdi_st['min']:.0f}->{gdi_st['max']:.0f}",
                })

        summary = {"samples": len(alive_rows), "restarts": mon.restarts, "hung_count": hung_cnt, "cpu": cpu_st, "rss_mb": rss_st, "handles": hdl_st, "gdi": gdi_st}
        atts = [
            Attachment(name=f"{name}_samples.csv", content_type="text/csv", content=_rows_to_csv(rows)),
            Attachment(name=f"{name}_summary.json", content_type="application/json", content=json.dumps(summary, ensure_ascii=False, indent=2)),
        ]
        return StepResult(
            ok=True,
            passed=not errs,
            actual=f"n={len(alive_rows)} RSS={rss_st['avg']}/{rss_st['max']}MB CPU={cpu_st['avg']}/{cpu_st['max']}% hung={hung_cnt}",
            error="; ".join(errs),
            duration_ms=(time.perf_counter() - t0) * 1000,
            output_var=summary,
            metrics={"cpu_avg_pct": cpu_st["avg"], "cpu_max_pct": cpu_st["max"], "rss_max_mb": rss_st["max"], "rss_slope_mb_per_min": rss_st["slope_per_min"], "hung_count": hung_cnt},
            measurements=[
                Metric(name="host_rss_max", value=rss_st["max"], unit="MB"),
                Metric(name="host_cpu_max", value=cpu_st["max"], unit="%"),
            ],
            attachments=atts,
            meta={"summary": summary, "charts": charts},
        )


class PerfSshMonitorStartStep(StepPlugin):
    action = "perf.ssh_monitor_start"
    group = "性能测试"
    label = "启动设备端 SSH 资源监控"
    description = "在后台通过 SSH 采样嵌入式读码器（PID 漂移/重启、CPU%、VmRSS、Threads、FD、load1、磁盘、错图数）。"
    color = "#0891b2"
    lane = "monitor"
    params_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "监控会话名", "default": "dev_mon"},
            "host": {"type": "string", "title": "设备 IP", "default": ""},
            "username": {"type": "string", "title": "SSH 用户名", "default": ""},
            "password": {"type": "string", "title": "SSH 密码(建议走环境变量/vars)", "default": ""},
            "source_ip": {"type": "string", "title": "本机绑定源 IP(可选)", "default": ""},
            "process_name": {"type": "string", "title": "目标进程名", "default": ""},
            "interval_s": {"type": "number", "title": "采样间隔(秒)", "default": 2.0},
            "err_img_dir": {"type": "string", "title": "错图目录监控(可选)", "default": ""},
        },
        "required": ["host", "username"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.perf_counter()
        name = str(params.get("name") or "dev_mon")
        mon = SshDeviceMonitor(
            host=str(params["host"]),
            user=str(params["username"]),
            password=str(params.get("password") or ""),
            source_ip=str(params.get("source_ip") or ""),
            process_name=str(params.get("process_name") or ""),
            interval_s=float(params.get("interval_s", 2.0)),
            err_img_dir=str(params.get("err_img_dir") or ""),
        )
        mon.start()
        ctx.snapshots[f"__perf_ssh_{name}"] = mon
        return StepResult(
            ok=True,
            passed=True,
            actual=f"SSH 监控已启动 ({params['host']}, {mon.process_name}, {mon.interval_s}s)",
            duration_ms=(time.perf_counter() - t0) * 1000,
        )


class PerfSshMonitorStopStep(StepPlugin):
    action = "perf.ssh_monitor_stop"
    group = "性能测试"
    label = "停止设备端 SSH 资源监控并出图"
    description = "汇总设备 CPU/内存/线程/FD/负载/重启次数并生成离线 SVG 曲线与 CSV 附件。"
    color = "#0e7490"
    lane = "monitor"
    params_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "监控会话名", "default": "dev_mon"},
            "allow_restarts": {"type": "integer", "title": "允许目标进程重启次数", "default": 0},
            "max_rss_slope_mb_per_min": {"type": "number", "title": "最大内存增长斜率 MB/min(可选)"},
            "max_disk_pct": {"type": "number", "title": "最大磁盘占用%(可选)", "default": 90},
            "max_load1": {"type": "number", "title": "最大 load1(可选)"},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.perf_counter()
        name = str(params.get("name") or "dev_mon")
        mon = ctx.snapshots.pop(f"__perf_ssh_{name}", None)
        if not isinstance(mon, SshDeviceMonitor):
            return StepResult(ok=False, passed=False, error=f"未找到运行中的 SSH 监控会话: {name!r}")
        rows = mon.stop()
        ok_rows = [r for r in rows if r.get("ssh_ok")]
        ts = [r["t_s"] for r in ok_rows]
        rss_vals = [r.get("rss_mb") for r in ok_rows if "rss_mb" in r]
        rss_ts = [r["t_s"] for r in ok_rows if "rss_mb" in r]
        cpu_vals = [r.get("cpu_pct") for r in ok_rows if "cpu_pct" in r]
        cpu_ts = [r["t_s"] for r in ok_rows if "cpu_pct" in r]
        fd_vals = [r.get("fd_cnt") for r in ok_rows if "fd_cnt" in r]
        fd_ts = [r["t_s"] for r in ok_rows if "fd_cnt" in r]
        load_vals = [r.get("load1") for r in ok_rows if "load1" in r]
        disk_vals = [r.get("disk_pct") for r in ok_rows if "disk_pct" in r]

        rss_st = summarize_series(rss_vals, rss_ts)
        cpu_st = summarize_series(cpu_vals, cpu_ts)
        fd_st = summarize_series(fd_vals, fd_ts)
        load_st = summarize_series(load_vals, [r["t_s"] for r in ok_rows if "load1" in r])
        disk_max = max(disk_vals) if disk_vals else 0

        errs: list[str] = []
        if not ok_rows:
            errs.append("SSH 采样全部失败")
        if mon.restarts > int(params.get("allow_restarts", 0)):
            errs.append(f"目标进程 {mon.process_name} 发生重启 {mon.restarts} 次")
        if params.get("max_rss_slope_mb_per_min") not in (None, "") and rss_st["slope_per_min"] > float(params["max_rss_slope_mb_per_min"]):
            errs.append(f"设备内存斜率 {rss_st['slope_per_min']}MB/min > 阈值 {params['max_rss_slope_mb_per_min']}MB/min")
        if params.get("max_disk_pct") not in (None, "") and disk_max > float(params["max_disk_pct"]):
            errs.append(f"磁盘占用 {disk_max}% > 阈值 {params['max_disk_pct']}%")
        if params.get("max_load1") not in (None, "") and load_st["max"] > float(params["max_load1"]):
            errs.append(f"load1 峰值 {load_st['max']} > 阈值 {params['max_load1']}")

        charts: list[dict[str, Any]] = []
        if rss_vals or cpu_vals:
            series = []
            if rss_vals:
                series.append({"name": "VmRSS(MB)", "x": rss_ts, "values": rss_vals, "color": "#2563eb"})
            if cpu_vals:
                series.append({"name": "CPU(%)", "x": cpu_ts, "values": cpu_vals, "color": "#d97706"})
            charts.append({
                "type": "line",
                "title": f"设备端进程资源曲线 ({mon.host} / {mon.process_name})",
                "subtitle": f"{len(ok_rows)}/{len(rows)} 有效采样 · 重启 {mon.restarts} 次",
                "x_label": "s",
                "series": series,
                "summary": f"RSS avg={rss_st['avg']}MB max={rss_st['max']}MB slope={rss_st['slope_per_min']:+.2f}MB/min · CPU avg={cpu_st['avg']}% · load1 max={load_st['max']} · disk={disk_max}%",
            })
        if fd_vals:
            charts.append({
                "type": "line",
                "title": f"设备端句柄/FD 趋势 ({mon.process_name})",
                "subtitle": f"{len(fd_vals)} 点",
                "x_label": "s",
                "series": [{"name": "FD 数量", "x": fd_ts, "values": fd_vals, "color": "#7c3aed"}],
                "summary": f"FD min={fd_st['min']:.0f} max={fd_st['max']:.0f} slope={fd_st['slope_per_min']:+.2f}/min",
            })

        summary = {"samples_ok": len(ok_rows), "samples_total": len(rows), "restarts": mon.restarts, "rss_mb": rss_st, "cpu_pct": cpu_st, "fd_cnt": fd_st, "load1": load_st, "disk_max_pct": disk_max}
        atts = [
            Attachment(name=f"{name}_ssh_samples.csv", content_type="text/csv", content=_rows_to_csv(rows)),
            Attachment(name=f"{name}_ssh_summary.json", content_type="application/json", content=json.dumps(summary, ensure_ascii=False, indent=2)),
        ]
        return StepResult(
            ok=True,
            passed=not errs,
            actual=f"ok={len(ok_rows)}/{len(rows)} RSS={rss_st['avg']}MB restarts={mon.restarts} disk={disk_max}%",
            error="; ".join(errs),
            duration_ms=(time.perf_counter() - t0) * 1000,
            output_var=summary,
            metrics={"dev_rss_max_mb": rss_st["max"], "dev_cpu_avg_pct": cpu_st["avg"], "dev_restarts": mon.restarts, "dev_disk_pct": disk_max},
            attachments=atts,
            meta={"summary": summary, "charts": charts},
        )


class PerfDecodeBenchmarkStep(StepPlugin):
    action = "perf.decode_benchmark"
    group = "性能测试"
    label = "定频读码性能压测（P50/P95/P99/吞吐/自定义参数采样）"
    description = "按固定频率(rate_hz)触发 TCP 数据通道，采集端到端延迟、抖动、吞吐 FPS、漏拍次数与可选的设备属性耗时曲线，直接生成趋势折线图与直方图。"
    color = "#7c3aed"
    lane = "device"
    params_schema = {
        "type": "object",
        "properties": {
            "host": {"type": "string", "title": "设备 IP（留空取已连接资源 host）", "default": ""},
            "data_port": {"type": "integer", "title": "数据通道端口"},
            "source_ip": {"type": "string", "title": "本机绑定源 IP(可选)", "default": ""},
            "tx_hex": {"type": "string", "title": "触发报文 Hex", "default": ""},
            "count": {"type": "integer", "title": "总触发次数", "default": 30, "minimum": 1, "maximum": 5000},
            "rate_hz": {"type": "number", "title": "目标触发频率(Hz，0=背靠背最大速度)", "default": 0},
            "wait_s": {"type": "number", "title": "单次超时(秒)", "default": 4.0},
            "sample_params": {"type": "array", "title": "随每次成功同步采样的参数名列表（如 组件名.属性名）", "items": {"type": "string"}, "default": []},
            "max_p95_ms": {"type": "number", "title": "最大允许 P95 延迟(ms，可选)"},
            "min_ok_rate_pct": {"type": "number", "title": "最小允许成功率(%)", "default": 95.0},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.perf_counter()
        host = str(params.get("host") or "").strip()
        port = int(params.get("data_port") or 0)
        if not (1 <= port <= 65535):
            return StepResult(ok=False, passed=False, error="缺少有效 data_port 参数")
        src_ip = str(params.get("source_ip") or "")
        tx = bytes.fromhex(str(params.get("tx_hex") or "").replace(" ", ""))
        count = max(1, int(params.get("count", 30)))
        rate_hz = max(0.0, float(params.get("rate_hz", 0)))
        period_s = (1.0 / rate_hz) if rate_hz > 0 else 0.0
        wait_s = max(0.2, float(params.get("wait_s", 4.0)))
        sample_params = [str(p).strip() for p in (params.get("sample_params") or []) if str(p).strip()]

        param_res = None
        if ctx is not None:
            for obj in ctx.resources.values():
                if not host and getattr(obj, "host", ""):
                    host = str(getattr(obj, "host"))
                if sample_params and param_res is None and hasattr(obj, "client") and hasattr(obj, "resolve"):
                    param_res = obj
        if not host:
            return StepResult(ok=False, passed=False, error="未指定 host 且无已连接资源提供 host")

        rows: list[dict[str, Any]] = []
        lat_ok: list[float] = []
        sampled_series: dict[str, list[float]] = {k: [] for k in sample_params}
        ok_cnt = nr_cnt = timeout_cnt = err_cnt = missed_ticks = 0

        bench_start = time.monotonic()
        for i in range(1, count + 1):
            if getattr(ctx, "cancel_token", None) is not None and ctx.cancel_token.cancelled:
                break
            if period_s > 0:
                target_t = bench_start + (i - 1) * period_s
                now_t = time.monotonic()
                if now_t > target_t + period_s * 0.15:
                    missed_ticks += 1
                elif target_t > now_t:
                    time.sleep(target_t - now_t)

            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(wait_s)
            ts_rel = round(time.monotonic() - bench_start, 2)
            req_t0 = time.perf_counter()
            raw_text = ""
            status = "err"
            try:
                if src_ip:
                    s.bind((src_ip, 0))
                s.connect((host, port))
                s.sendall(tx)
                data = s.recv(4096)
                ms = round((time.perf_counter() - req_t0) * 1000.0, 2)
                raw_text = data.decode("gb18030", errors="replace").strip()
                if not data:
                    status = "empty"
                    err_cnt += 1
                elif raw_text.upper() == "NR":
                    status = "nr"
                    nr_cnt += 1
                else:
                    status = "ok"
                    ok_cnt += 1
                    lat_ok.append(ms)
            except socket.timeout:
                ms = round((time.perf_counter() - req_t0) * 1000.0, 2)
                status = "timeout"
                timeout_cnt += 1
            except Exception as exc:
                ms = round((time.perf_counter() - req_t0) * 1000.0, 2)
                raw_text = str(exc)
                status = "err"
                err_cnt += 1
            finally:
                s.close()

            sampled_vals: dict[str, Any] = {}
            if param_res is not None and status == "ok":
                for pkey in sample_params:
                    try:
                        c1, a1 = param_res.resolve(pkey)
                        v1 = param_res.client.get_attr(c1, a1).get("value")
                        if v1 not in (None, ""):
                            fv = float(v1)
                            sampled_series[pkey].append(fv)
                            sampled_vals[pkey] = fv
                    except Exception:
                        pass

            row: dict[str, Any] = {
                "seq": i, "t_s": ts_rel, "status": status, "latency_ms": ms,
                "reply": raw_text[:80],
            }
            for pkey in sample_params:
                row[pkey] = sampled_vals.get(pkey, "")
            rows.append(row)

        elapsed_s = max(0.001, time.monotonic() - bench_start)
        total_done = len(rows)
        ok_rate = round(ok_cnt / max(1, total_done) * 100.0, 2)
        throughput_fps = round(ok_cnt / elapsed_s, 2)
        lat_st = summarize_series(lat_ok)
        sampled_stats = {k: summarize_series(vs) for k, vs in sampled_series.items() if vs}

        errs: list[str] = []
        if params.get("max_p95_ms") not in (None, "") and lat_st["p95"] > float(params["max_p95_ms"]):
            errs.append(f"P95={lat_st['p95']}ms > 阈值 {params['max_p95_ms']}ms")
        min_ok = float(params.get("min_ok_rate_pct", 95.0))
        if ok_rate < min_ok:
            errs.append(f"成功率 {ok_rate}% < 阈值 {min_ok}%")

        charts: list[dict[str, Any]] = []
        all_seq = [r["seq"] for r in rows]
        all_ms = [r["latency_ms"] for r in rows]
        if all_ms:
            charts.append({
                "type": "line",
                "title": f"读码端到端延迟曲线 ({host}:{port}, {rate_hz or 'max'} Hz)",
                "subtitle": f"OK {ok_cnt}/{total_done} · 吞吐 {throughput_fps} fps · 漏拍 {missed_ticks}",
                "unit": "ms",
                "x_label": "",
                "limit_max": float(params["max_p95_ms"]) if params.get("max_p95_ms") not in (None, "") else None,
                "series": [{"name": "latency_ms", "x": all_seq, "values": all_ms, "color": "#2563eb"}],
                "summary": f"avg={lat_st['avg']}ms · P50={lat_st['p50']}ms · P95={lat_st['p95']}ms · P99={lat_st['p99']}ms · jitter(std)={lat_st['std']}ms",
            })
        if len(lat_ok) >= 4:
            charts.append({
                "type": "histogram",
                "title": "成功读码延迟分布直方图",
                "subtitle": f"n={len(lat_ok)}",
                "unit": "ms",
                "values": lat_ok,
                "summary": f"min={lat_st['min']}ms · max={lat_st['max']}ms · P95={lat_st['p95']}ms · P99={lat_st['p99']}ms",
            })
        if sampled_stats:
            palette = ["#059669", "#d97706", "#7c3aed", "#0284c7", "#dc2626"]
            algo_series = [
                {"name": k, "x": list(range(1, len(sampled_series[k]) + 1)), "values": sampled_series[k], "color": palette[idx % len(palette)]}
                for idx, k in enumerate(sampled_stats.keys())
            ]
            charts.append({
                "type": "line",
                "title": "设备内部采样参数趋势曲线",
                "subtitle": ", ".join(sampled_stats.keys()),
                "unit": "",
                "series": algo_series,
                "summary": " · ".join(f"{k} P95={st['p95']}" for k, st in sampled_stats.items()),
            })

        summary = {
            "total": total_done, "ok_count": ok_cnt, "nr_count": nr_cnt,
            "timeout_count": timeout_cnt, "error_count": err_cnt,
            "ok_rate_pct": ok_rate, "throughput_fps": throughput_fps,
            "missed_ticks": missed_ticks, "elapsed_s": round(elapsed_s, 2),
            "p50_ms": lat_st["p50"], "p95_ms": lat_st["p95"], "p99_ms": lat_st["p99"],
            "avg_ms": lat_st["avg"], "max_ms": lat_st["max"], "std_ms": lat_st["std"],
        }
        atts = [
            Attachment(name="decode_benchmark.csv", content_type="text/csv", content=_rows_to_csv(rows)),
            Attachment(name="decode_benchmark.json", content_type="application/json", content=json.dumps(summary, ensure_ascii=False, indent=2)),
        ]
        return StepResult(
            ok=True,
            passed=not errs,
            actual=f"OK {ok_cnt}/{total_done} ({ok_rate}%) · P95={lat_st['p95']}ms · {throughput_fps}fps · 漏拍={missed_ticks}",
            error="; ".join(errs),
            duration_ms=(time.perf_counter() - t0) * 1000,
            output_var=summary,
            metrics=summary,
            measurements=[
                Metric(name="decode_p95_ms", value=lat_st["p95"], unit="ms", limit_max=float(params["max_p95_ms"]) if params.get("max_p95_ms") not in (None, "") else None),
                Metric(name="decode_ok_rate_pct", value=ok_rate, unit="%", limit_min=min_ok),
                Metric(name="decode_throughput_fps", value=throughput_fps, unit="fps"),
            ],
            attachments=atts,
            meta={"summary": summary, "charts": charts},
        )


class PerfCompareBaselineStep(StepPlugin):
    action = "perf.compare_baseline"
    group = "性能测试"
    label = "KPI 基线回归对比"
    description = "把当前指标 dict 与基线 JSON 对比，退化超过阈值自动判红并生成对比柱状图。"
    color = "#db2777"
    lane = "assert"
    params_schema = {
        "type": "object",
        "properties": {
            "baseline_file": {"type": "string", "title": "基线 JSON 文件路径"},
            "current": {"title": "当前指标 dict（如 {{bench}}）"},
            "keys": {"type": "array", "title": "仅对比指定键(可选)", "items": {"type": "string"}},
            "lower_is_worse": {"type": "array", "title": "值越低越差的指标名", "items": {"type": "string"}, "default": ["ok_rate_pct", "throughput_fps", "pass_rate"]},
            "max_regress_pct": {"type": "number", "title": "最大允许退化百分比(%)", "default": 15.0},
        },
        "required": ["baseline_file", "current"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.perf_counter()
        bp = Path(str(params["baseline_file"]))
        if not bp.is_file():
            return StepResult(ok=False, passed=False, error=f"基线文件不存在: {bp}")
        base_data = json.loads(bp.read_text(encoding="utf-8"))
        cur = params["current"]
        if not isinstance(cur, dict):
            return StepResult(ok=False, passed=False, error="current 必须是指标字典 dict")
        res = compare_metrics(
            base_data,
            cur,
            max_regress_pct=float(params.get("max_regress_pct", 15.0)),
            lower_is_worse=list(params.get("lower_is_worse") or ["ok_rate_pct", "throughput_fps", "pass_rate"]),
            keys=list(params["keys"]) if params.get("keys") else None,
        )
        err = ""
        if not res["passed"]:
            err = "KPI 退化超限: " + ", ".join(f"{r['key']} ({r['baseline']}→{r['current']}, {r['delta_pct']:+.1f}%)" for r in res["regressions"])
        return StepResult(
            ok=True,
            passed=res["passed"],
            actual=f"对比 {len(res['items'])} 项 · 退化 {len(res['regressions'])} 项",
            error=err,
            duration_ms=(time.perf_counter() - t0) * 1000,
            output_var=res,
            meta={"charts": [res["chart"]], "items": res["items"], "regressions": res["regressions"]},
        )


class PerfRecordSeriesStep(StepPlugin):
    action = "perf.record_series"
    group = "性能测试"
    label = "记录自定义图表序列点"
    description = "把任意数值追加到命名序列中，达到 flush=true 时自动推送到报告趋势图表。"
    color = "#64748b"
    lane = "monitor"
    params_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "图表/序列名"},
            "value": {"type": "number", "title": "Y 轴数值"},
            "x": {"type": "number", "title": "X 轴值(可选，默认递增序号)"},
            "unit": {"type": "string", "title": "单位(可选)", "default": ""},
            "flush": {"type": "boolean", "title": "本步输出完整折线图到报告", "default": False},
        },
        "required": ["name", "value"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.perf_counter()
        name = str(params["name"])
        key = f"__perf_series_{name}"
        buf = ctx.snapshots.setdefault(key, {"x": [], "y": []})
        y = float(params["value"])
        x = float(params["x"]) if params.get("x") not in (None, "") else float(len(buf["y"]) + 1)
        buf["x"].append(x)
        buf["y"].append(y)
        meta: dict[str, Any] = {"points": len(buf["y"])}
        if bool(params.get("flush", False)):
            unit = str(params.get("unit") or "")
            st = summarize_series(buf["y"], buf["x"])
            meta["charts"] = [{
                "type": "line",
                "title": name,
                "subtitle": f"{len(buf['y'])} 点",
                "unit": unit,
                "series": [{"name": name, "x": buf["x"], "values": buf["y"], "color": "#2563eb"}],
                "summary": f"avg={st['avg']}{unit} · P95={st['p95']}{unit} · max={st['max']}{unit}",
            }]
        return StepResult(
            ok=True,
            passed=True,
            actual=f"{name}[{len(buf['y'])}]={y}",
            duration_ms=(time.perf_counter() - t0) * 1000,
            measurements=[Metric(name=name, value=y, unit=str(params.get("unit") or ""))],
            meta=meta,
        )


def register(registry: PluginRegistry) -> None:
    registry.register_step(PerfHostMonitorStartStep())
    registry.register_step(PerfHostMonitorStopStep())
    registry.register_step(PerfSshMonitorStartStep())
    registry.register_step(PerfSshMonitorStopStep())
    registry.register_step(PerfDecodeBenchmarkStep())
    registry.register_step(PerfCompareBaselineStep())
    registry.register_step(PerfRecordSeriesStep())
