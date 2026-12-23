# -*- coding: utf-8 -*-
"""
统一方案执行器：根据 Profile (01~07) 与目标设备/模拟机执行测试，
并在每条测试记录中完整封存：
  - profile_snapshot.yaml   （怎么测、测谁、阈值、步骤/用例全文）
  - interface_snapshot.json （本次采用的导入接口版本定义）
  - manifest / summary / diff / steps / logs / timeseries / report.html
"""
from __future__ import annotations

import csv
import json
import statistics
import time
from typing import Any

from .. import interfaces, profiles
from ..charts_html import render_generic_report, render_kpi_report, render_stress_report
from ..mock_device import temporary_mock
from ..protocol import SCPClient, resolve_param
from ..repro import compute_diff, create_run_dir, eval_expect, make_step_rec, write_bundle
from .flow_runner import execute_steps
from .kpi_runner import BASELINES_DIR, DEFAULT_SAMPLE_MANIFEST, _calc_metrics


def _run_with_client(
    client: SCPClient,
    profile: dict[str, Any],
    is_mock: bool,
    cmdline: str,
    tag: str = "",
) -> dict[str, Any]:
    ptype = profile.get("type", "02_flow")
    pid = profile.get("id", "custom")
    pname = profile.get("name", pid)
    cfg = profile.get("config", {}) or {}
    tgt = profile.get("target", {}) or {}
    if_ver = tgt.get("interface_version", "")

    iface_doc = interfaces.load_interface(if_ver) if if_ver else interfaces.load_interface("")
    iface_items = iface_doc.get("items", [])
    if_name = iface_doc.get("name", "")

    run_id, run_dir = create_run_dir(ptype, tag or pid)
    t_all = time.perf_counter()
    identity = client.read_identity()
    before = client.snapshot_params()
    after = dict(before)
    steps: list[dict[str, Any]] = []
    extra: dict[str, Any] | None = None
    html = ""
    summary: dict[str, Any] = {}

    if ptype == "01_params":
        sec_filter = (cfg.get("filter_section") or "").strip()
        check_ne = bool(cfg.get("check_non_empty", False))
        entries = [x for x in iface_items if (not sec_filter or sec_filter in x.get("section", ""))]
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
            passed = ok and (not check_ne or bool(str(val).strip()))
            err = "" if passed else ("读取失败" if not ok else "值为空")
            if passed:
                ok_cnt += 1
            else:
                fail_cnt += 1
            steps.append(make_step_rec(idx, "get_param", it.get("alias", it["attr"]), "", "not_empty" if check_ne else "ok", "", ok, val, passed, err, (time.perf_counter() - t0) * 1000, tx, rx, it.get("section", "")))
        total = len(entries)
        summary = {"total": total, "passed": ok_cnt, "failed": fail_cnt, "pass_rate": round(ok_cnt / total * 100, 1) if total else 0.0, "overall_passed": fail_cnt == 0, "duration_ms": round((time.perf_counter() - t_all) * 1000, 1)}
        html = render_generic_report(run_id, f"01 接口完整性 — {pname} ({if_name})", identity, summary, steps, [])

    elif ptype in ("02_flow", "05_persist"):
        steps, p_c, f_c = execute_steps(client, cfg.get("steps", []), iface_items=iface_items)
        after = client.snapshot_params()
        diff = compute_diff(before, after)
        total = len(steps)
        summary = {"total": total, "passed": p_c, "failed": f_c, "pass_rate": round(p_c / total * 100, 1) if total else 0.0, "overall_passed": f_c == 0, "duration_ms": round((time.perf_counter() - t_all) * 1000, 1)}
        title = f"{'02 端到端链路' if ptype=='02_flow' else '05 持久化与恢复'} — {pname}"
        html = render_generic_report(run_id, title, identity, summary, steps, diff)

    elif ptype == "03_stress":
        count = max(1, int(cfg.get("count", 40)))
        interval_ms = max(0, int(cfg.get("interval_ms", 20)))
        sample = str(cfg.get("sample_code") or "CODE128:STRESS_FRAME")
        do_led = bool(cfg.get("check_led", True))
        max_mem_delta = float(cfg.get("max_mem_delta_mb", 8.0))
        max_p95 = float(cfg.get("max_p95_ms", 120.0))
        min_rate = float(cfg.get("min_decode_rate", 95.0))

        series, events, lats = [], [], []
        ok_cnt = fail_cnt = led_fail = 0
        for i in range(1, count + 1):
            t_s = round(time.perf_counter() - t_all, 2)
            r = client.exec_action("trigger", sample)
            dt = float(r.get("duration_ms", 0))
            lats.append(dt)
            ok = bool(r.get("ok")) and bool(r.get("value"))
            if ok:
                ok_cnt += 1
            else:
                fail_cnt += 1
                events.append({"idx": i, "t_s": t_s, "type": "DECODE_FAIL", "detail": r.get("error") or "empty"})
            tel = client.exec_action("telemetry", "")
            td = json.loads(tel.get("value", "{}")) if tel.get("ok") else {}
            mem_mb = float(td.get("mem_mb", 0))
            cpu_pct = float(td.get("cpu_pct", 0))
            handles = int(td.get("handles", 0))
            saved_imgs = int(td.get("saved_images", 0))
            led_on = bool(td.get("led_on", False))
            if do_led and led_on:
                led_fail += 1
                events.append({"idx": i, "t_s": t_s, "type": "LED_STUCK", "detail": "曝光灯/瞄准灯常亮"})
            if dt > max_p95 * 0.65 and dt > 60:
                events.append({"idx": i, "t_s": t_s, "type": "LATENCY_SPIKE", "detail": f"耗时尖刺 {dt}ms"})
            series.append({"idx": i, "t_s": t_s, "latency_ms": round(dt, 2), "ok": ok, "cpu_pct": cpu_pct, "mem_mb": round(mem_mb, 2), "handles": handles, "saved_images": saved_imgs, "led_on": led_on})
            if interval_ms > 0 and i < count:
                time.sleep(interval_ms / 1000.0)

        with (run_dir / "timeseries.csv").open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=["idx", "t_s", "latency_ms", "ok", "cpu_pct", "mem_mb", "handles", "saved_images", "led_on"])
            w.writeheader()
            w.writerows(series)

        after = client.snapshot_params()
        diff = compute_diff(before, after)
        sl = sorted(lats) or [0.0]
        p50 = round(statistics.median(sl), 1)
        p95 = round(sl[min(len(sl) - 1, int(len(sl) * 0.95))], 1)
        pmax = round(max(sl), 1)
        rate = round(ok_cnt / count * 100, 1)
        mem_s = series[0]["mem_mb"] if series else 0.0
        mem_e = series[-1]["mem_mb"] if series else 0.0
        mem_d = round(mem_e - mem_s, 2)
        mem_leak = mem_d > max_mem_delta
        p95_bad = p95 > max_p95
        rate_bad = rate < min_rate
        overall = (not rate_bad) and (led_fail == 0) and (not mem_leak) and (not p95_bad)
        summary = {
            "total": count, "passed": ok_cnt, "failed": fail_cnt + (1 if led_fail else 0) + (1 if mem_leak else 0) + (1 if p95_bad else 0),
            "decode_rate": rate, "p50_ms": p50, "p95_ms": p95, "max_ms": pmax,
            "led_stuck_count": led_fail, "mem_start_mb": mem_s, "mem_end_mb": mem_e, "mem_delta_mb": mem_d,
            "mem_leak_suspected": mem_leak, "overall_passed": overall, "duration_ms": round((time.perf_counter() - t_all) * 1000, 1),
        }
        steps = [
            make_step_rec(1, "decode_rate", sample, f"{count}次/{interval_ms}ms", "range", f"{min_rate},100", True, f"{rate}%", not rate_bad, f"低于门限 {min_rate}%" if rate_bad else "", summary["duration_ms"]),
            make_step_rec(2, "latency_p95", "trigger", "", "range", f"0,{max_p95}", True, f"{p95}ms", not p95_bad, f"超过门限 {max_p95}ms" if p95_bad else "", 0),
            make_step_rec(3, "check_led", "LED1-4/LASER", "", "eq", "0", led_fail == 0, str(led_fail), led_fail == 0, f"常亮 {led_fail} 次" if led_fail else "", 0),
            make_step_rec(4, "check_mem_slope", "MVP_QApp", "", "range", f"-5,{max_mem_delta}", not mem_leak, f"{mem_d}MB", not mem_leak, f"净增 +{mem_d}MB > {max_mem_delta}MB" if mem_leak else "", 0),
        ]
        extra = {"series": series, "events": events}
        html = render_stress_report(run_id, identity, summary, series, events, diff)

    elif ptype == "04_fuzz":
        p_c = f_c = 0
        for idx, it in enumerate(cfg.get("cases", []), 1):
            t0 = time.perf_counter()
            target, val, op, note = str(it["target"]), str(it["value"]), str(it.get("expect_op", "fail")), str(it.get("note", ""))
            try:
                comp, attr = resolve_param(target, iface_items)
                r = client.set_attr(comp, attr, val)
                ok, actual, tx, rx = r["ok"], (r.get("value", "") if r["ok"] else r.get("error", "")), r.get("tx_hex", ""), r.get("rx_hex", "")
            except Exception as e:
                ok, actual, tx, rx = False, str(e), "", ""
            passed, err = eval_expect(op, "", ok, actual)
            p_c += int(passed)
            f_c += int(not passed)
            steps.append(make_step_rec(idx, "fuzz_set", target, val, op, "", ok, actual, passed, err, (time.perf_counter() - t0) * 1000, tx, rx, note))
        t0 = time.perf_counter()
        ra = client.exec_action("trigger", "QR:STILL_ALIVE_OK")
        alive = ra.get("ok", False) and "STILL_ALIVE_OK" in ra.get("value", "")
        p_c += int(alive)
        f_c += int(not alive)
        steps.append(make_step_rec(len(steps) + 1, "post_alive", "QR:STILL_ALIVE_OK", "", "contains", "STILL_ALIVE_OK", ra.get("ok", False), ra.get("value", "").rstrip("\r\n"), alive, "" if alive else "脏数据后读码异常", (time.perf_counter() - t0) * 1000, ra.get("tx_hex", ""), ra.get("rx_hex", ""), "存活校验"))
        after = client.snapshot_params()
        diff = compute_diff(before, after)
        total = len(steps)
        summary = {"total": total, "passed": p_c, "failed": f_c, "pass_rate": round(p_c / total * 100, 1) if total else 0.0, "overall_passed": f_c == 0, "duration_ms": round((time.perf_counter() - t_all) * 1000, 1)}
        html = render_generic_report(run_id, f"04 异常与脏数据 Fuzz — {pname}", identity, summary, steps, diff)

    elif ptype == "06_kpi":
        cats_allow = set(cfg.get("categories") or [])
        manifest_samples = [s for s in DEFAULT_SAMPLE_MANIFEST if (not cats_allow or s["category"] in cats_allow)]
        results = []
        for idx, sp in enumerate(manifest_samples, 1):
            r = client.exec_action("trigger", f"{sp['category']}|{sp['expect']}|{sp['name']}")
            got = (r.get("value") or "").strip()
            st = "OK" if got == sp["expect"] else ("NR" if got in ("", "NR") else "MISREAD")
            ms = float(r.get("duration_ms", 0))
            results.append({"name": sp["name"], "category": sp["category"], "expect": sp["expect"], "actual": got, "status": st, "ms": ms})
            steps.append(make_step_rec(idx, "kpi_sample", sp["name"], sp["category"], "eq", sp["expect"], st == "OK", got, st == "OK", "" if st == "OK" else f"状态={st}", ms))
        metrics = _calc_metrics(results)
        base_name = (cfg.get("baseline") or "").strip()
        base_data = None
        regressed, improved = [], []
        if base_name:
            bp = BASELINES_DIR / (base_name if base_name.endswith(".json") else f"{base_name}.json")
            if bp.is_file():
                base_data = json.loads(bp.read_text(encoding="utf-8"))
                bmap = {x["name"]: x for x in base_data.get("samples", [])}
                for cur in results:
                    prev = bmap.get(cur["name"])
                    if not prev:
                        continue
                    if prev["status"] == "OK" and cur["status"] != "OK":
                        regressed.append({**cur, "base_status": prev["status"], "base_ms": prev["ms"]})
                    elif prev["status"] != "OK" and cur["status"] == "OK":
                        improved.append({**cur, "base_status": prev["status"], "base_ms": prev["ms"]})
        save_base = (cfg.get("save_baseline") or "").strip()
        if save_base:
            BASELINES_DIR.mkdir(parents=True, exist_ok=True)
            (BASELINES_DIR / (save_base if save_base.endswith(".json") else f"{save_base}.json")).write_text(
                json.dumps({"name": save_base, "fw_version": identity.get("fw_version", ""), "created_at": time.strftime("%Y-%m-%d %H:%M:%S"), "metrics": metrics, "samples": results}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        max_drop = float(cfg.get("max_rate_drop_pct", 3.0))
        forbid_mis = bool(cfg.get("forbid_misread", True))
        b_rate = base_data["metrics"]["decode_rate"] if base_data else None
        delta = round(metrics["decode_rate"] - b_rate, 1) if b_rate is not None else None
        failed_flag = (delta is not None and delta < -max_drop) or (forbid_mis and metrics["misread"] > 0)
        summary = {
            "total": metrics["total"], "passed": metrics["ok"], "failed": metrics["total"] - metrics["ok"],
            "decode_rate": metrics["decode_rate"], "misread_rate": metrics["misread_rate"],
            "p50_ms": metrics["p50_ms"], "p95_ms": metrics["p95_ms"], "max_ms": metrics["max_ms"],
            "baseline": base_name if base_data else "", "baseline_decode_rate": b_rate, "decode_rate_delta": delta,
            "regressed_count": len(regressed), "improved_count": len(improved), "overall_passed": not failed_flag,
            "duration_ms": round((time.perf_counter() - t_all) * 1000, 1),
        }
        extra = {"metrics": metrics, "baseline_metrics": base_data["metrics"] if base_data else None, "baseline_name": base_name if base_data else "", "regressed_samples": regressed, "improved_samples": improved, "samples": results}
        html = render_kpi_report(run_id, identity, summary, extra)

    elif ptype == "07_matrix":
        p_c = f_c = 0
        for grp in cfg.get("scenarios", []):
            gs, gp, gf = execute_steps(client, grp.get("steps", []), iface_items=iface_items)
            for s in gs:
                s["step_no"] = len(steps) + 1
                s["note"] = f"[{grp.get('name','')}] {s['note']}".strip()
                steps.append(s)
            p_c += gp
            f_c += gf
        after = client.snapshot_params()
        diff = compute_diff(before, after)
        total = len(steps)
        summary = {"total": total, "passed": p_c, "failed": f_c, "pass_rate": round(p_c / total * 100, 1) if total else 0.0, "overall_passed": f_c == 0, "duration_ms": round((time.perf_counter() - t_all) * 1000, 1)}
        html = render_generic_report(run_id, f"07 边界值与耦合矩阵 — {pname}", identity, summary, steps, diff)

    # 同步保存本次使用的接口定义快照
    (run_dir / "interface_snapshot.json").write_text(json.dumps(iface_doc, ensure_ascii=False, indent=2), encoding="utf-8")

    return write_bundle(
        run_id, run_dir, ptype, cmdline, identity,
        client.host, client.port, is_mock, before, after,
        steps, client.async_logs, summary,
        extra_data=extra, html_report=html,
        profile_snapshot=profile, interface_version=if_name,
    )


def execute_profile(
    profile_id: str,
    mode_override: str = "",
    ip_override: str = "",
    port_override: int | None = None,
    mock_bugs: list[str] | None = None,
    tag: str = "",
    cmdline: str = "",
) -> dict[str, Any]:
    prof = profiles.get_profile(profile_id)
    tgt = prof.get("target", {}) or {}
    mode = mode_override or tgt.get("mode", "mock")
    ip = ip_override or tgt.get("ip", "192.168.124.88")
    port = int(port_override or tgt.get("port", 18066))
    cmd = cmdline or f"scptest profile run {profile_id} {'--mock' if mode=='mock' else f'--ip {ip} --port {port}'} --json"

    if mode == "mock":
        with temporary_mock(bugs=set(mock_bugs or [])) as (h, p, _st):
            with SCPClient(h, p, timeout=4.0) as client:
                return _run_with_client(client, prof, True, cmd, tag=tag)
    else:
        with SCPClient(ip, port, timeout=4.0) as client:
            return _run_with_client(client, prof, False, cmd, tag=tag)
