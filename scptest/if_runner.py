# -*- coding: utf-8 -*-
"""
模块 01 接口测试执行器 & 按分类报告生成器
严格按配置集里的策略执行：
  - read       : 只读校验（读通 / 非空）
  - read_write : 读原值 → 写测试值 → 回读校验 → 自动恢复原值 → 回读确认还原
  - skip       : 不发送指令，记录 SKIP 与备注原因
产物：runs/<ts>_01_if_<cfg>/
  - manifest.json / summary.json / results.json / if_config_snapshot.yaml / report.html
"""
from __future__ import annotations

import html
import io
import json
import platform
import re
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from . import frame_codec, if_config
from .mock_device import temporary_mock
from .protocol import ROOT_DIR, SCPClient

IF_RUNS_DIR = ROOT_DIR / "runs"


def _render_html(rec: dict[str, Any]) -> str:
    m = rec["manifest"]
    s = rec["summary"]
    cat_blocks = []
    for cs in rec["categories"]:
        cls = "pass" if cs["failed"] == 0 else "fail"
        open_attr = "open" if cs["failed"] > 0 else ""
        rows = []
        for it in cs["items"]:
            st = it["status"]
            bcls = "pass" if st == "PASS" else ("fail" if st == "FAIL" else "skip")
            rows.append(
                f"<tr><td class='mono'>{html.escape(it['alias'])}</td>"
                f"<td>{html.escape(if_config.STRATEGY_LABELS.get(it['strategy'], it['strategy']))}</td>"
                f"<td class='mono'>{html.escape(str(it.get('orig_val',''))[:40])}</td>"
                f"<td class='mono'>{html.escape(str(it.get('test_val',''))[:40])}</td>"
                f"<td class='mono'>{html.escape(str(it.get('readback_val',''))[:40])}</td>"
                f"<td>{html.escape(it.get('restore_status','-'))}</td>"
                f"<td class='mono'>{it['duration_ms']}ms</td>"
                f"<td><span class='{bcls}'>{st}</span></td>"
                f"<td style='color:#b91c1c'>{html.escape(it.get('error',''))}</td></tr>"
            )
        cat_blocks.append(
            f"<details {open_attr} class='card'><summary><strong>{html.escape(cs['category'])}</strong> "
            f"&nbsp; 总数 {cs['total']} · 通过 {cs['passed']} · 失败 {cs['failed']} · 跳过 {cs['skipped']} · 通过率 {cs['pass_rate']}% "
            f"<span class='{cls}' style='float:right'>{ 'PASS' if cs['failed']==0 else 'FAIL' }</span></summary>"
            f"<table><thead><tr><th>别名</th><th>策略</th><th>原值</th><th>测试值</th><th>回读值</th><th>还原</th><th>耗时</th><th>结果</th><th>说明</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table></details>"
        )

    return f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><title>接口测试报告 {html.escape(rec['run_id'])}</title>
<style>
body{{font-family:system-ui,-apple-system,"Microsoft YaHei",sans-serif;background:#f5f6f8;color:#0f172a;margin:0;padding:24px;font-size:13px}}
.wrap{{max-width:1280px;margin:0 auto}}
.card{{background:#fff;border:1px solid #e5e7eb;border-radius:10px;padding:14px 18px;margin-bottom:12px}}
summary{{cursor:pointer;font-size:14px;padding:2px 0}}
table{{width:100%;border-collapse:collapse;margin-top:10px;font-size:12px}}
th,td{{border-bottom:1px solid #e5e7eb;padding:6px 8px;text-align:left}}
th{{background:#f8fafc;color:#475569}}
.mono{{font-family:Consolas,monospace;font-size:11.5px}}
.pass{{background:#dcfce7;color:#15803d;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600}}
.fail{{background:#fee2e2;color:#b91c1c;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600}}
.skip{{background:#f1f5f9;color:#64748b;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600}}
</style></head><body><div class="wrap">
<div class="card"><h1 style="margin:0 0 6px;font-size:19px">01 接口测试报告（按分类汇总）</h1>
<div style="color:#475569">配置集：<b>{html.escape(m['config_name'])}</b> · 设备：{html.escape(m['model'])} / <code>{html.escape(m['fw_version'])}</code> · 设备号：<code>{html.escape(m['device_id'])}</code> · 总数 {s['total']} · 通过 {s['passed']} · 失败 {s['failed']} · 跳过 {s['skipped']} · 通过率 <b>{s['pass_rate']}%</b> · 耗时 {s['duration_ms']}ms</div></div>
{''.join(cat_blocks)}</div></body></html>"""


def _execute_on_client(
    client: SCPClient,
    cfg: dict[str, Any],
    selected_categories: list[str] | None,
    is_mock: bool,
    cmdline: str,
) -> dict[str, Any]:
    IF_RUNS_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_cfg = re.sub(r"[^0-9A-Za-z_\-\u4e00-\u9fa5]+", "_", cfg["name"]).strip("_")
    run_id = f"{ts}_01_if_{safe_cfg}"
    rdir = IF_RUNS_DIR / run_id
    suf = 2
    while rdir.exists():
        rdir = IF_RUNS_DIR / f"{run_id}_{suf}"
        suf += 1
    rdir.mkdir(parents=True, exist_ok=True)
    run_id = rdir.name

    t_all = time.perf_counter()
    identity = client.read_identity()
    allow_set = set(selected_categories) if selected_categories else None

    cat_map: dict[str, list[dict[str, Any]]] = {}
    cat_order: list[str] = []
    tot_pass = tot_fail = tot_skip = 0

    for it in cfg.get("items", []):
        if not it.get("enabled", True):
            continue
        cat = it.get("category") or "未分类"
        if allow_set is not None and cat not in allow_set:
            continue
        if cat not in cat_map:
            cat_map[cat] = []
            cat_order.append(cat)

        comp, attr = it["component"], it["attr"]
        strategy = it.get("strategy", "read")
        test_val = str(it.get("test_value", ""))
        expect = it.get("expect", "ok")
        log_start = len(client.async_logs)
        t0 = time.perf_counter()

        rec_item: dict[str, Any] = {
            "alias": it.get("alias", f"{comp}.{attr}"),
            "component": comp,
            "attr": attr,
            "category": cat,
            "strategy": strategy,
            "expect": expect,
            "orig_val": "",
            "test_val": test_val if strategy == "read_write" else "",
            "readback_val": "",
            "restore_status": "-",
            "status": "PASS",
            "error": "",
            "tx_hex": "",
            "rx_hex": "",
            "packets": [],
            "logs": [],
            "duration_ms": 0.0,
        }

        def _push_pkt(label: str, res: dict[str, Any]) -> None:
            txh = res.get("tx_hex", "")
            rxh = res.get("rx_hex", "")
            if txh or rxh:
                rec_item["packets"].append({
                    "label": label,
                    "tx_hex": txh,
                    "rx_hex": rxh,
                    "tx": frame_codec.decode_frame_hex(txh),
                    "rx": frame_codec.decode_frame_hex(rxh),
                })

        try:
            if strategy == "skip":
                rec_item["status"] = "SKIP"
                rec_item["error"] = it.get("note") or "配置为跳过"
                tot_skip += 1
            elif strategy == "read":
                r = client.get_attr(comp, attr)
                rec_item["tx_hex"] = r.get("tx_hex", "")
                rec_item["rx_hex"] = r.get("rx_hex", "")
                _push_pkt("读取", r)
                if not r.get("ok"):
                    rec_item["status"] = "FAIL"
                    rec_item["error"] = r.get("error") or "读取失败"
                else:
                    val = r.get("value", "")
                    rec_item["orig_val"] = val
                    rec_item["readback_val"] = val
                    if expect == "not_empty" and not str(val).strip():
                        rec_item["status"] = "FAIL"
                        rec_item["error"] = "期望非空，实际为空"
                tot_pass += int(rec_item["status"] == "PASS")
                tot_fail += int(rec_item["status"] == "FAIL")
            elif strategy == "read_write":
                r0 = client.get_attr(comp, attr)
                _push_pkt("1. 读原值", r0)
                if not r0.get("ok"):
                    rec_item["status"] = "FAIL"
                    rec_item["error"] = f"读原值失败: {r0.get('error')}"
                    rec_item["tx_hex"], rec_item["rx_hex"] = r0.get("tx_hex", ""), r0.get("rx_hex", "")
                else:
                    orig = r0.get("value", "")
                    rec_item["orig_val"] = orig
                    rw = client.set_attr(comp, attr, test_val)
                    _push_pkt("2. 写入测试值", rw)
                    rec_item["tx_hex"], rec_item["rx_hex"] = rw.get("tx_hex", ""), rw.get("rx_hex", "")
                    if not rw.get("ok"):
                        rec_item["status"] = "FAIL"
                        rec_item["error"] = f"写入失败: {rw.get('error')}"
                    else:
                        rb = client.get_attr(comp, attr)
                        _push_pkt("3. 回读校验", rb)
                        got = rb.get("value", "") if rb.get("ok") else ""
                        rec_item["readback_val"] = got
                        if not rb.get("ok"):
                            rec_item["status"] = "FAIL"
                            rec_item["error"] = f"回读失败: {rb.get('error')}"
                        elif expect == "not_empty" and not str(got).strip():
                            rec_item["status"] = "FAIL"
                            rec_item["error"] = "回读为空"
                        elif got.strip() != test_val.strip():
                            rec_item["status"] = "FAIL"
                            rec_item["error"] = f"回读不一致: 期望 '{test_val}' 实际 '{got}'"
                        # 自动恢复原值（已确认决策）
                        rr = client.set_attr(comp, attr, orig)
                        _push_pkt("4. 恢复原值", rr)
                        rr_check = client.get_attr(comp, attr)
                        _push_pkt("5. 确认还原", rr_check)
                        if rr.get("ok") and rr_check.get("ok") and rr_check.get("value", "").strip() == orig.strip():
                            rec_item["restore_status"] = "已还原"
                        else:
                            rec_item["restore_status"] = "还原失败"
                            rec_item["status"] = "FAIL"
                            rec_item["error"] = (rec_item["error"] + "；" if rec_item["error"] else "") + "未能恢复原值"
                tot_pass += int(rec_item["status"] == "PASS")
                tot_fail += int(rec_item["status"] == "FAIL")
        except Exception as e:
            rec_item["status"] = "FAIL"
            rec_item["error"] = f"异常: {e}"
            tot_fail += 1

        rec_item["duration_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        if len(client.async_logs) > log_start:
            rec_item["logs"] = client.async_logs[log_start:]
        cat_map[cat].append(rec_item)

    categories_summary = []
    for cat in cat_order:
        items = cat_map[cat]
        p = sum(1 for x in items if x["status"] == "PASS")
        f = sum(1 for x in items if x["status"] == "FAIL")
        sk = sum(1 for x in items if x["status"] == "SKIP")
        tested = p + f
        categories_summary.append({
            "category": cat,
            "total": len(items),
            "passed": p,
            "failed": f,
            "skipped": sk,
            "pass_rate": round(p / tested * 100, 1) if tested else 100.0,
            "items": items,
        })

    tested_all = tot_pass + tot_fail
    total_all = tot_pass + tot_fail + tot_skip
    summary = {
        "total": total_all,
        "passed": tot_pass,
        "failed": tot_fail,
        "skipped": tot_skip,
        "pass_rate": round(tot_pass / tested_all * 100, 1) if tested_all else 100.0,
        "overall_passed": tot_fail == 0,
        "duration_ms": round((time.perf_counter() - t_all) * 1000, 1),
    }
    manifest = {
        "run_id": run_id,
        "kind": "01_if",
        "config_name": cfg["name"],
        "selected_categories": selected_categories or [],
        "finished_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "host": client.host,
        "port": client.port,
        "is_mock": is_mock,
        "os": platform.platform(),
        "command": cmdline,
        **identity,
    }
    rec = {
        "run_id": run_id,
        "manifest": manifest,
        "summary": summary,
        "categories": categories_summary,
    }

    (rdir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    (rdir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    (rdir / "results.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    (rdir / "if_config_snapshot.yaml").write_text(yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False), encoding="utf-8")
    (rdir / "report.html").write_text(_render_html(rec), encoding="utf-8")
    return rec


def run_if_test(
    config_name: str,
    categories: list[str] | None = None,
    mode: str = "mock",
    ip: str = "192.168.124.88",
    port: int = 18066,
    source_ip: str = "",
    cmdline: str = "",
) -> dict[str, Any]:
    cfg = if_config.load_config(config_name)
    cmd = cmdline or f"scptest if test {config_name} {'--mock' if mode=='mock' else f'--ip {ip} --port {port}'} --json"
    if mode == "mock":
        with temporary_mock() as (h, p, _st):
            with SCPClient(h, p, timeout=4.0) as client:
                return _execute_on_client(client, cfg, categories, True, cmd)
    with SCPClient(ip, port, timeout=4.0, source_ip=source_ip) as client:
        return _execute_on_client(client, cfg, categories, False, cmd)


def list_if_reports() -> list[dict[str, Any]]:
    if not IF_RUNS_DIR.is_dir():
        return []
    out = []
    for d in sorted(IF_RUNS_DIR.iterdir(), reverse=True):
        if not (d / "results.json").is_file():
            continue
        try:
            m = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
            s = json.loads((d / "summary.json").read_text(encoding="utf-8"))
            out.append({
                "run_id": d.name,
                "config_name": m.get("config_name", ""),
                "fw_version": m.get("fw_version", ""),
                "is_mock": m.get("is_mock", False),
                "host": m.get("host", ""),
                "finished_at": m.get("finished_at", ""),
                "summary": s,
            })
        except Exception:
            pass
    return out


def load_if_report(run_id: str) -> dict[str, Any] | None:
    p = IF_RUNS_DIR / run_id / "results.json"
    if not p.is_file() or p.resolve().parent.parent != IF_RUNS_DIR.resolve():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def delete_if_report(run_id: str) -> bool:
    d = IF_RUNS_DIR / run_id
    if not d.is_dir() or d.resolve().parent != IF_RUNS_DIR.resolve():
        return False
    shutil.rmtree(d)
    return True


def export_report_xlsx(run_id: str) -> bytes | None:
    rec = load_if_report(run_id)
    if not rec:
        return None
    wb = Workbook()
    ws1 = wb.active
    ws1.title = "分类汇总"
    ws1.append(["分类", "总数", "通过", "失败", "跳过", "通过率(%)", "状态"])
    for c in range(1, 8):
        ws1.cell(1, c).fill = PatternFill("solid", fgColor="0F172A")
        ws1.cell(1, c).font = Font(color="FFFFFF", bold=True)
    for cs in rec["categories"]:
        ws1.append([cs["category"], cs["total"], cs["passed"], cs["failed"], cs["skipped"], cs["pass_rate"], "PASS" if cs["failed"] == 0 else "FAIL"])

    ws2 = wb.create_sheet("接口明细")
    ws2.append(["分类", "别名", "组件", "属性", "策略", "原值", "测试值", "回读值", "还原状态", "耗时(ms)", "结果", "说明"])
    for c in range(1, 13):
        ws2.cell(1, c).fill = PatternFill("solid", fgColor="0F766E")
        ws2.cell(1, c).font = Font(color="FFFFFF", bold=True)
    for cs in rec["categories"]:
        for it in cs["items"]:
            ws2.append([
                it["category"], it["alias"], it["component"], it["attr"],
                if_config.STRATEGY_LABELS.get(it["strategy"], it["strategy"]),
                it.get("orig_val", ""), it.get("test_val", ""), it.get("readback_val", ""),
                it.get("restore_status", "-"), it["duration_ms"], it["status"], it.get("error", ""),
            ])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
