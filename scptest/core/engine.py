# -*- coding: utf-8 -*-
"""
通用执行引擎（零硬件/协议耦合，生产级核心）
融合 Robot Framework 关键字执行与 OpenTAP TestPlan 编排：
  - 支持 DAG 节点图（nodes + edges）与线性步骤列表（steps）
  - 支持 3 种通用运行策略：once / repeat / dataset
  - 支持步骤级超时（timeout_s）、重试（retry / retry_delay_ms）、失败策略（on_error: continue | stop）
  - 支持图级 loop 节点（body / done 端口）与最大步数保护（max_steps）
  - 支持 params_schema 必填参数校验
  - 保证所有 ResourcePlugin 在 finally 中执行 disconnect() 清理
"""
from __future__ import annotations

import concurrent.futures
import platform
import re
import statistics
import threading
import time
from datetime import datetime
from typing import Any

from .context import RunContext
from .contracts import Metric, ResourcePlugin, ResultListener, StepResult
from .registry import PluginRegistry, get_default_registry
from .storage import compute_content_hash

DEFAULT_MAX_STEPS = 500
DEFAULT_MAX_LOOPS = 200


def _diff_snapshots(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    diff = []
    for k in sorted(set(before.keys()) | set(after.keys())):
        if before.get(k) != after.get(k):
            diff.append({"key": k, "before": before.get(k), "after": after.get(k)})
    return diff


def _normalize_graph(plan: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """统一将线性 steps 转换为 nodes + edges。"""
    if plan.get("nodes"):
        return list(plan["nodes"]), list(plan.get("edges") or [])
    steps = plan.get("steps") or []
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, str]] = []
    prev_id = ""
    for i, st in enumerate(steps, 1):
        nid = str(st.get("id") or f"n{i}")
        node: dict[str, Any] = {
            "id": nid,
            "action": st["action"],
            "label": st.get("label") or st["action"],
            "params": st.get("params") or {},
            "save_as": st.get("save_as") or "",
            "resource": st.get("resource") or "",
        }
        for k in ("timeout_s", "retry", "retry_delay_ms", "on_error"):
            if k in st:
                node[k] = st[k]
        nodes.append(node)
        if prev_id:
            edges.append({"from": prev_id, "to": nid, "port": "out"})
        prev_id = nid
    return nodes, edges


def _validate_required_params(schema: dict[str, Any], params: dict[str, Any]) -> str:
    required = schema.get("required") or []
    missing = [k for k in required if k not in params or params[k] is None or params[k] == ""]
    if missing:
        return f"缺少必填参数: {', '.join(missing)}"
    return ""


def _exec_with_timeout(fn, timeout_s: float | None) -> StepResult:
    if not timeout_s or timeout_s <= 0:
        return fn()
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        fut = pool.submit(fn)
        try:
            return fut.result(timeout=timeout_s)
        except concurrent.futures.TimeoutError:
            return StepResult(ok=False, passed=False, error=f"步骤执行超时 (>{timeout_s}s)")


class GenericEngine:
    def __init__(self, registry: PluginRegistry | None = None) -> None:
        self.registry = registry or get_default_registry()

    def run(
        self,
        plan: dict[str, Any],
        resources_config: dict[str, dict[str, Any]] | None = None,
        listeners: list[ResultListener] | None = None,
        use_mock: bool = False,
        mock_options: dict[str, Any] | None = None,
        initial_vars: dict[str, Any] | None = None,
        interface_items: list[dict[str, Any]] | None = None,
        command_line: str = "",
        stop_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        plan_id = str(plan.get("id") or "custom")
        safe_id = re.sub(r"[^0-9A-Za-z_\-\u4e00-\u9fa5]+", "_", plan_id).strip("_") or "run"
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        mode = str(plan.get("mode") or "once")
        run_id = f"{ts}_{mode}_{safe_id}"
        max_steps = int(plan.get("max_steps") or DEFAULT_MAX_STEPS)
        default_on_error = str(plan.get("on_error") or "continue")

        # 1. 初始化并连接所需资源
        res_defs = dict(plan.get("resources") or {})
        if resources_config:
            for k, v in resources_config.items():
                merged = dict(res_defs.get(k) or {})
                merged.update(v)
                res_defs[k] = merged

        active_resources: dict[str, ResourcePlugin] = {}
        try:
            for name, cfg in res_defs.items():
                rtype = str(cfg.get("type") or "")
                if not rtype:
                    continue
                inst = self.registry.create_resource(
                    rtype,
                    use_mock=use_mock or bool(cfg.get("mock", False)),
                    mock_options=mock_options or cfg.get("mock_options"),
                )
                inst.connect(cfg)
                active_resources[name] = inst

            ctx = RunContext(
                run_id=run_id,
                resources=active_resources,
                listeners=listeners or [],
                initial_vars=initial_vars,
                interface_items=interface_items,
            )

            identities = {name: r.identity() for name, r in active_resources.items()}
            before_snaps = {name: r.snapshot() for name, r in active_resources.items()}
            ctx.snapshots["__before__"] = before_snaps

            manifest = {
                "run_id": run_id,
                "plan_id": plan_id,
                "plan_name": str(plan.get("name") or plan_id),
                "project_id": str(plan.get("project_id") or "default"),
                "version": str(plan.get("version") or "1"),
                "content_hash": compute_content_hash(plan),
                "created_by": str(plan.get("created_by") or "local"),
                "tags": list(plan.get("tags") or []),
                "mode": mode,
                "is_mock": use_mock,
                "os": platform.platform(),
                "command": command_line,
                "resources": identities,
                "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            }
            ctx.emit_start(manifest, plan)

            t_all = time.perf_counter()
            records: list[dict[str, Any]] = []
            node_status: dict[str, dict[str, Any]] = {}
            extra: dict[str, Any] = {"truncated": False, "aborted": False, "cancelled": False}

            def _is_cancelled() -> bool:
                return bool(stop_event is not None and stop_event.is_set())

            if mode == "repeat":
                repeat_cfg = plan.get("repeat") or {}
                count = max(1, int(repeat_cfg.get("count", 1)))
                interval_ms = max(0, int(repeat_cfg.get("interval_ms", 0)))
                latencies: list[float] = []
                for idx in range(1, count + 1):
                    if _is_cancelled():
                        extra["cancelled"] = True
                        break
                    ctx.vars["iteration"] = idx
                    t_iter = time.perf_counter()
                    iter_recs, stop, truncated = self._exec_once(
                        ctx, plan, branch=f"iter#{idx}", start_no=len(records) + 1,
                        max_steps=max_steps, default_on_error=default_on_error,
                        node_status=node_status, stop_event=stop_event,
                    )
                    records.extend(iter_recs)
                    latencies.append((time.perf_counter() - t_iter) * 1000.0)
                    if truncated:
                        extra["truncated"] = True
                        break
                    if _is_cancelled():
                        extra["cancelled"] = True
                        break
                    if stop:
                        extra["aborted"] = True
                        break
                    if interval_ms > 0 and idx < count:
                        if stop_event is not None and stop_event.wait(interval_ms / 1000.0):
                            extra["cancelled"] = True
                            break
                        if stop_event is None:
                            time.sleep(interval_ms / 1000.0)
                sl = sorted(latencies) or [0.0]
                extra["repeat_stats"] = {
                    "count": len(latencies),
                    "p50_ms": round(statistics.median(sl), 2),
                    "p95_ms": round(sl[min(len(sl) - 1, int(len(sl) * 0.95))], 2),
                    "max_ms": round(max(sl), 2),
                }
            elif mode == "dataset":
                rows = list(plan.get("dataset") or [{}])
                for idx, row in enumerate(rows, 1):
                    if _is_cancelled():
                        extra["cancelled"] = True
                        break
                    if isinstance(row, dict):
                        ctx.vars.update(row)
                    ctx.vars["row_index"] = idx
                    row_recs, stop, truncated = self._exec_once(
                        ctx, plan, branch=f"row#{idx}", start_no=len(records) + 1,
                        max_steps=max_steps, default_on_error=default_on_error,
                        node_status=node_status, stop_event=stop_event,
                    )
                    records.extend(row_recs)
                    if truncated:
                        extra["truncated"] = True
                        break
                    if _is_cancelled():
                        extra["cancelled"] = True
                        break
                    if stop:
                        extra["aborted"] = True
                        break
                extra["dataset_size"] = len(rows)
            else:
                once_recs, stop, truncated = self._exec_once(
                    ctx, plan, max_steps=max_steps, default_on_error=default_on_error,
                    node_status=node_status, stop_event=stop_event,
                )
                records.extend(once_recs)
                extra["aborted"] = stop
                extra["truncated"] = truncated
                if _is_cancelled():
                    extra["cancelled"] = True

            # 拉取资源主动上报日志
            for name, r in active_resources.items():
                for line in r.drain_logs():
                    ctx.log(name, line)

            after_snaps = {name: r.snapshot() for name, r in active_resources.items()}
            diff: list[dict[str, Any]] = []
            for name in sorted(set(before_snaps.keys()) | set(after_snaps.keys())):
                for d in _diff_snapshots(before_snaps.get(name) or {}, after_snaps.get(name) or {}):
                    diff.append({"resource": name, **d})

            passed = sum(1 for r in records if r["passed"])
            failed = len(records) - passed
            summary = {
                "total": len(records),
                "passed": passed,
                "failed": failed,
                "pass_rate": round(passed / len(records) * 100, 1) if records else 0.0,
                "overall_passed": failed == 0 and not extra["aborted"] and not extra["cancelled"],
                "duration_ms": round((time.perf_counter() - t_all) * 1000, 2),
                "config_changed_count": len(diff),
            }
            if "repeat_stats" in extra:
                summary["repeat_stats"] = extra["repeat_stats"]

            listener_out = ctx.emit_end(summary, diff, extra)
            return {
                "run_id": run_id,
                "manifest": manifest,
                "summary": summary,
                "steps": records,
                "node_status": node_status,
                "diff": diff,
                "extra": extra,
                **listener_out,
            }
        finally:
            for r in active_resources.values():
                try:
                    r.disconnect()
                except Exception:
                    pass

    def _exec_once(
        self,
        ctx: RunContext,
        plan: dict[str, Any],
        branch: str = "",
        start_no: int = 1,
        max_steps: int = DEFAULT_MAX_STEPS,
        default_on_error: str = "continue",
        node_status: dict[str, dict[str, Any]] | None = None,
        stop_event: threading.Event | None = None,
    ) -> tuple[list[dict[str, Any]], bool, bool]:
        nodes, edges = _normalize_graph(plan)
        node_map = {n["id"]: n for n in nodes}
        out_edges: dict[str, dict[str, list[str]]] = {}
        in_deg: dict[str, int] = {n["id"]: 0 for n in nodes}
        for e in edges:
            fr, to, port = e.get("from", ""), e.get("to", ""), e.get("port") or "out"
            if fr in node_map and to in node_map:
                out_edges.setdefault(fr, {}).setdefault(port, []).append(to)
                in_deg[to] = in_deg.get(to, 0) + 1

        roots = [nid for nid, deg in in_deg.items() if deg == 0]
        if not roots and nodes:
            roots = [nodes[0]["id"]]

        records: list[dict[str, Any]] = []
        state = {"n": start_no, "stop": False, "truncated": False}

        def _rec_ns(nid: str, passed: bool, actual: Any, dur: float) -> None:
            if node_status is None:
                return
            st = node_status.setdefault(nid, {"count": 0, "passed_count": 0, "failed_count": 0, "passed": True, "last_actual": "", "total_ms": 0.0})
            st["count"] += 1
            if passed:
                st["passed_count"] += 1
            else:
                st["failed_count"] += 1
                st["passed"] = False
            st["last_actual"] = str(actual)[:80]
            st["total_ms"] = round(st["total_ms"] + dur, 2)

        def _visit(nid: str, cur_branch: str, depth: int = 0) -> None:
            if state["stop"] or depth > 40 or nid not in node_map:
                return
            if stop_event is not None and stop_event.is_set():
                state["stop"] = True
                return
            if len(records) >= max_steps:
                state["truncated"] = True
                state["stop"] = True
                return

            node = node_map[nid]
            action = str(node.get("action") or "")
            raw_params = dict(node.get("params") or {})
            if node.get("resource") and "resource" not in raw_params:
                raw_params["resource"] = node["resource"]
            params = ctx.interpolate(raw_params)

            # 内置图级 loop 节点（body / done 端口）
            if action == "control.loop":
                count = max(0, min(int(params.get("count", 1)), DEFAULT_MAX_LOOPS))
                var_name = str(params.get("var") or "i")
                label = str(node.get("label") or f"循环 ×{count}")
                rec = StepResult(ok=True, passed=True, actual=f"{count} 次").to_record(
                    state["n"], nid, action, label, params, branch=cur_branch
                )
                state["n"] += 1
                records.append(rec)
                _rec_ns(nid, True, f"×{count}", 0.0)
                ctx.emit_step(rec)
                for idx in range(1, count + 1):
                    if state["stop"]:
                        break
                    ctx.vars[var_name] = idx
                    sub_branch = f"{cur_branch}[{idx}]" if cur_branch else f"loop[{idx}]"
                    for tgt in out_edges.get(nid, {}).get("body") or []:
                        _visit(tgt, sub_branch, depth + 1)
                for tgt in out_edges.get(nid, {}).get("done") or out_edges.get(nid, {}).get("out") or []:
                    _visit(tgt, cur_branch, depth + 1)
                return

            timeout_s = node.get("timeout_s")
            retry = max(0, int(node.get("retry") or 0))
            retry_delay_ms = max(0, int(node.get("retry_delay_ms") or 0))
            on_error = str(node.get("on_error") or default_on_error)

            t0 = time.perf_counter()
            label = str(node.get("label") or action)
            res = StepResult(ok=False, passed=False, error="未执行")
            attempts = 0
            try:
                plugin = self.registry.get_step(action)
                label = str(node.get("label") or plugin.label or action)
                val_err = _validate_required_params(plugin.params_schema, params)
                if val_err:
                    res = StepResult(ok=False, passed=False, error=val_err)
                else:
                    for attempt in range(retry + 1):
                        attempts = attempt + 1
                        res = _exec_with_timeout(lambda: plugin.execute(ctx, params), float(timeout_s) if timeout_s else None)
                        if res.passed:
                            break
                        if attempt < retry and retry_delay_ms > 0:
                            time.sleep(retry_delay_ms / 1000.0)
            except Exception as exc:
                res = StepResult(ok=False, passed=False, error=str(exc))

            if res.duration_ms <= 0:
                res.duration_ms = (time.perf_counter() - t0) * 1000.0
            if attempts > 1:
                res.meta["attempts"] = attempts

            ctx.last_ok = res.passed
            if res.output_var is not None:
                ctx.vars["last"] = res.output_var
                save_as = str(node.get("save_as") or params.get("save_as") or "").strip()
                if save_as:
                    ctx.vars[save_as] = res.output_var

            step_no = state["n"]
            state["n"] += 1
            rec = res.to_record(step_no, nid, action, label, params, branch=cur_branch)
            saved_files: list[str] = []
            for att in res.attachments:
                saved_files.extend(ctx.emit_attachment(att, step_no))
            if saved_files:
                rec["saved_files"] = saved_files
            records.append(rec)
            _rec_ns(nid, res.passed, res.actual, res.duration_ms)
            ctx.emit_step(rec)
            for m in res.measurements:
                ctx.emit_metric(m, step_no)

            if not res.passed and on_error == "stop":
                state["stop"] = True
                return

            port = res.next_port or "out"
            targets = out_edges.get(nid, {}).get(port) or out_edges.get(nid, {}).get("out") or []
            for tgt in targets:
                _visit(tgt, cur_branch, depth + 1)

        for r in roots:
            _visit(r, branch, 0)
        return records, state["stop"], state["truncated"]
