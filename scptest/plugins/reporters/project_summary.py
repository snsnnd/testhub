# -*- coding: utf-8 -*-
"""
项目级综合测试报告生成器（零依赖、可离线交互与打印/导出 PDF）。
包含：
  1. 总览与流程矩阵（KPI、分类汇总、失败与回归明细、全量流程执行矩阵 + 近 5 次走势点阵）
  2. 完整测试用例明细表（汇总全部流程最新一次执行的全部步骤/子用例，支持分类/流程/状态/关键词筛选、排序、分页、展开详情，并可一键跳转到单次详细报告）
"""
from __future__ import annotations

import csv
import datetime as _dt
import html
import io
import json
import re
import zipfile
from pathlib import Path
from typing import Any

from ...core import classify_run_status
from ...flow_store import DEFAULT_CATEGORY_ORDER

CAT_ORDER = list(DEFAULT_CATEGORY_ORDER)
_status_cls = classify_run_status


def _trend_info(history: list[dict[str, Any]]) -> tuple[str, str]:
    if not history:
        return "未执行", "none"
    cur = history[0]["cls"]
    if len(history) == 1:
        return ("首次通过", "pass") if cur == "pass" else ("首次失败", "fail")
    prev = history[1]["cls"]
    if prev != "pass" and cur == "pass":
        return "已修复", "fixed"
    if prev == "pass" and cur != "pass":
        return "新回归", "regressed"
    if cur == "pass":
        return "持续通过", "pass"
    return "持续失败", "fail"


def _clean_step_label(row: dict[str, Any]) -> str:
    lbl = str(row.get("label") or row.get("action") or f"#{row.get('step_no', '')}").strip()
    branch = str(row.get("branch") or "").strip()
    params = row.get("params") if isinstance(row.get("params"), dict) else {}
    if "{{" in lbl:
        target = params.get("target") or params.get("attr") or ""
        val = params.get("value")
        if target:
            base = f"{target} ← {val}" if val is not None else str(target)
            return f"{base} ({branch})" if branch and not branch.startswith("main") else base
        if branch and not branch.startswith("main"):
            return f"{row.get('action') or '步骤'} ({branch})"
    return f"{lbl} ({branch})" if branch and not branch.startswith("main") and branch.startswith("row#") else lbl


def _format_expected(row: dict[str, Any]) -> str:
    meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
    params = row.get("params") if isinstance(row.get("params"), dict) else {}
    if meta.get("expected") not in (None, ""):
        return str(meta["expected"])
    if params.get("expect_reject"):
        return "拒绝（保持原值）"
    if params.get("expect_no_reply"):
        return "无返回"
    if params.get("expected") not in (None, ""):
        return f"{params.get('expect_op') or 'eq'}: {params['expected']}"
    if params.get("max_ratio") is not None:
        return f"{params.get('color') or ''} ≤ {float(params['max_ratio']) * 100:.2f}%"
    return ""


def _read_flow_steps(runs_dir: Path, run_id: str) -> list[dict[str, Any]]:
    sp = runs_dir / run_id / "steps.jsonl"
    if not sp.is_file():
        return []
    out: list[dict[str, Any]] = []
    try:
        for ln in sp.read_text(encoding="utf-8", errors="replace").splitlines():
            if not ln.strip():
                continue
            try:
                out.append(json.loads(ln))
            except Exception:
                continue
    except Exception:
        return out
    return out


def _run_scope_label(manifest: dict[str, Any] | None) -> str:
    """返回运行记录所属的「环境/设备」维度标签。"""
    m = manifest or {}
    env = str(m.get("env") or "").strip()
    res_def = (m.get("resources") or {}).get("default") if isinstance(m.get("resources"), dict) else {}
    model = str((res_def or {}).get("model") or "").strip()
    fw = str((res_def or {}).get("fw_version") or "").strip()
    dev = " · ".join(x for x in (model, fw) if x)
    if env and dev:
        return f"{env} ({dev})"
    return env or dev or "默认环境"


def _aggregate_project_data(
    project: dict[str, Any],
    flows: list[dict[str, Any]],
    runs: list[dict[str, Any]],
    runs_dir: Path,
    env_filter: str = "",
) -> dict[str, Any]:
    pid = str(project.get("id") or "")
    ef = str(env_filter or "").strip()
    available_envs = sorted({_run_scope_label(r.get("manifest")) for r in runs if isinstance(r, dict)})
    if ef and ef != "all":
        runs = [r for r in runs if _run_scope_label(r.get("manifest")) == ef]
    hist_by_key: dict[str, list[dict[str, Any]]] = {}
    for r in runs:
        m = r.get("manifest") or {}
        s = r.get("summary") or {}
        ts = str(m.get("started_at") or r.get("run_id") or "")
        entry = {
            "ts": ts,
            "run_id": str(r.get("run_id") or ""),
            "cls": _status_cls(s),
            "summary": s,
        }
        for k in {str(m.get("plan_id") or "").strip(), str(m.get("plan_name") or "").strip()}:
            if k:
                hist_by_key.setdefault(k, []).append(entry)
    for lst in hist_by_key.values():
        lst.sort(key=lambda x: x["ts"], reverse=True)

    proj_cat_order = [str(x).strip() for x in (project.get("category_order") or []) if str(x).strip()]
    eff_cat_order = list(dict.fromkeys(proj_cat_order + CAT_ORDER))

    def _cat_sort_key(c: str) -> tuple[int, str]:
        return (eff_cat_order.index(c), c) if c in eff_cat_order else (len(eff_cat_order), c)

    rows: list[dict[str, Any]] = []
    all_cases: list[dict[str, Any]] = []
    pass_cnt = fail_cnt = never_cnt = fixed_cnt = regressed_cnt = 0
    case_pass = case_fail = case_skip = 0
    groups: dict[str, list[dict[str, Any]]] = {}

    for fl in flows:
        fid = str(fl.get("id") or "")
        fname = str(fl.get("name") or fid)
        cat = str(fl.get("category") or "其他")
        destructive = bool(fl.get("destructive"))
        hist_raw = hist_by_key.get(fid) or hist_by_key.get(fname) or []
        dedup: list[dict[str, Any]] = []
        seen_rids: set[str] = set()
        for h in hist_raw:
            if h["run_id"] not in seen_rids:
                seen_rids.add(h["run_id"])
                dedup.append(h)
        latest = dedup[0] if dedup else None
        st = latest["cls"] if latest else "none"
        trend_lbl, trend_cls = _trend_info(dedup)
        if st == "pass":
            pass_cnt += 1
        elif st == "none":
            never_cnt += 1
        else:
            fail_cnt += 1
        if trend_cls == "fixed":
            fixed_cnt += 1
        elif trend_cls == "regressed":
            regressed_cnt += 1

        failed_errs: list[str] = []
        if latest:
            rpt_url = f"/api/runs/{latest['run_id']}/report.html?project_id={pid}"
            steps = _read_flow_steps(runs_dir, latest["run_id"])
            for srow in steps:
                meta = srow.get("meta") if isinstance(srow.get("meta"), dict) else {}
                skipped = srow.get("passed") is True and meta.get("skipped") is True
                passed = srow.get("passed")
                if skipped:
                    case_skip += 1
                    cst = "skip"
                elif passed:
                    case_pass += 1
                    cst = "pass"
                else:
                    case_fail += 1
                    cst = "fail"
                clbl = _clean_step_label(srow)
                err_txt = str(srow.get("error") or "").strip().replace("\n", " ")
                if cst == "fail" and len(failed_errs) < 3:
                    short_e = err_txt[:118] + "…" if len(err_txt) > 120 else err_txt
                    failed_errs.append(f"{clbl}：{short_e}" if short_e else clbl)
                actual_raw = srow.get("actual")
                if isinstance(actual_raw, (dict, list)):
                    actual_txt = json.dumps(actual_raw, ensure_ascii=False)
                else:
                    actual_txt = "" if actual_raw is None else str(actual_raw)
                all_cases.append({
                    "cat": cat,
                    "flow_id": fid,
                    "flow_name": fname,
                    "step_no": srow.get("step_no", 0),
                    "label": clbl,
                    "action": str(srow.get("action") or ""),
                    "expected": _format_expected(srow),
                    "actual": actual_txt[:8000],
                    "status": cst,
                    "duration_ms": srow.get("duration_ms", 0),
                    "error": err_txt[:2000],
                    "report_url": rpt_url,
                    "run_id": latest["run_id"],
                })

        rec = {
            "id": fid,
            "name": fname,
            "category": cat,
            "tags": [str(t) for t in (fl.get("tags") or [])],
            "destructive": destructive,
            "status": st,
            "trend_lbl": trend_lbl,
            "trend_cls": trend_cls,
            "latest": latest,
            "failed_errs": failed_errs,
            "history": dedup[:5],
            "run_count": len(dedup),
        }
        rows.append(rec)
        groups.setdefault(cat, []).append(rec)

    rows.sort(key=lambda r: (_cat_sort_key(r["category"]), r["id"]))
    sorted_cats = sorted(groups.keys(), key=_cat_sort_key)
    return {
        "pid": pid,
        "pname": str(project.get("name") or pid),
        "pdesc": str(project.get("description") or ""),
        "rows": rows,
        "groups": groups,
        "sorted_cats": sorted_cats,
        "all_cases": all_cases,
        "pass_cnt": pass_cnt,
        "fail_cnt": fail_cnt,
        "never_cnt": never_cnt,
        "fixed_cnt": fixed_cnt,
        "regressed_cnt": regressed_cnt,
        "case_pass": case_pass,
        "case_fail": case_fail,
        "case_skip": case_skip,
        "runs_count": len(runs),
        "env_filter": ef if ef and ef != "all" else "",
        "available_envs": available_envs,
    }


def build_project_offline_zip(
    project: dict[str, Any],
    flows: list[dict[str, Any]],
    runs: list[dict[str, Any]],
    runs_dir: Path,
    env_filter: str = "",
) -> bytes:
    """打包完整的离线 HTML 报告（含总览、缺陷追踪对照、按流程分组测试用例明细、以及全部最新流程的 report.html 与附件/截图）。"""
    agg = _aggregate_project_data(project, flows, runs, runs_dir, env_filter=env_filter)
    index_html = build_project_summary_html(project, flows, runs, runs_dir, offline=True, env_filter=env_filter)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr("综合测试报告.html", index_html.encode("utf-8"))
        seen_runs: set[str] = set()
        for rec in agg["rows"]:
            lat = rec.get("latest")
            if not lat:
                continue
            rid = str(lat.get("run_id") or "")
            if not rid or rid in seen_runs:
                continue
            seen_runs.add(rid)
            rdir = runs_dir / rid
            if not rdir.is_dir():
                continue
            hp = rdir / "report.html"
            if hp.is_file():
                zf.write(hp, arcname=f"reports/{rid}/report.html")
            fd = rdir / "files"
            if fd.is_dir():
                for fp in fd.rglob("*"):
                    if fp.is_file():
                        rel = fp.relative_to(rdir).as_posix()
                        zf.write(fp, arcname=f"reports/{rid}/{rel}")
    return buf.getvalue()


def build_project_cases_payload(
    project: dict[str, Any],
    flows: list[dict[str, Any]],
    runs: list[dict[str, Any]],
    runs_dir: Path,
) -> dict[str, Any]:
    """供工作台表格引擎（json_viewer.js）直接打开的全量中文测试用例数据。"""
    agg = _aggregate_project_data(project, flows, runs, runs_dir)
    st_map = {"pass": "通过", "fail": "失败", "skip": "跳过"}
    cases_zh = [
        {
            "分类": c["cat"],
            "所属流程": c["flow_name"],
            "步骤号": c["step_no"],
            "测试用例": c["label"],
            "期望": c["expected"],
            "实际输出": c["actual"],
            "状态": st_map.get(c["status"], c["status"]),
            "耗时(ms)": c["duration_ms"],
            "错误信息": c["error"],
            "详细报告": c["report_url"],
        }
        for c in agg["all_cases"]
    ]
    return {
        "项目": agg["pname"],
        "流程总数": len(agg["rows"]),
        "用例明细总数": len(cases_zh),
        "用例通过": agg["case_pass"],
        "用例失败": agg["case_fail"],
        "用例跳过": agg["case_skip"],
        "完整测试用例明细": cases_zh,
    }


def build_project_cases_csv(
    project: dict[str, Any],
    flows: list[dict[str, Any]],
    runs: list[dict[str, Any]],
    runs_dir: Path,
    base_url: str = "",
) -> str:
    """生成可直接用 Excel 打开的 UTF-8-BOM CSV 完整测试用例表。"""
    agg = _aggregate_project_data(project, flows, runs, runs_dir)
    st_map = {"pass": "通过", "fail": "失败", "skip": "跳过"}
    buf = io.StringIO()
    buf.write("\ufeff")
    w = csv.writer(buf)
    w.writerow(["序号", "分类", "所属流程", "步骤号", "测试用例", "期望", "实际输出", "状态", "耗时(ms)", "错误信息"])
    for idx, c in enumerate(agg["all_cases"], 1):
        w.writerow([
            idx, c["cat"], c["flow_name"], c["step_no"], c["label"],
            c["expected"], c["actual"], st_map.get(c["status"], c["status"]),
            c["duration_ms"], c["error"],
        ])
    return buf.getvalue()


def build_project_summary_html(
    project: dict[str, Any],
    flows: list[dict[str, Any]],
    runs: list[dict[str, Any]],
    runs_dir: Path,
    offline: bool = False,
    env_filter: str = "",
) -> str:
    agg = _aggregate_project_data(project, flows, runs, runs_dir, env_filter=env_filter)
    pid = agg["pid"]
    pname = agg["pname"]
    pdesc = agg["pdesc"]
    now_str = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    scope_txt = agg["env_filter"] or "全部环境 / 设备"
    zip_qs = f"?env={html.escape(agg['env_filter'])}" if agg["env_filter"] else ""

    def _rpt_href(run_id: str) -> str:
        return f"reports/{run_id}/report.html" if offline else f"/api/runs/{run_id}/report.html?project_id={pid}"

    if offline:
        for c in agg["all_cases"]:
            c["report_url"] = _rpt_href(c["run_id"])

    rows = agg["rows"]
    groups = agg["groups"]
    sorted_cats = agg["sorted_cats"]
    all_cases = agg["all_cases"]
    total_flows = len(rows)
    normal_cnt = sum(1 for r in rows if not r["destructive"])
    danger_cnt = total_flows - normal_cnt
    covered = agg["pass_cnt"] + agg["fail_cnt"]
    cov_pct = round((covered / total_flows) * 100) if total_flows else 0
    pass_rate = round((agg["pass_cnt"] / covered) * 100) if covered else 0

    cat_rows_html = []
    for cat in sorted_cats:
        items = groups[cat]
        p = sum(1 for i in items if i["status"] == "pass")
        f = sum(1 for i in items if i["status"] in ("fail", "warn"))
        u = len(items) - p - f
        pw = (p / len(items)) * 100 if items else 0
        fw = (f / len(items)) * 100 if items else 0
        cat_rows_html.append(
            f"<tr><td><b>{html.escape(cat)}</b></td>"
            f"<td class='num'>{len(items)}</td>"
            f"<td class='num pass-txt'>{p}</td>"
            f"<td class='num fail-txt'>{f}</td>"
            f"<td class='num muted'>{u}</td>"
            f"<td style='min-width:160px'><div class='bar'><span class='seg pass' style='width:{pw:.1f}%'></span><span class='seg fail' style='width:{fw:.1f}%'></span></div></td></tr>"
        )

    bug_map: dict[str, list[dict[str, Any]]] = {}
    bug_re = re.compile(r"^([A-Za-z]+)-(\d+)$")
    for rec in rows:
        for tag in rec.get("tags") or []:
            if bug_re.match(str(tag)):
                bug_map.setdefault(str(tag).upper(), []).append(rec)
    bug_rows_html = []

    def _defect_sort_key(bid: str) -> tuple[str, int]:
        pref, num = bid.split("-", 1)
        return (pref, int(num))

    for bid in sorted(bug_map.keys(), key=_defect_sort_key):
        for rec in bug_map[bid]:
            lat = rec["latest"]
            if rec["destructive"] and rec["status"] == "none":
                st_b = "<span class='badge warn'>隔离跳过</span>"
            elif rec["status"] == "fail":
                st_b = "<span class='badge fail'>已复现 (FAIL)</span>"
            elif rec["status"] == "warn":
                st_b = "<span class='badge warn'>异常</span>"
            elif rec["status"] == "pass":
                st_b = "<span class='badge pass'>流程通过 (PASS)</span>"
            else:
                st_b = "<span class='badge none'>待执行</span>"
            rpt_l = f"<a href='{html.escape(_rpt_href(lat['run_id']))}' target='_blank'>详细报告 ↗</a>" if lat else "—"
            bug_rows_html.append(
                f"<tr><td><b>{html.escape(bid)}</b></td>"
                f"<td>{html.escape(rec['name'])}{' <span class=\"tag danger\">破坏性</span>' if rec['destructive'] else ''}</td>"
                f"<td>{html.escape(rec['category'])}</td>"
                f"<td>{st_b}</td>"
                f"<td>{rpt_l}</td></tr>"
            )
    bug_section_html = (
        f"<section class='card'><h2>缺陷自动追踪对照（基于流程标签，共 {len(bug_map)} 个缺陷编号）</h2>"
        f"<table><thead><tr><th style='width:90px'>缺陷编号</th><th>对应流程</th><th style='width:110px'>分类</th><th style='width:140px'>最新状态</th><th style='width:90px'>证据</th></tr></thead>"
        f"<tbody>{''.join(bug_rows_html)}</tbody></table></section>"
        if bug_rows_html else ""
    )

    failed_recs = [r for r in rows if r["status"] in ("fail", "warn")]
    failed_recs.sort(key=lambda r: (0 if r["trend_cls"] == "regressed" else 1, r["category"], r["id"]))
    failed_detail_html = []
    for rec in failed_recs:
        lat = rec["latest"]
        s = (lat["summary"] if lat else {}) or {}
        err_li = "".join(f"<li>{html.escape(e)}</li>" for e in rec["failed_errs"]) or "<li class='muted'>未提取到具体步骤错误信息，请打开单次报告查看附件。</li>"
        when = lat["ts"].replace("T", " ")[:19] if lat else "—"
        rpt_href = html.escape(_rpt_href(lat["run_id"])) if lat else "#"
        failed_detail_html.append(
            f"<div class='fail-card'>"
            f"<div class='fail-head'>"
            f"<div><b>{html.escape(rec['name'])}</b> <span class='tag'>{html.escape(rec['category'])}</span>"
            f"{'<span class=\"tag danger\">破坏性</span>' if rec['destructive'] else ''}"
            f"<span class='trend {rec['trend_cls']}'>{html.escape(rec['trend_lbl'])}</span></div>"
            f"<div class='meta'>{s.get('passed', 0)}/{s.get('total', 0)} 通过 · {html.escape(when)} · <a href='{rpt_href}' target='_blank'>单次报告 ↗</a></div>"
            f"</div><ul class='err-list'>{err_li}</ul></div>"
        )

    matrix_html = []
    for idx, rec in enumerate(rows, 1):
        lat = rec["latest"]
        s = (lat["summary"] if lat else {}) or {}
        st_badge = {
            "pass": "<span class='badge pass'>通过</span>",
            "warn": "<span class='badge warn'>异常</span>",
            "fail": "<span class='badge fail'>失败</span>",
        }.get(rec["status"], "<span class='badge none'>未执行</span>")
        ratio = f"{s.get('passed', 0)}/{s.get('total', 0)}" if lat else "—"
        dur = f"{s.get('duration_ms', 0)}ms" if lat and s.get("duration_ms") is not None else "—"
        when = lat["ts"].replace("T", " ")[:16] if lat else "—"
        dots = "".join(
            f"<span class='hdot {h['cls']}' title='{html.escape(h['ts'].replace('T',' ')[:16])} · {h['cls']}'></span>"
            for h in reversed(rec["history"])
        ) or "<span class='muted'>—</span>"
        link = f"<a href='{html.escape(_rpt_href(lat['run_id']))}' target='_blank'>详细报告 ↗</a>" if lat else "—"
        matrix_html.append(
            f"<tr class='{'row-fail' if rec['status'] == 'fail' else ''}'>"
            f"<td class='num muted'>{idx}</td>"
            f"<td>{html.escape(rec['category'])}</td>"
            f"<td><b>{html.escape(rec['name'])}</b>{' <span class=\"tag danger\">破坏性</span>' if rec['destructive'] else ''}</td>"
            f"<td>{st_badge}</td>"
            f"<td><span class='trend {rec['trend_cls']}'>{html.escape(rec['trend_lbl'])}</span></td>"
            f"<td class='num'>{ratio}</td>"
            f"<td class='num'>{dur}</td>"
            f"<td class='dots-cell'>{dots}</td>"
            f"<td class='mono muted'>{html.escape(when)}</td>"
            f"<td>{link}</td></tr>"
        )

    flows_meta = []
    for r in rows:
        lat = r["latest"]
        s = (lat["summary"] if lat else {}) or {}
        flows_meta.append({
            "id": r["id"],
            "name": r["name"],
            "category": r["category"],
            "destructive": r["destructive"],
            "status": r["status"],
            "trend_lbl": r["trend_lbl"],
            "trend_cls": r["trend_cls"],
            "passed": s.get("passed", 0) if lat else 0,
            "total": s.get("total", 0) if lat else 0,
            "duration_ms": s.get("duration_ms", 0) if lat else 0,
            "when": lat["ts"].replace("T", " ")[:16] if lat else "",
            "report_url": _rpt_href(lat["run_id"]) if lat else "",
            "run_id": lat["run_id"] if lat else "",
        })
    flows_json = json.dumps(flows_meta, ensure_ascii=False).replace("</", "<\\/")
    cases_json = json.dumps(all_cases, ensure_ascii=False).replace("</", "<\\/")
    cat_options = "".join(f"<option value='{html.escape(c)}'>{html.escape(c)}</option>" for c in sorted_cats)
    flow_options = "".join(
        f"<option value='{html.escape(r['id'])}'>{html.escape(r['name'])}</option>"
        for r in rows
        if r["latest"]
    )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>{html.escape(pname)} · 综合测试报告</title>
<style>
  *{{box-sizing:border-box}}
  body{{margin:0;padding:24px;background:#f4f4f5;color:#18181b;font:13px/1.5 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}}
  .wrap{{max-width:1480px;margin:0 auto;display:flex;flex-direction:column;gap:14px}}
  .head{{background:#fff;border:1px solid #e4e4e7;border-radius:14px;padding:18px 22px;display:flex;justify-content:space-between;align-items:flex-start;gap:12px}}
  .head h1{{margin:0;font-size:20px;letter-spacing:-0.01em}}
  .sub{{color:#71717a;font-size:12px;margin-top:4px}}
  .btn{{padding:6px 13px;border-radius:8px;border:1px solid #d4d4d8;background:#fff;color:#18181b;font-size:12px;cursor:pointer}}
  .btn:hover{{border-color:#18181b}}
  .btn.primary{{background:#18181b;color:#fff;border-color:#18181b}}
  .tabs{{display:inline-flex;background:#e4e4e7;padding:3px;border-radius:10px;gap:3px;align-self:flex-start}}
  .tab{{border:none;background:transparent;padding:7px 14px;border-radius:8px;font-size:12.5px;font-weight:600;color:#52525b;cursor:pointer}}
  .tab.active{{background:#fff;color:#18181b;box-shadow:0 1px 3px rgba(0,0,0,0.08)}}
  .pane{{display:none;flex-direction:column;gap:14px}}
  .pane.active{{display:flex}}
  .kpis{{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:12px}}
  .kpi{{background:#fff;border:1px solid #e4e4e7;border-radius:12px;padding:14px 16px}}
  .kpi-k{{font-size:11.5px;color:#71717a}}
  .kpi-v{{font-size:21px;font-weight:700;margin-top:4px}}
  .kpi-s{{font-size:11px;color:#71717a;margin-top:2px}}
  .card{{background:#fff;border:1px solid #e4e4e7;border-radius:14px;padding:16px 20px}}
  .card h2{{margin:0 0 12px;font-size:15px}}
  table{{width:100%;border-collapse:collapse;font-size:12px}}
  th{{text-align:left;padding:8px 10px;background:#fafafa;border-bottom:1px solid #e4e4e7;color:#52525b;font-weight:600;white-space:nowrap;user-select:none}}
  th.sortable{{cursor:pointer}}th.sortable:hover{{background:#f4f4f5}}
  td{{padding:8px 10px;border-bottom:1px solid #f4f4f5;vertical-align:top}}
  tr:last-child td{{border-bottom:none}}
  .row-fail td{{background:#fff8f8}}
  .row-skip td{{color:#71717a}}
  .num{{text-align:right;font-family:Consolas,monospace;white-space:nowrap}}
  .mono{{font-family:Consolas,monospace;font-size:11.5px}}
  .muted{{color:#71717a}}
  .pass-txt{{color:#059669;font-weight:600}}.fail-txt{{color:#dc2626;font-weight:600}}
  .bar{{display:flex;height:8px;border-radius:999px;background:#e4e4e7;overflow:hidden;margin-top:4px}}
  .seg.pass{{background:#059669}}.seg.fail{{background:#dc2626}}
  .badge{{display:inline-block;padding:1px 7px;border-radius:6px;font-size:11px;font-weight:600;white-space:nowrap}}
  .badge.pass{{background:#ecfdf5;color:#047857}}.badge.fail{{background:#fef2f2;color:#b91c1c}}
  .badge.warn{{background:#fffbeb;color:#b45309}}.badge.none,.badge.skip{{background:#f4f4f5;color:#71717a}}
  .trend{{display:inline-block;padding:1px 6px;border-radius:6px;font-size:10.5px;font-weight:600;margin-left:4px;white-space:nowrap}}
  .trend.fixed{{background:#dcfce7;color:#15803d}}.trend.regressed{{background:#fee2e2;color:#b91c1c}}
  .trend.pass{{background:#f4f4f5;color:#52525b}}.trend.fail{{background:#fff1f2;color:#be123c}}.trend.none{{color:#a1a1aa}}
  .tag{{display:inline-block;padding:1px 6px;border-radius:5px;font-size:10.5px;background:#f4f4f5;color:#52525b;margin-left:6px}}
  .tag.danger{{background:#fef2f2;color:#b91c1c}}
  .fail-card{{border:1px solid #fecaca;background:#fffafa;border-radius:10px;padding:10px 14px;margin-bottom:8px}}
  .fail-head{{display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap;align-items:center}}
  .meta{{font-size:11.5px;color:#71717a}}
  .err-list{{margin:6px 0 0;padding-left:18px;font-size:11.5px;color:#991b1b}}
  .dots-cell{{white-space:nowrap}}
  .hdot{{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:3px;background:#d4d4d8}}
  .hdot.pass{{background:#059669}}.hdot.fail{{background:#dc2626}}.hdot.warn{{background:#d97706}}
  .toolbar{{display:flex;flex-wrap:wrap;gap:8px;align-items:center;justify-content:space-between;margin-bottom:10px}}
  .toolbar-left,.toolbar-right{{display:flex;flex-wrap:wrap;gap:8px;align-items:center}}
  input,select{{padding:5px 9px;border:1px solid #d4d4d8;border-radius:8px;font-size:12px;background:#fff;color:#18181b}}
  .pills{{display:inline-flex;background:#f4f4f5;padding:2px;border-radius:8px;gap:2px}}
  .pill{{border:none;background:transparent;padding:4px 10px;border-radius:6px;font-size:11.5px;color:#52525b;cursor:pointer}}
  .pill.active{{background:#18181b;color:#fff}}
  .act-compact{{display:flex;align-items:center;gap:6px;min-width:0}}
  .act-summary{{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-family:Consolas,monospace;font-size:11px;color:#52525b}}
  .err-summary{{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:11.5px;color:#b91c1c}}
  .clamp-2{{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;word-break:break-word}}
  .case-table{{min-width:1180px;width:100%}}
  .case-table th,.case-table td{{padding:8px 9px;vertical-align:middle}}
  .mini-btn{{flex-shrink:0;padding:1px 6px;border-radius:5px;border:1px solid #d4d4d8;background:#fff;color:#3f3f46;font-size:10.5px;cursor:pointer;white-space:nowrap}}
  .mini-btn:hover{{border-color:#18181b;color:#18181b}}
  .det-row td{{background:#f8fafc !important;padding:0 12px 10px !important}}
  .det-box{{background:#fff;border:1px solid #e4e4e7;border-radius:8px;padding:10px 12px;display:flex;flex-direction:column;gap:10px}}
  .det-sec-title{{font-size:11px;font-weight:700;color:#52525b;margin-bottom:4px}}
  .det-pre{{margin:0;white-space:pre-wrap;word-break:break-word;font-family:Consolas,monospace;font-size:11px;max-height:240px;overflow:auto;background:#fafafa;padding:8px;border-radius:6px;border:1px solid #f4f4f5}}
  .fg-card{{border:1px solid #e4e4e7;border-radius:10px;background:#fff;margin-bottom:8px;overflow:hidden}}
  .fg-card.fg-fail{{border-color:#fecaca}}
  .fg-head{{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:10px 14px;cursor:pointer;background:#fafafa;transition:background .12s}}
  .fg-head:hover{{background:#f4f4f5}}
  .fg-card.fg-fail .fg-head{{background:#fff8f8}}
  .fg-title{{display:flex;align-items:center;gap:8px;min-width:0;flex:1;flex-wrap:wrap}}
  .fg-meta{{display:flex;align-items:center;gap:10px;flex-shrink:0;font-size:11.5px;color:#52525b;white-space:nowrap}}
  .fg-body{{border-top:1px solid #e4e4e7;padding:10px 12px;background:#fff}}
  .fg-sum-bar{{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:6px 10px;margin-bottom:8px;border-radius:7px;background:#f4f4f5;font-size:11.5px;color:#3f3f46;flex-wrap:wrap}}
  .fg-caret{{display:inline-block;width:14px;font-size:10px;color:#71717a;text-align:center}}
  .sub-tbl{{width:100%;border-collapse:collapse;font-size:11.5px;border:1px solid #e4e4e7;border-radius:6px;overflow:hidden}}
  .sub-tbl th{{background:#f4f4f5;padding:5px 8px;font-weight:600;color:#3f3f46;border-bottom:1px solid #e4e4e7;text-align:left;white-space:nowrap}}
  .sub-tbl td{{padding:5px 8px;border-bottom:1px solid #f4f4f5;font-family:Consolas,monospace;word-break:break-word}}
  .sub-tbl tr:last-child td{{border-bottom:none}}
  .pager{{display:flex;justify-content:space-between;align-items:center;margin-top:10px;font-size:12px;color:#52525b}}
  a{{color:#2563eb;text-decoration:none;white-space:nowrap}}a:hover{{text-decoration:underline}}
  @media print{{
    body{{background:#fff;padding:0}}
    .btn,.tabs,.toolbar,.pager{{display:none}}
    .card,.head,.kpi{{break-inside:avoid;border-color:#d4d4d8}}
    @page{{margin:12mm}}
  }}
</style>
</head>
<body>
<div class="wrap">
  <header class="head">
    <div>
      <h1>{html.escape(pname)} · 综合测试报告</h1>
      <div class="sub">项目标识：{html.escape(pid)} · 范围：{html.escape(scope_txt)}{f' · {html.escape(pdesc)}' if pdesc else ''} · 生成时间：{now_str}</div>
    </div>
    <div style="display:flex;gap:8px;flex-shrink:0">
      {"" if offline else f"<a class='btn' href='/api/projects/{html.escape(pid)}/offline_report.zip{zip_qs}' style='text-decoration:none'>导出离线报告包</a>"}
      <button class="btn primary" onclick="window.print()">打印 / 导出 PDF</button>
    </div>
  </header>

  <div class="tabs">
    <button class="tab active" id="tabBtnOverview" onclick="switchTab('overview')">总览与流程矩阵 ({total_flows})</button>
    <button class="tab" id="tabBtnCases" onclick="switchTab('cases')">测试用例明细（{total_flows} 流程 / {len(all_cases)} 步）</button>
  </div>

  <div class="pane active" id="paneOverview">
    <section class="kpis">
      <div class="kpi"><div class="kpi-k">流程总数</div><div class="kpi-v">{total_flows}</div><div class="kpi-s">常规 {normal_cnt} · 破坏性隔离 {danger_cnt}</div></div>
      <div class="kpi"><div class="kpi-k">流程覆盖率</div><div class="kpi-v">{cov_pct}%</div><div class="kpi-s">已执行 {covered} / 共 {total_flows}</div></div>
      <div class="kpi"><div class="kpi-k">最新流程状态</div><div class="kpi-v" style="color:{'#dc2626' if agg['fail_cnt'] else '#059669'}">{agg['pass_cnt']} 过 / {agg['fail_cnt']} 挂</div><div class="kpi-s">通过率 {pass_rate}% · 未执行 {agg['never_cnt']}</div></div>
      <div class="kpi"><div class="kpi-k">测试用例明细</div><div class="kpi-v">{len(all_cases)}</div><div class="kpi-s"><span class="pass-txt">{agg['case_pass']} 过</span> · <span class="fail-txt">{agg['case_fail']} 挂</span> · {agg['case_skip']} 跳过</div></div>
      <div class="kpi"><div class="kpi-k">较上次变化</div><div class="kpi-v"><span class="pass-txt">{agg['fixed_cnt']} 修复</span> / <span class="fail-txt">{agg['regressed_cnt']} 回归</span></div><div class="kpi-s">累计运行 {agg['runs_count']} 次</div></div>
    </section>

    <section class="card">
      <h2>分类汇总</h2>
      <table>
        <thead><tr><th>分类</th><th class="num">流程数</th><th class="num">通过</th><th class="num">失败</th><th class="num">未执行</th><th>结果分布</th></tr></thead>
        <tbody>{''.join(cat_rows_html)}</tbody>
      </table>
    </section>

    {bug_section_html}

    {f"<section class='card'><h2>失败与回归明细（{len(failed_recs)} 项）</h2>{''.join(failed_detail_html)}</section>" if failed_recs else ''}

    <section class="card">
      <h2>全量流程执行矩阵（{total_flows} 条）</h2>
      <div style="overflow-x:auto">
      <table>
        <thead><tr><th class="num">#</th><th>分类</th><th>流程名称</th><th>最新状态</th><th>较上次</th><th class="num">步骤通过</th><th class="num">耗时</th><th>近 5 次走势</th><th>最近运行时间</th><th>详情</th></tr></thead>
        <tbody>{''.join(matrix_html)}</tbody>
      </table>
      </div>
    </section>
  </div>

  <div class="pane" id="paneCases">
    <section class="card">
      <div class="toolbar">
        <div class="toolbar-left">
          <div class="pills" id="fViewMode">
            <button class="pill active" data-vm="grouped" onclick="setViewMode('grouped')">按流程分组 ({total_flows})</button>
            <button class="pill" data-vm="flat" onclick="setViewMode('flat')">全部步骤流水 ({len(all_cases)})</button>
          </div>
          <select id="fCat" onchange="onFilterChange()"><option value="all">全部分类</option>{cat_options}</select>
          <select id="fFlow" onchange="onFilterChange()" style="max-width:240px;display:none"><option value="all">全部流程</option>{flow_options}</select>
          <div class="pills" id="fStatus">
            <button class="pill active" data-st="all" onclick="setSt('all')">全部</button>
            <button class="pill" data-st="pass" onclick="setSt('pass')">通过</button>
            <button class="pill" data-st="fail" onclick="setSt('fail')">失败</button>
            <button class="pill" data-st="none" onclick="setSt('none')">未执行</button>
          </div>
        </div>
        <div class="toolbar-right">
          <input id="fSearch" type="text" placeholder="搜索流程、用例、期望、错误..." oninput="onFilterChange()" style="width:220px" />
          <span id="grpActions" style="display:inline-flex;gap:6px">
            <button class="btn" style="padding:4px 9px" onclick="expandAllFlows(true)">全部展开</button>
            <button class="btn" style="padding:4px 9px" onclick="expandAllFlows(false)">全部收起</button>
          </span>
          <select id="fSize" onchange="onPageSizeChange()" style="display:none">
            <option value="50">50 行/页</option>
            <option value="100" selected>100 行/页</option>
            <option value="200">200 行/页</option>
          </select>
          <span class="mono muted" id="caseCount"></span>
        </div>
      </div>

      <div id="groupedWrap"></div>

      <div id="flatWrap" style="display:none">
        <div style="overflow-x:auto;border:1px solid #e4e4e7;border-radius:8px">
          <table class="case-table">
            <thead>
              <tr>
                <th class="num sortable" style="width:42px" onclick="sortBy('step_no')">#</th>
                <th class="sortable" style="width:94px" onclick="sortBy('cat')">分类</th>
                <th class="sortable" style="min-width:170px;max-width:220px" onclick="sortBy('flow_name')">所属流程</th>
                <th class="sortable" style="min-width:170px;max-width:230px" onclick="sortBy('label')">步骤 / 子用例</th>
                <th style="min-width:104px;max-width:150px">期望</th>
                <th style="min-width:175px;max-width:250px">实际输出</th>
                <th class="sortable" style="width:62px" onclick="sortBy('status')">状态</th>
                <th class="num sortable" style="width:72px" onclick="sortBy('duration_ms')">耗时</th>
                <th style="min-width:175px;max-width:250px">错误信息</th>
                <th style="width:84px">详情</th>
              </tr>
            </thead>
            <tbody id="caseTbody"></tbody>
          </table>
        </div>
        <div class="pager">
          <span id="pagerInfo"></span>
          <div style="display:flex;gap:6px">
            <button class="btn" id="btnPrev" onclick="goPage(-1)">上一页</button>
            <button class="btn" id="btnNext" onclick="goPage(1)">下一页</button>
          </div>
        </div>
      </div>
    </section>
  </div>
</div>

<script>
const FLOWS = {flows_json};
const CASES = {cases_json};
const CASES_BY_FLOW = {{}};
CASES.forEach(c => {{ (CASES_BY_FLOW[c.flow_id] = CASES_BY_FLOW[c.flow_id] || []).push(c); }});
const S = {{ view:'grouped', cat:'all', flow:'all', st:'all', q:'', sortCol:'', sortDir:1, page:1, size:100 }};
const OPEN_FLOWS = new Set();
const SHOW_ALL_STEPS = new Set();
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));

function switchTab(t) {{
  document.getElementById('tabBtnOverview').classList.toggle('active', t === 'overview');
  document.getElementById('tabBtnCases').classList.toggle('active', t === 'cases');
  document.getElementById('paneOverview').classList.toggle('active', t === 'overview');
  document.getElementById('paneCases').classList.toggle('active', t === 'cases');
  if (t === 'cases') renderCasesView();
}}
function setViewMode(vm) {{
  S.view = vm;
  document.querySelectorAll('#fViewMode .pill').forEach(b => b.classList.toggle('active', b.dataset.vm === vm));
  const isFlat = vm === 'flat';
  document.getElementById('groupedWrap').style.display = isFlat ? 'none' : 'block';
  document.getElementById('flatWrap').style.display = isFlat ? 'block' : 'none';
  document.getElementById('fFlow').style.display = isFlat ? '' : 'none';
  document.getElementById('fSize').style.display = isFlat ? '' : 'none';
  document.getElementById('grpActions').style.display = isFlat ? 'none' : 'inline-flex';
  renderCasesView();
}}
function setSt(st) {{
  S.st = st; S.page = 1;
  document.querySelectorAll('#fStatus .pill').forEach(b => b.classList.toggle('active', b.dataset.st === st));
  renderCasesView();
}}
function onFilterChange() {{
  S.cat = document.getElementById('fCat').value;
  S.flow = document.getElementById('fFlow').value;
  S.q = document.getElementById('fSearch').value.trim().toLowerCase();
  S.page = 1;
  renderCasesView();
}}
function onPageSizeChange() {{
  S.size = Number(document.getElementById('fSize').value) || 100;
  S.page = 1;
  renderCasesView();
}}
function sortBy(col) {{
  if (S.sortCol === col) S.sortDir = -S.sortDir;
  else {{ S.sortCol = col; S.sortDir = 1; }}
  renderCasesView();
}}
function goPage(d) {{ S.page += d; renderCasesView(); }}
function expandAllFlows(open) {{
  if (open) FLOWS.forEach(f => OPEN_FLOWS.add(f.id));
  else OPEN_FLOWS.clear();
  renderGrouped();
}}
function toggleFlowCard(fid) {{
  if (OPEN_FLOWS.has(fid)) OPEN_FLOWS.delete(fid);
  else OPEN_FLOWS.add(fid);
  renderGrouped();
}}
function toggleFlowShowAll(fid, ev) {{
  if (ev) ev.stopPropagation();
  if (SHOW_ALL_STEPS.has(fid)) SHOW_ALL_STEPS.delete(fid);
  else SHOW_ALL_STEPS.add(fid);
  renderGrouped();
}}
function renderCasesView() {{
  if (S.view === 'flat') renderCases();
  else renderGrouped();
}}
const COL_ZH = {{
  ip:'IP 地址', model:'型号', data_proto:'协议', dev_data_port:'设备端口',
  host_ip:'主机 IP', host_port:'主机端口', raw:'原始报文', alias:'参数别名',
  kind:'数据类型', before:'修改前', bad:'测试输入值', after:'修改后',
  status:'状态', err:'错误', error:'错误', msg:'消息', code:'返回码',
  name:'名称', value:'值', passed:'通过', ok:'正常', logs:'日志',
}};
const zhKey = (k) => COL_ZH[String(k)] || String(k);

function renderSmartBlock(raw) {{
  const txt = String(raw ?? '').trim();
  if (!txt) return '';
  if ((txt.startsWith('[') && txt.endsWith(']')) || (txt.startsWith('{{') && txt.endsWith('}}'))) {{
    try {{
      const parsed = JSON.parse(txt);
      if (Array.isArray(parsed) && parsed.length && parsed.every(x => x && typeof x === 'object' && !Array.isArray(x))) {{
        const cols = Array.from(new Set(parsed.flatMap(o => Object.keys(o))));
        return `<div style="overflow-x:auto"><table class="sub-tbl"><thead><tr><th>#</th>${{cols.map(k => `<th title="${{esc(k)}}">${{esc(zhKey(k))}}</th>`).join('')}}</tr></thead><tbody>${{parsed.map((o, idx) => `<tr><td class="muted">${{idx + 1}}</td>${{cols.map(k => `<td>${{esc(typeof o[k] === 'object' && o[k] !== null ? JSON.stringify(o[k]) : (o[k] ?? '—'))}}</td>`).join('')}}</tr>`).join('')}}</tbody></table></div>`;
      }}
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {{
        const entries = Object.entries(parsed);
        return `<table class="sub-tbl"><thead><tr><th style="width:160px">字段</th><th>值</th></tr></thead><tbody>${{entries.map(([k, v]) => `<tr><td title="${{esc(k)}}">${{esc(zhKey(k))}}</td><td>${{esc(typeof v === 'object' && v !== null ? JSON.stringify(v) : (v ?? '—'))}}</td></tr>`).join('')}}</tbody></table>`;
      }}
    }} catch (e) {{}}
  }}
  return `<pre class="det-pre">${{esc(txt)}}</pre>`;
}}

function summarizeActual(raw) {{
  const txt = String(raw ?? '').trim();
  if (!txt) return '—';
  if ((txt.startsWith('[') && txt.endsWith(']'))) {{
    try {{
      const arr = JSON.parse(txt);
      if (Array.isArray(arr)) return `列表 · ${{arr.length}} 项`;
    }} catch (e) {{}}
  }}
  if (txt.startsWith('{{') && txt.endsWith('}}')) {{
    try {{
      const obj = JSON.parse(txt);
      if (obj && typeof obj === 'object') return `对象 · ${{Object.keys(obj).length}} 字段`;
    }} catch (e) {{}}
  }}
  return txt.length > 36 ? txt.slice(0, 34) + '…' : txt;
}}

function exportCasesCsv(filteredOnly) {{
  const rows = filteredOnly ? getFiltered() : CASES;
  if (!rows.length) {{ alert('没有可导出的测试用例'); return; }}
  const stMap = {{ pass: '通过', fail: '失败', skip: '跳过' }};
  const qcsv = (v) => '"' + String(v ?? '').replace(/"/g, '""') + '"';
  const header = ['序号','分类','所属流程','步骤号','测试用例','期望','实际输出','状态','耗时(ms)','错误信息'];
  const lines = [header.map(qcsv).join(',')];
  rows.forEach((c, idx) => {{
    lines.push([idx+1, c.cat, c.flow_name, c.step_no, c.label, c.expected, c.actual, stMap[c.status] || c.status, c.duration_ms, c.error].map(qcsv).join(','));
  }});
  const blob = new Blob(['\\ufeff' + lines.join('\\r\\n')], {{ type: 'text/csv;charset=utf-8;' }});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `{html.escape(pid)}_测试用例_${{filteredOnly ? '筛选' : '全量'}}_${{rows.length}}条.csv`;
  document.body.appendChild(a);
  a.click();
  setTimeout(() => {{ URL.revokeObjectURL(a.href); a.remove(); }}, 500);
}}
function toggleDet(id) {{
  const row = document.getElementById(id);
  const btn = document.getElementById('btn_' + id);
  const btnE = document.getElementById('btne_' + id);
  if (!row) return;
  const open = row.style.display !== 'none';
  row.style.display = open ? 'none' : 'table-row';
  if (btn) btn.textContent = open ? '详情' : '收起';
  if (btnE) btnE.textContent = open ? '详情' : '收起';
}}
function getFiltered() {{
  let out = CASES.filter(c => {{
    if (S.cat !== 'all' && c.cat !== S.cat) return false;
    if (S.flow !== 'all' && c.flow_id !== S.flow) return false;
    if (S.st !== 'all' && c.status !== S.st) return false;
    if (S.q) {{
      const hay = `${{c.cat}} ${{c.flow_name}} ${{c.label}} ${{c.expected}} ${{c.actual}} ${{c.error}}`.toLowerCase();
      if (!hay.includes(S.q)) return false;
    }}
    return true;
  }});
  if (S.sortCol) {{
    const col = S.sortCol, dir = S.sortDir;
    out = out.slice().sort((a, b) => {{
      const av = a[col], bv = b[col];
      if (typeof av === 'number' && typeof bv === 'number') return (av - bv) * dir;
      return String(av ?? '').localeCompare(String(bv ?? ''), 'zh-CN', {{numeric:true}}) * dir;
    }});
  }}
  return out;
}}
function exportFlowsCsv() {{
  const stMap = {{ pass: '通过', fail: '失败', warn: '异常', none: '未执行' }};
  const qcsv = (v) => '"' + String(v ?? '').replace(/"/g, '""') + '"';
  const header = ['序号','分类','流程名称','风险隔离','最新状态','较上次变化','步骤通过','步骤总数','耗时(ms)','最近运行时间'];
  const lines = [header.map(qcsv).join(',')];
  FLOWS.forEach((f, idx) => {{
    lines.push([idx+1, f.category, f.name, f.destructive ? '是' : '否', stMap[f.status] || f.status, f.trend_lbl, f.passed, f.total, f.duration_ms, f.when].map(qcsv).join(','));
  }});
  const blob = new Blob(['\\ufeff' + lines.join('\\r\\n')], {{ type: 'text/csv;charset=utf-8;' }});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `{html.escape(pid)}_流程汇总_${{FLOWS.length}}条.csv`;
  document.body.appendChild(a);
  a.click();
  setTimeout(() => {{ URL.revokeObjectURL(a.href); a.remove(); }}, 500);
}}

function _buildStepRowHtml(c, detId, showFlowCols) {{
  const stMap = {{ pass: "<span class='badge pass'>通过</span>", fail: "<span class='badge fail'>失败</span>", skip: "<span class='badge skip'>跳过</span>" }};
  const actStr = String(c.actual || '');
  const errStr = String(c.error || '');
  const longAct = actStr.length > 38 || actStr.includes('\\n') || actStr.startsWith('[') || actStr.startsWith('{{');
  const longErr = errStr.length > 34 || errStr.includes('\\n');
  const hasDet = longAct || longErr;
  const actSummary = summarizeActual(actStr);
  const actHtml = longAct
    ? `<div class="act-compact"><span class="act-summary" title="${{esc(actStr.slice(0, 300))}}">${{esc(actSummary)}}</span><button class="mini-btn" id="btn_${{detId}}" onclick="toggleDet('${{detId}}')">详情</button></div>`
    : `<span class="mono" style="white-space:nowrap">${{esc(actSummary)}}</span>`;
  const errHtml = errStr
    ? (longErr
        ? `<div class="act-compact"><span class="err-summary" title="${{esc(errStr)}}">${{esc(errStr.slice(0, 32))}}…</span><button class="mini-btn" id="btne_${{detId}}" onclick="toggleDet('${{detId}}')">详情</button></div>`
        : `<span style="color:#b91c1c;font-size:11.5px">${{esc(errStr)}}</span>`)
    : '<span class="muted">—</span>';
  const detSections = [];
  if (actStr) detSections.push(`<div><div class="det-sec-title">实际输出</div>${{renderSmartBlock(actStr)}}</div>`);
  if (errStr) detSections.push(`<div><div class="det-sec-title" style="color:#b91c1c">错误信息</div><pre class="det-pre" style="color:#991b1b;background:#fff8f8;border-color:#fecaca">${{esc(errStr)}}</pre></div>`);
  const colSpan = showFlowCols ? 10 : 7;
  const detRow = hasDet
    ? `<tr id="${{detId}}" class="det-row" style="display:none"><td colspan="${{colSpan}}"><div class="det-box">${{detSections.join('')}}</div></td></tr>`
    : '';
  const flowCols = showFlowCols
    ? `<td style="white-space:nowrap">${{esc(c.cat)}}</td><td><div class="clamp-2" title="${{esc(c.flow_name)}}">${{esc(c.flow_name)}}</div></td>`
    : '';
  const tailLink = showFlowCols ? `<td style="white-space:nowrap"><a href="${{esc(c.report_url)}}" target="_blank">详细报告 ↗</a></td>` : '';
  return `<tr class="${{c.status==='fail'?'row-fail':(c.status==='skip'?'row-skip':'')}}">
    <td class="num muted">${{esc(c.step_no)}}</td>
    ${{flowCols}}
    <td><div class="clamp-2" title="${{esc(c.label)}}"><b>${{esc(c.label)}}</b></div></td>
    <td class="mono" style="white-space:normal;word-break:break-word;min-width:104px">${{esc(c.expected || '—')}}</td>
    <td>${{actHtml}}</td>
    <td style="white-space:nowrap">${{stMap[c.status] || esc(c.status)}}</td>
    <td class="num">${{c.duration_ms}}ms</td>
    <td>${{errHtml}}</td>
    ${{tailLink}}
  </tr>${{detRow}}`;
}}

function renderGrouped() {{
  const wrap = document.getElementById('groupedWrap');
  const stBadgeMap = {{
    pass: "<span class='badge pass'>通过</span>",
    fail: "<span class='badge fail'>失败</span>",
    warn: "<span class='badge warn'>异常</span>",
    none: "<span class='badge none'>未执行</span>",
  }};
  const matched = FLOWS.filter(f => {{
    if (S.cat !== 'all' && f.category !== S.cat) return false;
    if (S.st === 'pass' && f.status !== 'pass') return false;
    if (S.st === 'fail' && f.status !== 'fail' && f.status !== 'warn') return false;
    if (S.st === 'none' && f.status !== 'none') return false;
    if (S.q) {{
      const fMatch = `${{f.category}} ${{f.name}} ${{f.id}}`.toLowerCase().includes(S.q);
      const sMatch = (CASES_BY_FLOW[f.id] || []).some(c => `${{c.label}} ${{c.expected}} ${{c.actual}} ${{c.error}}`.toLowerCase().includes(S.q));
      if (!fMatch && !sMatch) return false;
    }}
    return true;
  }});
  document.getElementById('caseCount').textContent = `共 ${{matched.length}} 个流程`;
  wrap.innerHTML = matched.map((f, fi) => {{
    const allSteps = CASES_BY_FLOW[f.id] || [];
    const filteredSteps = S.q && !`${{f.category}} ${{f.name}} ${{f.id}}`.toLowerCase().includes(S.q)
      ? allSteps.filter(c => `${{c.label}} ${{c.expected}} ${{c.actual}} ${{c.error}}`.toLowerCase().includes(S.q))
      : allSteps;
    const isOpen = OPEN_FLOWS.has(f.id) || (!!S.q && filteredSteps.length > 0);
    const pCnt = allSteps.filter(c => c.status === 'pass').length;
    const fCnt = allSteps.filter(c => c.status === 'fail').length;
    const sCnt = allSteps.filter(c => c.status === 'skip').length;
    const showAll = SHOW_ALL_STEPS.has(f.id) || !!S.q;
    let bodyHtml = '';
    if (isOpen) {{
      if (!allSteps.length) {{
        bodyHtml = `<div class="fg-body muted" style="font-size:12px">该流程尚未执行，无步骤记录。</div>`;
      }} else {{
        const failedSteps = filteredSteps.filter(c => c.status === 'fail');
        const MAX_INLINE = 25;
        let visible = filteredSteps;
        let notice = '';
        if (!showAll && filteredSteps.length > MAX_INLINE) {{
          const headSteps = filteredSteps.filter(c => c.status !== 'fail').slice(0, 10);
          visible = [...failedSteps, ...headSteps];
          notice = `<span>默认显示失败步 (${{failedSteps.length}}) 与前 10 步，其余 ${{filteredSteps.length - visible.length}} 步为重复/通过项</span><button class="mini-btn" onclick="toggleFlowShowAll('${{esc(f.id)}}', event)">展开全部 ${{filteredSteps.length}} 步</button>`;
        }} else if (filteredSteps.length > MAX_INLINE) {{
          notice = `<span>已展开全部 ${{filteredSteps.length}} 步</span><button class="mini-btn" onclick="toggleFlowShowAll('${{esc(f.id)}}', event)">收起至摘要</button>`;
        }}
        const sumBar = `<div class="fg-sum-bar"><span>共 <b>${{allSteps.length}}</b> 步 · 通过 <b class="pass-txt">${{pCnt}}</b> · 失败 <b class="fail-txt">${{fCnt}}</b> · 跳过 ${{sCnt}}</span><span style="display:inline-flex;align-items:center;gap:8px">${{notice}}</span></div>`;
        const rowsHtml = visible.map((c, si) => _buildStepRowHtml(c, `gdet_${{fi}}_${{si}}`, false)).join('');
        bodyHtml = `<div class="fg-body">${{sumBar}}<div style="overflow-x:auto;border:1px solid #e4e4e7;border-radius:8px"><table class="case-table" style="min-width:920px"><thead><tr><th class="num" style="width:42px">#</th><th style="min-width:190px">步骤 / 子用例</th><th style="min-width:104px">期望</th><th style="min-width:175px">实际输出</th><th style="width:62px">状态</th><th class="num" style="width:72px">耗时</th><th style="min-width:175px">错误信息</th></tr></thead><tbody>${{rowsHtml}}</tbody></table></div></div>`;
      }}
    }}
    const trendHtml = (f.trend_cls === 'fixed' || f.trend_cls === 'regressed' || f.trend_cls === 'fail')
      ? `<span class="trend ${{f.trend_cls}}">${{esc(f.trend_lbl)}}</span>` : '';
    const linkHtml = f.report_url
      ? `<a href="${{esc(f.report_url)}}" target="_blank" onclick="event.stopPropagation()">详细报告 ↗</a>` : '<span class="muted">—</span>';
    return `<div class="fg-card ${{f.status === 'fail' ? 'fg-fail' : ''}}">
      <div class="fg-head" onclick="toggleFlowCard('${{esc(f.id)}}')">
        <div class="fg-title">
          <span class="fg-caret">${{isOpen ? '▾' : '▸'}}</span>
          ${{stBadgeMap[f.status] || ''}}
          <b>${{esc(f.name)}}</b>
          <span class="tag">${{esc(f.category)}}</span>
          ${{f.destructive ? '<span class="tag danger">破坏性</span>' : ''}}
          ${{trendHtml}}
        </div>
        <div class="fg-meta">
          <span class="mono">${{allSteps.length ? `${{f.passed}}/${{f.total}} 通过` : '未执行'}}</span>
          <span class="mono">${{allSteps.length ? `${{f.duration_ms}}ms` : ''}}</span>
          <span class="muted mono">${{esc(f.when)}}</span>
          ${{linkHtml}}
        </div>
      </div>
      ${{bodyHtml}}
    </div>`;
  }}).join('') || '<div class="muted" style="text-align:center;padding:24px">无匹配的流程</div>';
}}

function renderCases() {{
  const list = getFiltered();
  const totalPages = Math.max(1, Math.ceil(list.length / S.size));
  if (S.page < 1) S.page = 1;
  if (S.page > totalPages) S.page = totalPages;
  const start = (S.page - 1) * S.size;
  const pageRows = list.slice(start, start + S.size);
  document.getElementById('caseCount').textContent = `共 ${{list.length}} 条`;
  document.getElementById('pagerInfo').textContent = `第 ${{S.page}} / ${{totalPages}} 页`;
  document.getElementById('btnPrev').disabled = S.page <= 1;
  document.getElementById('btnNext').disabled = S.page >= totalPages;
  document.getElementById('caseTbody').innerHTML = pageRows.map((c, i) => _buildStepRowHtml(c, `cdet_${{i}}`, true)).join('') || '<tr><td colspan="10" style="text-align:center;color:#71717a;padding:24px">无匹配的测试用例</td></tr>';
}}
</script>
</body>
</html>"""
