# -*- coding: utf-8 -*-
"""
通用结果监听器插件：
  - ReproBundleListener  — 本地 1:1 复现包归档（JSON/YAML/JSONL）
  - HtmlReportListener   — 离线单文件 HTML 通用报告（零 CDN、软硬件通用）
"""
from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

import yaml

from ..core.contracts import Metric, ResultListener
from ..core.registry import PluginRegistry
from ..core.storage import LocalFileStorage, StorageBackend
from ..protocol import ROOT_DIR


class ReproBundleListener(ResultListener):
    listener_id = "repro_bundle"

    def __init__(self, storage: StorageBackend | None = None, project_id: str = "default") -> None:
        self.storage = storage or LocalFileStorage(ROOT_DIR)
        self.project_id = project_id
        self._run_dir: Path | None = None
        self._steps: list[dict[str, Any]] = []
        self._metrics: list[dict[str, Any]] = []
        self._logs: list[str] = []
        self._manifest: dict[str, Any] = {}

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
        self._steps.append(record)

    def on_metric(self, run_id: str, metric: Metric, step_no: int) -> None:
        self._metrics.append({"step_no": step_no, **metric.to_dict()})

    def on_attachment(self, run_id: str, step_no: int, attachment: Any) -> str | None:
        if not self._run_dir:
            return None
        import re
        safe_name = re.sub(r"[^0-9A-Za-z._\-]+", "_", str(attachment.name or "file.bin")).strip("_") or "file.bin"
        fdir = self._run_dir / "files"
        fdir.mkdir(parents=True, exist_ok=True)
        fname = f"step_{step_no}_{safe_name}"
        target = fdir / fname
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
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (self._run_dir / "config_diff.json").write_text(
            json.dumps(diff, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (self._run_dir / "steps.jsonl").write_text(
            "\n".join(json.dumps(s, ensure_ascii=False) for s in self._steps) + ("\n" if self._steps else ""),
            encoding="utf-8",
        )
        if self._metrics:
            (self._run_dir / "metrics.jsonl").write_text(
                "\n".join(json.dumps(m, ensure_ascii=False) for m in self._metrics) + "\n",
                encoding="utf-8",
            )
        if self._logs:
            (self._run_dir / "device_logs.log").write_text("\n".join(self._logs), encoding="utf-8")
        if extra:
            (self._run_dir / "extra_data.json").write_text(
                json.dumps(extra, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        cmd = str(self._manifest.get("command") or "")
        if cmd:
            (self._run_dir / "replay.cmd").write_text(cmd + "\n", encoding="utf-8")
        return {"repro_dir": str(self._run_dir)}


class HtmlReportListener(ResultListener):
    """通用离线 HTML 报告监听器（零 CDN，支持任意软硬件步骤与指标）。"""
    listener_id = "html_report"

    def __init__(self, storage: StorageBackend | None = None, project_id: str = "default") -> None:
        self.storage = storage or LocalFileStorage(ROOT_DIR)
        self.project_id = project_id
        self._run_dir: Path | None = None
        self._manifest: dict[str, Any] = {}
        self._steps: list[dict[str, Any]] = []
        self._metrics: list[dict[str, Any]] = []

    def on_run_start(self, run_id: str, manifest: dict[str, Any], plan_snapshot: dict[str, Any]) -> None:
        self._run_dir = self.storage.create_run_dir(run_id, self.project_id)
        self._manifest = dict(manifest)
        self._steps.clear()
        self._metrics.clear()

    def on_step_end(self, run_id: str, record: dict[str, Any]) -> None:
        self._steps.append(record)

    def on_metric(self, run_id: str, metric: Metric, step_no: int) -> None:
        self._metrics.append({"step_no": step_no, **metric.to_dict()})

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
        badge = "pass" if ok else "fail"
        step_rows = "".join(
            f"<tr><td class='mono'>{s['step_no']}</td>"
            f"<td><span class='tag'>{html.escape(s.get('branch') or 'main')}</span> <b>{html.escape(s['label'])}</b>"
            f"<div class='muted mono'>{html.escape(s['node_id'])} · {html.escape(s['action'])}</div></td>"
            f"<td class='mono'>{html.escape(str(s.get('actual', ''))[:120])}</td>"
            f"<td><span class='{'pass' if s['passed'] else 'fail'}'>{'PASS' if s['passed'] else 'FAIL'}</span></td>"
            f"<td class='mono'>{s['duration_ms']}ms</td>"
            f"<td style='color:#b91c1c'>{html.escape(s.get('error', ''))}</td></tr>"
            for s in self._steps
        ) or "<tr><td colspan='6' class='muted'>无执行步骤</td></tr>"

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

        doc = f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><title>测试报告 {html.escape(run_id)}</title>
<style>
body{{font-family:system-ui,-apple-system,"Microsoft YaHei",sans-serif;background:#f6f7f9;color:#0f172a;margin:0;padding:24px;font-size:13px}}
.wrap{{max-width:1240px;margin:0 auto}}.card{{background:#fff;border:1px solid #eaedf1;border-radius:10px;padding:18px 20px;margin-bottom:14px}}
table{{width:100%;border-collapse:collapse;font-size:12.5px}}th,td{{border-bottom:1px solid #eaedf1;padding:9px 10px;text-align:left;vertical-align:top}}
th{{color:#64748b;font-weight:500;font-size:11.5px}}.mono{{font-family:Consolas,monospace;font-size:12px}}.muted{{color:#8a94a6;font-size:11.5px}}
.pass{{background:#ecfdf5;color:#047857;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600}}
.fail{{background:#fef2f2;color:#b91c1c;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600}}
.tag{{background:#f1f5f9;color:#475569;padding:1px 6px;border-radius:4px;font-size:11px}}
</style></head><body><div class="wrap">
<div class="card"><h1 style="margin:0 0 6px;font-size:18px">{html.escape(str(self._manifest.get('plan_name', run_id)))} <span class="{badge}">{'PASS' if ok else 'FAIL'}</span></h1>
<div class="muted">模式：{html.escape(str(self._manifest.get('mode', 'once')))} · 通过 {summary.get('passed', 0)}/{summary.get('total', 0)} ({summary.get('pass_rate', 0)}%) · 耗时 {summary.get('duration_ms', 0)}ms · 项目 {html.escape(str(self._manifest.get('project_id', 'default')))}</div></div>
<div class="card"><h3 style="margin:0 0 8px;font-size:14px">步骤明细</h3><table><thead><tr><th>#</th><th>步骤</th><th>实际输出</th><th>结果</th><th>耗时</th><th>错误</th></tr></thead><tbody>{step_rows}</tbody></table></div>
<div class="card"><h3 style="margin:0 0 8px;font-size:14px">测量指标 (Measurements)</h3><table><thead><tr><th>步骤#</th><th>指标名</th><th>值</th></tr></thead><tbody>{metric_rows}</tbody></table></div>
<div class="card"><h3 style="margin:0 0 8px;font-size:14px">状态变更 Diff</h3><table><thead><tr><th>资源</th><th>键</th><th>运行前</th><th>运行后</th></tr></thead><tbody>{diff_rows}</tbody></table></div>
</div></body></html>"""
        out = self._run_dir / "report.html"
        out.write_text(doc, encoding="utf-8")
        return {"report_html": str(out)}


def register(registry: PluginRegistry) -> None:
    registry.register_listener_factory("repro_bundle", ReproBundleListener)
    registry.register_listener_factory("html_report", HtmlReportListener)
