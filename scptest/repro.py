# -*- coding: utf-8 -*-
"""
统一 1:1 可复现证据包 (Repro Bundle) 管理
每个运行落盘 runs/<YYYYMMDD_HHMMSS>_<kind>_<tag>/：
  - manifest.json              环境指纹（命令、机型、固件、设备号、时间、OS）
  - summary.json               结构化汇总（供 Agent / CI 读取）
  - config_snapshot_before.json / config_snapshot_after.json / config_diff.json
  - steps.jsonl                逐步流水（含 tx_hex / rx_hex / actual / expected / duration_ms）
  - device_logs.log            0x001F 主动上报日志
  - extra_data.json            模块专属数据（如 03 压测时序点、06 KPI 分组对比/退化清单）
  - replay.cmd                 一键复现命令
  - report.html                独立离线 HTML 数据图报告（零 CDN）
"""
from __future__ import annotations

import json
import platform
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .protocol import ROOT_DIR

RUNS_DIR = ROOT_DIR / "runs"


def create_run_dir(kind: str, tag: str = "") -> tuple[str, Path]:
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_tag = re.sub(r"[^0-9A-Za-z_\-\u4e00-\u9fa5]+", "_", tag).strip("_")
    name = f"{ts}_{kind}" + (f"_{safe_tag}" if safe_tag else "")
    rdir = RUNS_DIR / name
    suffix = 2
    while rdir.exists():
        rdir = RUNS_DIR / f"{name}_{suffix}"
        suffix += 1
    rdir.mkdir(parents=True, exist_ok=True)
    return rdir.name, rdir


def compute_diff(before: dict[str, str], after: dict[str, str]) -> list[dict[str, Any]]:
    diff = []
    for k in sorted(set(before.keys()) | set(after.keys())):
        if before.get(k) != after.get(k):
            diff.append({"alias": k, "before": before.get(k), "after": after.get(k)})
    return diff


def write_bundle(
    run_id: str,
    run_dir: Path,
    kind: str,
    command_line: str,
    identity: dict[str, str],
    host: str,
    port: int,
    is_mock: bool,
    before_snap: dict[str, str],
    after_snap: dict[str, str],
    steps: list[dict[str, Any]],
    device_logs: list[str],
    summary: dict[str, Any],
    extra_data: dict[str, Any] | None = None,
    html_report: str = "",
    profile_snapshot: dict[str, Any] | None = None,
    interface_version: str = "",
) -> dict[str, Any]:
    import yaml as _yaml
    diff = compute_diff(before_snap, after_snap)
    manifest = {
        "run_id": run_id,
        "kind": kind,
        "finished_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "host": host,
        "port": port,
        "is_mock": is_mock,
        "os": platform.platform(),
        "command": command_line,
        "profile_id": (profile_snapshot or {}).get("id", ""),
        "profile_name": (profile_snapshot or {}).get("name", ""),
        "interface_version": interface_version,
        **identity,
    }
    summary = {**summary, "config_changed_count": len(diff)}

    (run_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    (run_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    (run_dir / "config_snapshot_before.json").write_text(json.dumps(before_snap, ensure_ascii=False, indent=2), encoding="utf-8")
    (run_dir / "config_snapshot_after.json").write_text(json.dumps(after_snap, ensure_ascii=False, indent=2), encoding="utf-8")
    (run_dir / "config_diff.json").write_text(json.dumps(diff, ensure_ascii=False, indent=2), encoding="utf-8")
    (run_dir / "steps.jsonl").write_text(
        "\n".join(json.dumps(s, ensure_ascii=False) for s in steps) + ("\n" if steps else ""),
        encoding="utf-8",
    )
    (run_dir / "device_logs.log").write_text("\n".join(device_logs), encoding="utf-8")
    if profile_snapshot is not None:
        (run_dir / "profile_snapshot.yaml").write_text(
            _yaml.safe_dump(profile_snapshot, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
    if extra_data is not None:
        (run_dir / "extra_data.json").write_text(json.dumps(extra_data, ensure_ascii=False, indent=2), encoding="utf-8")
    (run_dir / "replay.cmd").write_text(f"{command_line}\n", encoding="utf-8")
    if html_report:
        (run_dir / "report.html").write_text(html_report, encoding="utf-8")

    return {
        "run_id": run_id,
        "kind": kind,
        "repro_dir": str(run_dir),
        "report_html": str(run_dir / "report.html") if html_report else "",
        "manifest": manifest,
        "summary": summary,
        "config_diff_count": len(diff),
    }


def list_records() -> list[dict[str, Any]]:
    if not RUNS_DIR.is_dir():
        return []
    out = []
    for d in sorted(RUNS_DIR.iterdir(), reverse=True):
        if not d.is_dir():
            continue
        mp = d / "manifest.json"
        sp = d / "summary.json"
        if not mp.is_file():
            continue
        try:
            m = json.loads(mp.read_text(encoding="utf-8"))
            s = json.loads(sp.read_text(encoding="utf-8")) if sp.is_file() else {}
            out.append({
                "run_id": d.name,
                "kind": m.get("kind", ""),
                "profile_id": m.get("profile_id", ""),
                "profile_name": m.get("profile_name", ""),
                "interface_version": m.get("interface_version", ""),
                "fw_version": m.get("fw_version", ""),
                "host": m.get("host", ""),
                "is_mock": m.get("is_mock", False),
                "finished_at": m.get("finished_at", ""),
                "passed": s.get("overall_passed", s.get("failed", 0) == 0),
                "summary": s,
                "has_report": (d / "report.html").is_file(),
                "has_profile": (d / "profile_snapshot.yaml").is_file(),
            })
        except Exception:
            pass
    return out


def load_record(run_id: str) -> dict[str, Any] | None:
    import yaml as _yaml
    d = RUNS_DIR / run_id
    if not d.is_dir() or d.resolve().parent != RUNS_DIR.resolve():
        return None
    def _rj(name: str, default: Any):
        p = d / name
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else default
    steps = []
    sp = d / "steps.jsonl"
    if sp.is_file():
        for ln in sp.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                try:
                    steps.append(json.loads(ln))
                except Exception:
                    pass
    ps_path = d / "profile_snapshot.yaml"
    profile_snap = _yaml.safe_load(ps_path.read_text(encoding="utf-8")) if ps_path.is_file() else None
    logs = (d / "device_logs.log").read_text(encoding="utf-8", errors="replace") if (d / "device_logs.log").is_file() else ""
    replay_cmd = (d / "replay.cmd").read_text(encoding="utf-8", errors="replace").strip() if (d / "replay.cmd").is_file() else ""
    return {
        "run_id": run_id,
        "manifest": _rj("manifest.json", {}),
        "summary": _rj("summary.json", {}),
        "config_diff": _rj("config_diff.json", []),
        "profile_snapshot": profile_snap,
        "steps": steps,
        "device_logs": logs,
        "replay_cmd": replay_cmd,
        "extra_data": _rj("extra_data.json", None),
        "has_report": (d / "report.html").is_file(),
    }


def eval_expect(op: str, expect_val: str, ok: bool, actual: str) -> tuple[bool, str]:
    import re as _re
    op = (op or "ok").strip()
    if op == "ok":
        return ok, "" if ok else f"期望成功，实际失败: {actual}"
    if op == "fail":
        return (not ok), "" if not ok else f"期望拒绝非法输入，实际返回成功: {actual}"
    if not ok:
        return False, f"操作失败无法断言({op}): {actual}"
    if op == "eq":
        p = actual.strip() == str(expect_val).strip()
        return p, "" if p else f"期望 '{expect_val}'，实际 '{actual}'"
    if op == "neq":
        p = actual.strip() != str(expect_val).strip()
        return p, "" if p else f"期望不等于 '{expect_val}'，实际 '{actual}'"
    if op == "contains":
        p = str(expect_val) in actual
        return p, "" if p else f"期望包含 '{expect_val}'，实际 '{actual}'"
    if op == "not_empty":
        p = bool(actual.strip())
        return p, "" if p else "期望非空，实际为空"
    if op == "regex":
        try:
            p = bool(_re.search(str(expect_val), actual))
            return p, "" if p else f"正则 '{expect_val}' 未匹配 '{actual}'"
        except _re.error as e:
            return False, f"断言正则非法: {e}"
    if op == "range":
        try:
            lo_s, hi_s = str(expect_val).split(",", 1)
            lo, hi = float(lo_s.strip()), float(hi_s.strip())
            num = float(actual.strip())
            p = lo <= num <= hi
            return p, "" if p else f"期望区间 [{lo}, {hi}]，实际 {num}"
        except Exception as e:
            return False, f"区间断言解析失败: {e}"
    return False, f"未知断言符: {op}"


def make_step_rec(
    step_no: int,
    action: str,
    target: str,
    value: str,
    expect_op: str,
    expect_val: str,
    ok: bool,
    actual: str,
    passed: bool,
    error: str,
    duration_ms: float,
    tx_hex: str = "",
    rx_hex: str = "",
    note: str = "",
) -> dict[str, Any]:
    return {
        "step_no": step_no,
        "timestamp": datetime.now().strftime("%H:%M:%S.%f")[:-3],
        "action": action,
        "target": target,
        "value": value,
        "expect_op": expect_op,
        "expect_val": expect_val,
        "ok": ok,
        "actual": actual,
        "passed": passed,
        "error": error,
        "duration_ms": round(duration_ms, 2),
        "tx_hex": tx_hex,
        "rx_hex": rx_hex,
        "note": note,
    }
