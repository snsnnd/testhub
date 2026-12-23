# -*- coding: utf-8 -*-
"""
流程执行引擎（支持节点连线图 Graph：循环 / 条件分支 / 变量 {{var}} / 快照对比 / 自动还原 / 遥测）
- 参数解析复用选定的接口配置集（interfaces/configs/<cfg>.yaml）
- 每一帧 TX/RX 都通过 frame_codec 做人话拆分
- 产物落盘 runs/<ts>_flow_<id>/：
  manifest.json / summary.json / flow_results.json / flow_snapshot.yaml / config_diff.json / report.html
"""
from __future__ import annotations

import html
import json
import platform
import re
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from . import flow_store, frame_codec, if_config
from .mock_device import temporary_mock
from .protocol import ROOT_DIR, SCPClient, resolve_param
from .repro import compute_diff, eval_expect

RUNS_DIR = ROOT_DIR / "runs"
_VAR_RE = re.compile(r"\{\{\s*([A-Za-z0-9_.\u4e00-\u9fa5]+)\s*\}\}")
MAX_EXEC_STEPS = 400
MAX_LOOP_COUNT = 200


def _interp(text: str, vars_map: dict[str, str]) -> str:
    if not text or "{{" not in text:
        return text
    return _VAR_RE.sub(lambda m: str(vars_map.get(m.group(1), m.group(0))), text)


def _render_html(rec: dict[str, Any]) -> str:
    m, s = rec["manifest"], rec["summary"]
    rows = []
    for st in rec["steps"]:
        b = "pass" if st["passed"] else "fail"
        br = f"<span class='tag'>{html.escape(st['branch'])}</span> " if st.get("branch") else ""
        rows.append(
            f"<tr><td class='mono'>{st['step_no']}</td>"
            f"<td>{br}<b>{html.escape(st['label'])}</b><div class='muted mono'>{html.escape(st.get('node_id',''))} · {html.escape(st['action'])}</div></td>"
            f"<td class='mono'>{html.escape(st['target'] or '—')}</td>"
            f"<td class='mono'>{html.escape(str(st['value'] or '—'))}</td>"
            f"<td class='mono'>{html.escape(str(st['actual'])[:90])}</td>"
            f"<td>{html.escape(st['expect_op'])} {html.escape(str(st['expect_val']))}</td>"
            f"<td><span class='{b}'>{'PASS' if st['passed'] else 'FAIL'}</span></td>"
            f"<td class='mono'>{st['duration_ms']}ms</td>"
            f"<td style='color:#b91c1c'>{html.escape(st['error'])}</td></tr>"
        )
    diff_rows = "".join(
        f"<tr><td class='mono'>{html.escape(d['alias'])}</td><td>{html.escape(str(d['before']))}</td><td>{html.escape(str(d['after']))}</td></tr>"
        for d in rec.get("config_diff", [])
    ) or "<tr><td colspan='3' class='muted'>运行前后参数一致</td></tr>"
    return f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><title>流程报告 {html.escape(rec['run_id'])}</title>
<style>
body{{font-family:system-ui,-apple-system,"Microsoft YaHei",sans-serif;background:#f6f7f9;color:#0f172a;margin:0;padding:24px;font-size:13px}}
.wrap{{max-width:1240px;margin:0 auto}} .card{{background:#fff;border:1px solid #eaedf1;border-radius:10px;padding:18px 20px;margin-bottom:14px}}
table{{width:100%;border-collapse:collapse;font-size:12.5px}} th,td{{border-bottom:1px solid #eaedf1;padding:9px 10px;text-align:left}}
th{{color:#64748b;font-weight:500;font-size:11.5px}} .mono{{font-family:Consolas,monospace;font-size:12px}} .muted{{color:#8a94a6;font-size:11.5px}}
.pass{{background:#ecfdf5;color:#047857;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600}}
.fail{{background:#fef2f2;color:#b91c1c;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600}}
.tag{{background:#f1f5f9;color:#475569;padding:1px 6px;border-radius:4px;font-size:11px}}
</style></head><body><div class="wrap">
<div class="card"><h1 style="margin:0 0 6px;font-size:18px">{html.escape(m['flow_name'])} <span class="{'pass' if s['overall_passed'] else 'fail'}">{'PASS' if s['overall_passed'] else 'FAIL'}</span></h1>
<div class="muted">接口配置集：{html.escape(m['interface_config'])} · {html.escape(m['model'])} / {html.escape(m['fw_version'])} · 通过 {s['passed']}/{s['total']} ({s['pass_rate']}%) · {s['duration_ms']}ms</div></div>
<div class="card"><table><thead><tr><th>#</th><th>节点</th><th>目标</th><th>输入</th><th>实际</th><th>期望</th><th>结果</th><th>耗时</th><th>说明</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div>
<div class="card"><h3 style="margin:0 0 8px;font-size:14px">参数变更 Diff</h3><table><thead><tr><th>别名</th><th>运行前</th><th>运行后</th></tr></thead><tbody>{diff_rows}</tbody></table></div>
</div></body></html>"""


def _execute(
    client: SCPClient,
    flow: dict[str, Any],
    is_mock: bool,
    cmdline: str,
) -> dict[str, Any]:
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    fid = flow.get("id", "flow")
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_id = re.sub(r"[^0-9A-Za-z_\-\u4e00-\u9fa5]+", "_", fid).strip("_")
    rdir = RUNS_DIR / f"{ts}_flow_{safe_id}"
    suf = 2
    while rdir.exists():
        rdir = RUNS_DIR / f"{ts}_flow_{safe_id}_{suf}"
        suf += 1
    rdir.mkdir(parents=True, exist_ok=True)
    run_id = rdir.name

    if_name = flow.get("interface_config") or ""
    iface_items: list[dict[str, Any]] | None = None
    if if_name:
        try:
            iface_items = if_config.load_config(if_name).get("items", [])
        except Exception:
            iface_items = None

    nodes: list[dict[str, Any]] = flow.get("nodes") or []
    edges: list[dict[str, str]] = flow.get("edges") or []
    node_map = {n["id"]: n for n in nodes}
    out_edges: dict[str, dict[str, list[str]]] = {}
    in_deg: dict[str, int] = {n["id"]: 0 for n in nodes}
    for e in edges:
        fr, to, port = e.get("from", ""), e.get("to", ""), e.get("port") or "out"
        if fr in node_map and to in node_map:
            out_edges.setdefault(fr, {}).setdefault(port, []).append(to)
            in_deg[to] = in_deg.get(to, 0) + 1

    # 确定入口节点：所有入度为 0 的节点，按 x 坐标排序；无则取第一个节点
    roots = sorted([nid for nid, deg in in_deg.items() if deg == 0], key=lambda nid: (node_map[nid].get("x", 0), node_map[nid].get("y", 0)))
    if not roots and nodes:
        roots = [nodes[0]["id"]]

    t_all = time.perf_counter()
    identity = client.read_identity()
    before = client.snapshot_params()

    vars_map: dict[str, str] = {"last": ""}
    orig_params: dict[tuple[str, str], str] = {}
    snapshots: dict[str, dict[str, str]] = {}
    steps_out: list[dict[str, Any]] = []
    node_status: dict[str, dict[str, Any]] = {}
    state = {"passed": 0, "failed": 0, "stop": False, "last_ok": True, "truncated": False}

    def _rec_node_status(nid: str, passed: bool, actual: str, dur: float) -> None:
        st = node_status.setdefault(nid, {"count": 0, "passed_count": 0, "failed_count": 0, "passed": True, "last_actual": "", "total_ms": 0.0})
        st["count"] += 1
        if passed:
            st["passed_count"] += 1
        else:
            st["failed_count"] += 1
            st["passed"] = False
        st["last_actual"] = str(actual)[:80]
        st["total_ms"] = round(st["total_ms"] + dur, 2)

    def _run_node(nid: str, branch: str = "", depth: int = 0) -> None:
        if state["stop"] or depth > 30:
            return
        if len(steps_out) >= MAX_EXEC_STEPS:
            state["truncated"] = True
            state["stop"] = True
            return
        node = node_map.get(nid)
        if not node:
            return

        action = str(node.get("action", "")).strip()
        atom = flow_store.ATOM_MAP.get(action, {"label": action, "group": "未知", "lane": "control"})
        p = node.get("params") or {}
        raw_target = str(p.get("target", "") or "")
        raw_val = str(p.get("value", "") if p.get("value") is not None else "")
        op = str(p.get("expect_op", "ok") or "ok")
        raw_exp = str(p.get("expect_val", "") if p.get("expect_val") is not None else "")
        var_name = str(p.get("var", "") or "").strip()
        on_fail = str(p.get("on_fail", "continue") or "continue")
        note = _interp(str(p.get("note", "") or ""), vars_map)

        target = _interp(raw_target, vars_map)
        val = _interp(raw_val, vars_map)
        exp = _interp(raw_exp, vars_map)

        log_start = len(client.async_logs)
        t0 = time.perf_counter()
        ok = False
        actual = ""
        packets: list[dict[str, Any]] = []
        image_url = ""

        def _cap(lbl: str, r: dict[str, Any]) -> None:
            txh, rxh = r.get("tx_hex", ""), r.get("rx_hex", "")
            if txh or rxh:
                packets.append({
                    "label": lbl,
                    "tx_hex": txh, "rx_hex": rxh,
                    "tx": frame_codec.decode_frame_hex(txh),
                    "rx": frame_codec.decode_frame_hex(rxh),
                })

        # ---- 流程控制节点：loop ----
        if action == "loop":
            try:
                cnt = max(0, min(int(float(val or "1")), MAX_LOOP_COUNT))
            except ValueError:
                cnt = 1
            lv = var_name or "i"
            dur = round((time.perf_counter() - t0) * 1000, 2)
            steps_out.append({
                "step_no": len(steps_out) + 1, "node_id": nid, "action": action,
                "label": atom["label"], "lane": atom.get("lane", "control"), "branch": branch,
                "target": f"{lv} = 1..{cnt}", "value": str(cnt), "expect_op": "ok", "expect_val": "",
                "ok": True, "actual": f"循环 {cnt} 次", "passed": True, "error": "", "note": note,
                "duration_ms": dur, "packets": [], "logs": [],
            })
            state["passed"] += 1
            _rec_node_status(nid, True, f"×{cnt}", dur)
            body_targets = out_edges.get(nid, {}).get("body", [])
            for i in range(1, cnt + 1):
                if state["stop"]:
                    break
                vars_map[lv] = str(i)
                b_tag = f"{lv}={i}/{cnt}"
                for bt in body_targets:
                    _run_node(bt, branch=b_tag, depth=depth + 1)
            for dt in out_edges.get(nid, {}).get("done", []):
                _run_node(dt, branch=branch, depth=depth + 1)
            return

        # ---- 流程控制节点：condition ----
        if action == "condition":
            left = target if raw_target != "" else vars_map.get("last", "")
            cond_ok, cond_err = eval_expect(op, exp, state["last_ok"], left)
            next_port = "true" if cond_ok else "false"
            dur = round((time.perf_counter() - t0) * 1000, 2)
            steps_out.append({
                "step_no": len(steps_out) + 1, "node_id": nid, "action": action,
                "label": atom["label"], "lane": atom.get("lane", "control"), "branch": branch,
                "target": left, "value": "", "expect_op": op, "expect_val": exp,
                "ok": True, "actual": f"→ {'满足' if cond_ok else '不满足'}" + (f" ({cond_err})" if not cond_ok and cond_err else ""),
                "passed": True, "error": "", "note": note,
                "duration_ms": dur, "packets": [], "logs": [],
            })
            state["passed"] += 1
            _rec_node_status(nid, True, "满足" if cond_ok else "不满足", dur)
            for nt in out_edges.get(nid, {}).get(next_port, []):
                _run_node(nt, branch=f"→ {'满足' if cond_ok else '不满足'}", depth=depth + 1)
            return

        # ---- 普通执行节点 ----
        try:
            if action == "connect_check":
                r1 = client.get_attr("C语言脚本组件-1", "设备号")
                r2 = client.get_attr("C语言脚本组件-1", "当前固件版本号")
                _cap("读设备号", r1)
                _cap("读固件版本", r2)
                ok = r1["ok"] and r2["ok"]
                actual = f"{r2.get('value')} · {r1.get('value')}"
            elif action == "get_param":
                comp, attr = resolve_param(target, iface_items)
                r = client.get_attr(comp, attr)
                _cap("读取参数", r)
                ok = r["ok"]
                actual = r.get("value", "") if ok else r.get("error", "")
            elif action == "set_param":
                comp, attr = resolve_param(target, iface_items)
                if (comp, attr) not in orig_params:
                    pre = client.get_attr(comp, attr)
                    if pre["ok"]:
                        orig_params[(comp, attr)] = str(pre.get("value", ""))
                r = client.set_attr(comp, attr, val)
                _cap("写入参数", r)
                ok = r["ok"]
                actual = r.get("value", "") if ok else r.get("error", "")
            elif action == "save_var":
                vname = var_name or "v"
                vars_map[vname] = val
                ok, actual = True, f"{vname} = {val}"
            elif action == "snapshot":
                sname = target or "base"
                snapshots[sname] = client.snapshot_params()
                ok, actual = True, f"已保存快照 {sname} ({len(snapshots[sname])} 项)"
            elif action == "diff_check":
                sname = target or "base"
                if sname not in snapshots:
                    ok, actual = False, f"快照不存在: {sname}"
                else:
                    cur = client.snapshot_params()
                    volatile = ("读码成功输出信息", "解码结果长度")
                    diffs = [
                        d for d in compute_diff(snapshots[sname], cur)
                        if not any(v in d["alias"] for v in volatile)
                    ]
                    exp_cnt = int(val) if val.isdigit() else 0
                    ok = len(diffs) == exp_cnt
                    actual = f"配置差异 {len(diffs)} 项" + ("" if not diffs else ": " + ", ".join(d["alias"] for d in diffs[:4]))
            elif action == "restore_all":
                restored, fail_items = 0, []
                for (comp, attr), orig_v in list(orig_params.items()):
                    r = client.set_attr(comp, attr, orig_v)
                    _cap(f"还原 {attr}", r)
                    if r["ok"]:
                        restored += 1
                    else:
                        fail_items.append(attr)
                orig_params.clear()
                ok = not fail_items
                actual = f"已还原 {restored} 项" if ok else f"还原失败: {', '.join(fail_items)}"
            elif action == "trigger_decode":
                if is_mock:
                    r = client.exec_action("trigger", target)
                    _cap("触发读码", r)
                    ok = r["ok"]
                    actual = r.get("value", "").rstrip("\r\n")
                else:
                    # 真机：优先走 TCP 数据通道 (默认 30002) 发送触发命令 (默认 16540D)，拿到真实输出字节
                    import socket as _sock
                    data_port = 30002
                    trig_hex = "16540D"
                    try:
                        rp = client.get_attr(*resolve_param("s10.服务端口号", iface_items))
                        if rp["ok"] and str(rp.get("value", "")).isdigit():
                            data_port = int(rp["value"])
                    except Exception:
                        pass
                    try:
                        rc = client.get_attr(*resolve_param("s8.触发读码命令", iface_items))
                        if rc["ok"] and re.fullmatch(r"[0-9A-Fa-f]+", str(rc.get("value", ""))):
                            trig_hex = str(rc["value"])
                    except Exception:
                        pass
                    try:
                        src = (client.source_ip, 0) if client.source_ip else None
                        tx_b = bytes.fromhex(trig_hex)
                        ds = _sock.create_connection((client.host, data_port), timeout=3.0, source_address=src)
                        ds.settimeout(2.2)
                        ds.sendall(tx_b)
                        chunks = []
                        try:
                            while True:
                                ch = ds.recv(4096)
                                if not ch:
                                    break
                                chunks.append(ch)
                                if ch.endswith(b"\r") or len(chunks) >= 6:
                                    break
                        except _sock.timeout:
                            pass
                        ds.close()
                        raw_b = b"".join(chunks)
                        actual = raw_b.decode("gb18030", errors="replace").rstrip("\r\n")
                        ok = len(raw_b) > 0
                        packets.append({
                            "label": f"TCP {data_port} 触发读码",
                            "tx_hex": tx_b.hex(),
                            "rx_hex": raw_b.hex(),
                            "tx": {"summary": f"发送触发命令 {trig_hex.upper()}", "fields": [{"k": "通道", "v": f"TCP {data_port}"}, {"k": "命令", "v": trig_hex.upper()}]},
                            "rx": {"summary": actual or "(空)", "fields": [{"k": "通道", "v": f"TCP {data_port}"}, {"k": "字节数", "v": f"{len(raw_b)} B"}, {"k": "内容", "v": actual or "(空)"}]},
                        })
                    except Exception:
                        r = client.set_attr("C语言脚本组件-1", "命令触发读码", "true")
                        _cap("18066 触发读码", r)
                        ok = r["ok"]
                        ro = client.get_attr(*resolve_param("s6.读码成功输出信息", iface_items))
                        _cap("回读结果", ro)
                        actual = ro.get("value", "").rstrip("\r\n")
            elif action == "capture_image":
                insp = target or "图像检测器-4"
                fname = f"step_{len(steps_out) + 1}_frame.png"
                img_path = rdir / fname
                if is_mock:
                    from .protocol import write_png
                    # 生成简洁的 160x100 模拟灰度图
                    w, h = 160, 100
                    buf = bytearray(w * h)
                    for yy in range(h):
                        for xx in range(w):
                            buf[yy * w + xx] = 235 if (xx // 16 + yy // 16) % 2 == 0 else 190
                    write_png(img_path, w, h, bytes(buf), bpp=1)
                    ok = True
                    actual = f"模拟图像 {w}×{h}"
                    image_url = f"/api/flow/reports/{run_id}/files/{fname}"
                else:
                    r = client.capture_image(insp, save_path=img_path)
                    ok = r["ok"]
                    if ok:
                        actual = f"{r['width']}×{r['height']} ({r['bytes']} B)"
                        image_url = f"/api/flow/reports/{run_id}/files/{fname}"
                        packets.append({
                            "label": f"抓图 {insp}",
                            "tx_hex": r.get("tx_hex", ""),
                            "rx_hex": f"<{r['rx_len']} B 原始图像数据已保存为 {fname}>",
                            "tx": frame_codec.decode_frame_hex(r.get("tx_hex", "")),
                            "rx": {"summary": actual, "fields": [{"k": "尺寸", "v": f"{r['width']}×{r['height']}"}, {"k": "位深", "v": f"{r['bpp']*8}-bit"}, {"k": "文件", "v": fname}]},
                        })
                    else:
                        actual = r.get("error", "抓图失败")
            elif action == "save_config":
                if is_mock:
                    r = client.exec_action("save", "")
                    _cap("保存配置", r)
                    ok = r["ok"]
                    actual = r.get("value", "")
                else:
                    r = client.set_attr("C语言脚本组件-1", "保存配置参数", "true")
                    _cap("保存配置", r)
                    ok = r["ok"]
                    actual = "已发送保存指令" if ok else r.get("error", "")
            elif action == "power_cycle":
                if not is_mock:
                    ok, actual = False, "真机暂未接入断电重启控制（避免发送未知命令）"
                else:
                    r = client.exec_action("power_cycle", "")
                    _cap("断电重启", r)
                    ok = r["ok"]
                    actual = r.get("value", "")
                    w_ms = int(val) if val.isdigit() else 200
                    time.sleep(min(w_ms, 5000) / 1000.0)
            elif action == "telemetry":
                if not is_mock:
                    ok, actual = False, "真机遥测需接入 SSH/设备状态接口"
                else:
                    r = client.exec_action("telemetry", "")
                    _cap("遥测采集", r)
                    ok = r["ok"]
                    actual = r.get("value", "") if ok else r.get("error", "")
            elif action == "factory_reset":
                if not is_mock:
                    ok, actual = False, "真机恢复出厂需显式确认"
                else:
                    r = client.exec_action("factory_reset", "")
                    _cap("恢复出厂", r)
                    ok = r["ok"]
                    actual = r.get("value", "")
            elif action == "check_led":
                if not is_mock:
                    ok, actual = False, "真机灯灭检查需接入 USB 摄像头"
                else:
                    r = client.exec_action("check_led", "")
                    _cap("灯灭检查", r)
                    ok = r["ok"]
                    actual = r.get("value", "")
            elif action == "check_alive":
                r = client.get_attr("C语言脚本组件-1", "设备型号")
                _cap("存活检查", r)
                ok = r["ok"]
                actual = f"在线 ({r.get('value', '')})" if ok else r.get("error", "")
            elif action == "assert_expr":
                left = target if raw_target != "" else vars_map.get("last", "")
                ok = True
                actual = left
            elif action == "sleep_ms":
                ms = int(val) if val.isdigit() else 200
                time.sleep(min(ms, 10000) / 1000.0)
                ok, actual = True, f"已等待 {ms}ms"
            else:
                ok, actual = False, f"未知动作: {action}"
        except Exception as e:
            ok, actual = False, f"异常: {e}"

        passed, err = eval_expect(op, exp, ok, actual)
        state["last_ok"] = passed
        vars_map["last"] = str(actual)
        if var_name and action not in ("save_var",):
            vars_map[var_name] = str(actual)

        dur = round((time.perf_counter() - t0) * 1000, 2)
        state["passed"] += int(passed)
        state["failed"] += int(not passed)
        _rec_node_status(nid, passed, actual, dur)
        step_logs = client.async_logs[log_start:] if len(client.async_logs) > log_start else []
        steps_out.append({
            "step_no": len(steps_out) + 1,
            "node_id": nid,
            "action": action,
            "label": atom["label"],
            "lane": atom.get("lane", "device"),
            "branch": branch,
            "target": target,
            "value": val,
            "expect_op": op,
            "expect_val": exp,
            "ok": ok,
            "actual": actual,
            "passed": passed,
            "error": err,
            "note": note,
            "duration_ms": dur,
            "packets": packets,
            "logs": step_logs,
            "image_url": image_url,
        })
        if not passed and on_fail == "stop":
            state["stop"] = True
            return

        for nt in out_edges.get(nid, {}).get("out", []):
            _run_node(nt, branch=branch, depth=depth + 1)

    for root_id in roots:
        if state["stop"]:
            break
        _run_node(root_id)

    after = client.snapshot_params()
    diff = compute_diff(before, after)
    total = len(steps_out)
    summary = {
        "total": total,
        "passed": state["passed"],
        "failed": state["failed"],
        "pass_rate": round(state["passed"] / total * 100, 1) if total else 100.0,
        "overall_passed": state["failed"] == 0 and not state["truncated"],
        "truncated": state["truncated"],
        "duration_ms": round((time.perf_counter() - t_all) * 1000, 1),
        "config_changed_count": len(diff),
    }
    manifest = {
        "run_id": run_id,
        "flow_id": fid,
        "flow_name": flow.get("name", fid),
        "interface_config": if_name,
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
        "steps": steps_out,
        "node_status": node_status,
        "vars": vars_map,
        "config_diff": diff,
        "flow_snapshot": flow,
        "device_logs": client.async_logs,
    }
    (rdir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    (rdir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    (rdir / "flow_results.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    (rdir / "flow_snapshot.yaml").write_text(yaml.safe_dump(flow, allow_unicode=True, sort_keys=False), encoding="utf-8")
    (rdir / "config_diff.json").write_text(json.dumps(diff, ensure_ascii=False, indent=2), encoding="utf-8")
    (rdir / "report.html").write_text(_render_html(rec), encoding="utf-8")
    return rec


def run_flow(
    flow_id: str,
    mode: str = "mock",
    ip: str = "192.168.124.88",
    port: int = 18066,
    source_ip: str = "",
    mock_bugs: list[str] | None = None,
    cmdline: str = "",
) -> dict[str, Any]:
    flow = flow_store.load_flow(flow_id)
    cmd = cmdline or f"scptest flow run {flow['id']} {'--mock' if mode=='mock' else f'--ip {ip} --port {port}'} --json"
    if mode == "mock":
        with temporary_mock(bugs=set(mock_bugs or [])) as (h, p, _st):
            with SCPClient(h, p, timeout=4.0) as client:
                return _execute(client, flow, True, cmd)
    with SCPClient(ip, port, timeout=4.0, source_ip=source_ip) as client:
        return _execute(client, flow, False, cmd)


def list_flow_reports() -> list[dict[str, Any]]:
    if not RUNS_DIR.is_dir():
        return []
    out = []
    for d in sorted(RUNS_DIR.iterdir(), reverse=True):
        if not (d / "flow_results.json").is_file():
            continue
        try:
            m = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
            s = json.loads((d / "summary.json").read_text(encoding="utf-8"))
            out.append({
                "run_id": d.name,
                "flow_id": m.get("flow_id", ""),
                "flow_name": m.get("flow_name", d.name),
                "fw_version": m.get("fw_version", ""),
                "finished_at": m.get("finished_at", ""),
                "is_mock": m.get("is_mock", False),
                "summary": s,
            })
        except Exception:
            pass
    return out


def load_flow_report(run_id: str) -> dict[str, Any] | None:
    p = RUNS_DIR / run_id / "flow_results.json"
    if not p.is_file() or p.resolve().parent.parent != RUNS_DIR.resolve():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def delete_flow_report(run_id: str) -> bool:
    d = RUNS_DIR / run_id
    if not d.is_dir() or d.resolve().parent != RUNS_DIR.resolve():
        return False
    shutil.rmtree(d)
    return True
