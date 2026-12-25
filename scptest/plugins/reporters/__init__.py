# -*- coding: utf-8 -*-
"""
通用结果监听器插件：
  - ReproBundleListener  — 本地 1:1 复现包归档（JSON/YAML/增量 JSONL、防同名附件覆盖）
  - HtmlReportListener   — 离线单文件 HTML 通用报告（零 CDN、树形展开子步骤、期望/实际对照、内联截图缩略图、正反对照统计）
"""
from __future__ import annotations

import html
import json
import re
import threading
from pathlib import Path
from typing import Any

from .charts import extract_charts, render_charts_section

import yaml

from ...core.assertions import default_root_dir
from ...core.contracts import Metric, ResultListener
from ...core.registry import PluginRegistry
from ...core.storage import LocalFileStorage, StorageBackend


class ReproBundleListener(ResultListener):
    listener_id = "repro_bundle"

    def __init__(self, storage: StorageBackend | None = None, project_id: str = "default") -> None:
        self.storage = storage or LocalFileStorage(default_root_dir())
        self.project_id = project_id
        self._run_dir: Path | None = None
        self._steps: list[dict[str, Any]] = []
        self._metrics: list[dict[str, Any]] = []
        self._logs: list[str] = []
        self._manifest: dict[str, Any] = {}
        self._lock = threading.RLock()

    def on_run_start(self, run_id: str, manifest: dict[str, Any], plan_snapshot: dict[str, Any]) -> None:
        self._run_dir = self.storage.create_run_dir(run_id, self.project_id)
        self._manifest = dict(manifest)
        self._steps.clear()
        self._metrics.clear()
        self._logs.clear()
        (self._run_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (self._run_dir / "plan_snapshot.yaml").write_text(
            yaml.safe_dump(plan_snapshot, allow_unicode=True, sort_keys=False), encoding="utf-8"
        )

    def on_step_end(self, run_id: str, record: dict[str, Any]) -> None:
        with self._lock:
            self._steps.append(record)
            if self._run_dir:
                with (self._run_dir / "steps.jsonl").open("a", encoding="utf-8") as f:
                    f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")

    def on_metric(self, run_id: str, metric: Metric, step_no: int) -> None:
        self._metrics.append({"step_no": step_no, **metric.to_dict()})

    def on_attachment(self, run_id: str, step_no: int, attachment: Any) -> str | None:
        if not self._run_dir:
            return None
        safe_name = re.sub(r"[^0-9A-Za-z._\-]+", "_", str(attachment.name or "file.bin")).strip("_") or "file.bin"
        fdir = self._run_dir / "files"
        fdir.mkdir(parents=True, exist_ok=True)
        fname = f"step_{step_no}_{safe_name}"
        target = fdir / fname
        if target.exists():
            stem, suf = Path(safe_name).stem, Path(safe_name).suffix
            idx = 2
            while True:
                fname = f"step_{step_no}_{stem}_{idx}{suf}"
                target = fdir / fname
                if not target.exists():
                    break
                idx += 1
        if isinstance(attachment.content, bytes):
            target.write_bytes(attachment.content)
        else:
            target.write_text(str(attachment.content), encoding="utf-8")
        return f"files/{fname}"

    def on_log(self, run_id: str, channel: str, message: str) -> None:
        self._logs.append(f"[{channel}] {message}")

    def on_run_end(
        self,
        run_id: str,
        summary: dict[str, Any],
        diff: list[dict[str, Any]],
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        if not self._run_dir:
            return None
        (self._run_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
        )
        (self._run_dir / "config_diff.json").write_text(
            json.dumps(diff, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
        )
        (self._run_dir / "steps.jsonl").write_text(
            "\n".join(json.dumps(s, ensure_ascii=False, default=str) for s in self._steps)
            + ("\n" if self._steps else ""),
            encoding="utf-8",
        )
        if self._metrics:
            (self._run_dir / "metrics.jsonl").write_text(
                "\n".join(json.dumps(m, ensure_ascii=False, default=str) for m in self._metrics) + "\n",
                encoding="utf-8",
            )
        if self._logs:
            (self._run_dir / "device_logs.log").write_text("\n".join(self._logs), encoding="utf-8")
        if extra:
            (self._run_dir / "extra_data.json").write_text(
                json.dumps(extra, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
            )
        cmd = str(self._manifest.get("command") or "")
        if cmd:
            (self._run_dir / "replay.cmd").write_text(cmd + "\n", encoding="utf-8")
        return {"repro_dir": str(self._run_dir)}


class HtmlReportListener(ResultListener):
    """通用离线 HTML 报告监听器（零 CDN、树形子步骤展开、期望/实际对照、内联 PNG 缩略图、正反对照统计）。"""
    listener_id = "html_report"

    def __init__(self, storage: StorageBackend | None = None, project_id: str = "default") -> None:
        self.storage = storage or LocalFileStorage(default_root_dir())
        self.project_id = project_id
        self._run_dir: Path | None = None
        self._manifest: dict[str, Any] = {}
        self._steps: list[dict[str, Any]] = []
        self._metrics: list[dict[str, Any]] = []
        self._logs: list[str] = []
        self._lock = threading.RLock()

    def on_run_start(self, run_id: str, manifest: dict[str, Any], plan_snapshot: dict[str, Any]) -> None:
        with self._lock:
            self._run_dir = self.storage.create_run_dir(run_id, self.project_id)
            self._manifest = dict(manifest)
            self._steps.clear()
            self._metrics.clear()
            self._logs.clear()

    def on_step_end(self, run_id: str, record: dict[str, Any]) -> None:
        with self._lock:
            self._steps.append(record)

    def on_metric(self, run_id: str, metric: Metric, step_no: int) -> None:
        with self._lock:
            self._metrics.append({"step_no": step_no, **metric.to_dict()})

    def on_log(self, run_id: str, channel: str, message: str) -> None:
        with self._lock:
            self._logs.append(f"[{channel}] {message}")

    def on_run_end(
        self,
        run_id: str,
        summary: dict[str, Any],
        diff: list[dict[str, Any]],
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        if not self._run_dir:
            return None
        ok = bool(summary.get("overall_passed"))
        status_label = str(summary.get("status") or ("passed" if ok else "failed")).upper()
        badge = "pass" if ok else "fail"

        def _extract_expected(s: dict[str, Any]) -> str:
            meta = s.get("meta") or {}
            if isinstance(meta, dict) and meta.get("expected") not in (None, ""):
                return str(meta["expected"])
            p = s.get("params") or {}
            if isinstance(p, dict):
                if p.get("expect_reject"):
                    return "拒绝(保持原值)"
                if p.get("expect_no_reply"):
                    return "无返回"
                if p.get("expected") not in (None, ""):
                    op = str(p.get("expect_op") or "eq")
                    return f"{op}: {p['expected']}"
                if p.get("max_ratio") not in (None, ""):
                    return f"{p.get('color', '')} ≤ {float(p['max_ratio'])*100:.2f}%"
                if p.get("min_ratio") not in (None, ""):
                    return f"{p.get('color', '')} ≥ {float(p['min_ratio'])*100:.2f}%"
                if p.get("expect_changed") is True and p.get("min_diff_ratio") not in (None, ""):
                    return f"变化 ≥ {float(p['min_diff_ratio'])*100:.2f}%"
            return ""

        def _extract_role(s: dict[str, Any]) -> str:
            meta = s.get("meta") or {}
            p = s.get("params") or {}
            role = ""
            if isinstance(meta, dict) and meta.get("control_role"):
                role = str(meta["control_role"])
            elif isinstance(p, dict) and p.get("control_role"):
                role = str(p["control_role"])
            elif isinstance(p, dict) and p.get("expect_reject"):
                role = "negative"
            elif isinstance(p, dict) and p.get("expected") == "NR":
                role = "negative"
            return role.strip().lower()

        def _fmt_meta(s: dict[str, Any]) -> str:
            parts: list[str] = []
            thumbs: list[str] = []
            meta = s.get("meta") or {}
            if isinstance(meta, dict) and meta.get("attempts", 1) > 1:
                parts.append(f"重试 {meta['attempts']} 次")
            for frel in s.get("saved_files") or []:
                esc = html.escape(str(frel))
                parts.append(f"<a href='{esc}' target='_blank'>{esc}</a>")
                if str(frel).lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                    thumbs.append(f"<a href='{esc}' target='_blank'><img class='thumb' src='{esc}' alt='{esc}'/></a>")
            out = f"<div class='muted'>{' · '.join(parts)}</div>" if parts else ""
            if thumbs:
                out += f"<div class='thumbs'>{''.join(thumbs)}</div>"
            return out

        def _display_label(s: dict[str, Any]) -> str:
            lbl = str(s.get("label") or s.get("action") or "")
            if "{{" not in lbl:
                return lbl
            params = s.get("params") if isinstance(s.get("params"), dict) else {}
            target = str(params.get("target") or params.get("attr") or "").strip()
            val = params.get("value")
            if target:
                if "{{alias}}" in lbl or "{{target}}" in lbl:
                    out = lbl.replace("{{alias}}", target).replace("{{target}}", target)
                    if val is not None and "{{value}}" in out:
                        out = out.replace("{{value}}", str(val))
                    if "{{" not in out:
                        return out
                return f"{target} ← {val}" if val is not None else target
            return lbl

        pos_cnt = 0
        neg_cnt = 0
        row_chunks: list[str] = []
        for s in self._steps:
            meta = s.get("meta") or {}
            is_child = isinstance(meta, dict) and bool(meta.get("parent_node"))
            role = _extract_role(s)
            if role == "positive":
                pos_cnt += 1
                role_html = "<span class='tag pos'>正对照</span>"
            elif role == "negative":
                neg_cnt += 1
                role_html = "<span class='tag neg'>反对照</span>"
            else:
                role_html = "<span class='muted'>—</span>"
            exp_text = _extract_expected(s)
            row_cls = " class='child-row'" if is_child else ""
            indent = "<span class='branch-line'>└─ </span>" if is_child else ""
            disp_lbl = _display_label(s)
            row_chunks.append(
                f"<tr{row_cls}><td class='mono'>{s['step_no']}</td>"
                f"<td>{indent}<span class='tag'>{html.escape(s.get('branch') or 'main')}</span> <b>{html.escape(disp_lbl)}</b>"
                f"<div class='muted mono'>{html.escape(s['node_id'])} · {html.escape(s['action'])}</div>{_fmt_meta(s)}</td>"
                f"<td>{role_html}</td>"
                f"<td class='mono'>{html.escape(exp_text[:100])}</td>"
                f"<td class='mono'>{html.escape(str(s.get('actual', ''))[:160])}</td>"
                f"<td><span class='{'pass' if s['passed'] else 'fail'}'>{'PASS' if s['passed'] else 'FAIL'}</span></td>"
                f"<td class='mono'>{s['duration_ms']}ms</td>"
                f"<td style='color:#b91c1c'>{html.escape(s.get('error', ''))}</td></tr>"
            )
        step_rows = "".join(row_chunks) or "<tr><td colspan='8' class='muted'>无执行步骤</td></tr>"

        metric_rows = "".join(
            f"<tr><td class='mono'>{m['step_no']}</td><td class='mono'>{html.escape(str(m['name']))}</td>"
            f"<td class='mono'>{html.escape(str(m['value']))} {html.escape(str(m.get('unit', '')))}</td></tr>"
            for m in self._metrics
        ) or "<tr><td colspan='3' class='muted'>无采集指标</td></tr>"

        diff_rows = "".join(
            f"<tr><td class='mono'>{html.escape(str(d.get('resource', 'default')))}</td>"
            f"<td class='mono'>{html.escape(str(d.get('key', '')))}</td>"
            f"<td class='mono'>{html.escape(str(d.get('before', '')))}</td>"
            f"<td class='mono'>{html.escape(str(d.get('after', '')))}</td></tr>"
            for d in diff
        ) or "<tr><td colspan='4' class='muted'>运行前后状态一致</td></tr>"

        logs_block = ""
        if self._logs:
            esc_logs = html.escape("\n".join(self._logs[-300:]))
            logs_block = f"<div class='card'><h3 style='margin:0 0 8px;font-size:14px'>运行日志</h3><pre class='mono' style='margin:0;white-space:pre-wrap'>{esc_logs}</pre></div>"

        td_banner = ""
        if summary.get("teardown_failed"):
            td_banner = "<div class='card' style='background:#fef2f2;border-color:#fecaca;color:#991b1b'><b>⚠ 清理阶段 (teardown) 存在失败：</b>目标环境可能残留测试脏数据，请检查下方标记为 <code>teardown</code> 的步骤。</div>"

        charts = extract_charts(self._steps, self._metrics, extra)
        charts_block = render_charts_section(charts)
        if charts:
            try:
                (self._run_dir / "charts.json").write_text(
                    json.dumps(charts, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
                )
            except Exception:
                pass

        ctrl_note = f"正对照 {pos_cnt} · 反对照 {neg_cnt}"
        doc = f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><title>测试报告 {html.escape(run_id)}</title>
<style>
body{{font-family:system-ui,-apple-system,"Microsoft YaHei",sans-serif;background:#f6f7f9;color:#0f172a;margin:0;padding:24px;font-size:13px}}
.wrap{{max-width:1360px;margin:0 auto}}.card{{background:#fff;border:1px solid #eaedf1;border-radius:10px;padding:18px 20px;margin-bottom:14px}}
table{{width:100%;border-collapse:collapse;font-size:12.5px}}th,td{{border-bottom:1px solid #eaedf1;padding:9px 10px;text-align:left;vertical-align:top}}
th{{color:#64748b;font-weight:500;font-size:11.5px}}.mono{{font-family:Consolas,monospace;font-size:12px}}.muted{{color:#8a94a6;font-size:11.5px}}
.pass{{background:#ecfdf5;color:#047857;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600}}
.fail{{background:#fef2f2;color:#b91c1c;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600}}
.tag{{background:#f1f5f9;color:#475569;padding:1px 6px;border-radius:4px;font-size:11px}}
.tag.pos{{background:#ecfdf5;color:#047857}}.tag.neg{{background:#fff7ed;color:#c2410c}}
.child-row td{{background:#fafbfc}}.branch-line{{color:#94a3b8;font-family:Consolas,monospace;margin-left:10px}}
.thumbs{{margin-top:6px;display:flex;gap:8px;flex-wrap:wrap}}.thumb{{max-height:58px;border:1px solid #cbd5e1;border-radius:4px;display:block}}
.charts-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(540px,1fr));gap:14px}}
.chart-card{{border:1px solid #e2e8f0;border-radius:8px;padding:12px 14px;background:#fcfdff}}
.chart-head{{display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:6px;font-size:12.5px}}
.chart-legends{{display:flex;gap:10px;flex-wrap:wrap;font-size:11px;color:#475569}}
.chart-leg{{display:inline-flex;align-items:center;gap:4px}}.chart-leg i{{width:9px;height:9px;border-radius:2px;display:inline-block}}
.chart-svg{{width:100%;height:auto;display:block}}.chart-summary{{margin-top:6px;font-size:11px;color:#475569;background:#f8fafc;padding:5px 8px;border-radius:4px}}
</style></head><body><div class="wrap">
<div class="card"><h1 style="margin:0 0 6px;font-size:18px">{html.escape(str(self._manifest.get('plan_name', run_id)))} <span class="{badge}">{html.escape(status_label)}</span></h1>
<div class="muted">模式：{html.escape(str(self._manifest.get('mode', 'once')))} · 通过 {summary.get('passed', 0)}/{summary.get('total', 0)} ({summary.get('pass_rate', 0)}%) · {ctrl_note} · 耗时 {summary.get('duration_ms', 0)}ms · 项目 {html.escape(str(self._manifest.get('project_id', 'default')))}</div></div>
{td_banner}
{charts_block}
<div class="card"><h3 style="margin:0 0 8px;font-size:14px">步骤与子用例明细</h3><table><thead><tr><th>#</th><th>步骤 / 子用例</th><th>对照</th><th>期望</th><th>实际输出</th><th>结果</th><th>耗时</th><th>错误</th></tr></thead><tbody>{step_rows}</tbody></table></div>
<div class="card"><h3 style="margin:0 0 8px;font-size:14px">测量指标 (Measurements)</h3><table><thead><tr><th>步骤#</th><th>指标名</th><th>值</th></tr></thead><tbody>{metric_rows}</tbody></table></div>
<div class="card"><h3 style="margin:0 0 8px;font-size:14px">状态变更 Diff</h3><table><thead><tr><th>资源</th><th>键</th><th>运行前</th><th>运行后</th></tr></thead><tbody>{diff_rows}</tbody></table></div>
{logs_block}
</div></body></html>"""
        out = self._run_dir / "report.html"
        out.write_text(doc, encoding="utf-8")
        return {"report_html": str(out)}


PACK_META = {
    "id": "reporters",
    "name": "报告与复现包",
    "description": "离线 HTML 报告、JSONL 步骤记录与 1:1 复现包归档（基础能力）",
    "locked": True,
    "order": 2,
}


def register(registry: PluginRegistry) -> None:
    registry.register_listener_factory("repro_bundle", ReproBundleListener)
    registry.register_listener_factory("html_report", HtmlReportListener)
