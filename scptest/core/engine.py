# -*- coding: utf-8 -*-
"""
通用执行引擎 v2（零硬件/协议耦合）
能力清单：
  - 同时支持 DAG 节点图（nodes + edges）与线性步骤列表（steps）
  - 3 种通用运行策略：once / repeat / dataset
  - setup / teardown 生命周期钩子（即使主流程失败或被取消，teardown 依然保证执行）
  - CancelToken 线程安全取消令牌（兼容 stop_event 参数）
  - on_progress 实时进度回调（供 SSE/WebSocket 推送给 Studio 前端）
  - control.call_flow 子流程复用（支持内联 subflows 或外部 flow_loader）
  - control.loop 图级循环节点（body / done 端口）与 max_steps 防死循环保护
  - join 节点防重复执行（菱形汇合只执行一次）
  - 步骤级超时（timeout_s）、自动重试（retry / retry_delay_ms）、失败策略（on_error: continue | stop）
  - params_schema 必填参数校验
  - Attachment 附件持久化分发（saved_files）与 node_status 节点级统计
  - finally 保证所有 ResourcePlugin disconnect()
"""
from __future__ import annotations

import platform
import re
import statistics
import threading
import time
import uuid
from datetime import datetime
from typing import Any, Callable

from .context import CancelToken, RunContext
from .contracts import ResourcePlugin, ResultListener, StepResult
from .env_data import load_dataset_file, load_env_profile, merge_env_into_plan
from .registry import PluginRegistry, get_default_registry
from .storage import compute_content_hash

DEFAULT_MAX_STEPS = 500
DEFAULT_MAX_LOOPS = 200
DEFAULT_MAX_CALL_DEPTH = 8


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
        for k in ("timeout_s", "retry", "retry_delay_ms", "on_error", "join"):
            if k in st:
                node[k] = st[k]
        nodes.append(node)
        if prev_id:
            edges.append({"from": prev_id, "to": nid, "port": "out"})
        prev_id = nid
    return nodes, edges


def _validate_required_params(schema: dict[str, Any], params: dict[str, Any]) -> str:
    required = schema.get("required") or []
    missing = [k for k in required if k not in params or params[k] is None]
    if missing:
        return f"缺少必填参数: {', '.join(missing)}"
    return ""


def _exec_with_timeout(fn, timeout_s: float | None) -> StepResult:
    if not timeout_s or timeout_s <= 0:
        return fn()
    done = threading.Event()
    box: dict[str, Any] = {}

    def _runner() -> None:
        try:
            box["result"] = fn()
        except Exception as exc:
            box["error"] = exc
        finally:
            done.set()

    t = threading.Thread(target=_runner, daemon=True, name="scptest-step-timeout")
    t.start()
    if not done.wait(timeout=timeout_s):
        return StepResult(ok=False, passed=False, error=f"步骤执行超时 (>{timeout_s}s)")
    if "error" in box:
        raise box["error"]
    return box["result"]


class GenericEngine:
    def __init__(
        self,
        registry: PluginRegistry | None = None,
        flow_loader: Callable[[str], dict[str, Any]] | None = None,
    ) -> None:
        self.registry = registry or get_default_registry()
        self.flow_loader = flow_loader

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
        cancel_token: CancelToken | None = None,
        stop_event: threading.Event | None = None,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
        env: str = "",
        root_dir: Any = None,
    ) -> dict[str, Any]:
        plan_id = str(plan.get("id") or "custom")
        safe_id = re.sub(r"[^0-9A-Za-z_\-\u4e00-\u9fa5]+", "_", plan_id).strip("_") or "run"
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        mode = str(plan.get("mode") or "once")
        short_uid = uuid.uuid4().hex[:6]
        run_id = f"{ts}_{mode}_{safe_id}_{short_uid}"
        max_steps = int(plan.get("max_steps") or DEFAULT_MAX_STEPS)
        default_on_error = str(plan.get("on_error") or "continue")
        subflows: dict[str, dict[str, Any]] = dict(plan.get("subflows") or {})

        env_profile = load_env_profile(root_dir, env) if (env and root_dir) else {}
        initial_vars, res_defs = merge_env_into_plan(env_profile, plan, initial_vars=initial_vars, resources_config=resources_config)

        tok = cancel_token or CancelToken()
        if stop_event is not None and stop_event.is_set():
            tok.cancel("stop_event")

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
                cancel_token=tok,
                on_progress=on_progress,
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
            extra: dict[str, Any] = {"truncated": False, "aborted": False, "cancelled": False}

            def _is_cancelled() -> bool:
                if stop_event is not None and stop_event.is_set() and not ctx.cancel_token.cancelled:
                    ctx.cancel_token.cancel("stop_event")
                return ctx.cancel_token.cancelled

            # ---- Phase 1: Setup 钩子 ----
            setup_failed = False
            if plan.get("setup"):
                s_recs, s_stop, s_trunc = self._exec_once(
                    ctx, {"steps": plan["setup"]}, branch="setup", start_no=1,
                    max_steps=max_steps, default_on_error="stop", subflows=subflows,
                    stop_event=stop_event,
                )
                records.extend(s_recs)
                if s_stop or s_trunc or any(not r["passed"] for r in s_recs):
                    setup_failed = True
                    extra["aborted"] = True

            # ---- Phase 2: 主流程（Setup 成功才跑，Teardown 必定执行） ----
            try:
                if not setup_failed:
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
                                max_steps=max_steps, default_on_error=default_on_error, subflows=subflows,
                                stop_event=stop_event,
                            )
                            records.extend(iter_recs)
                            latencies.append((time.perf_counter() - t_iter) * 1000.0)
                            if _is_cancelled():
                                extra["cancelled"] = True
                                break
                            if truncated:
                                extra["truncated"] = True
                                break
                            if stop:
                                extra["aborted"] = True
                                break
                            if interval_ms > 0 and idx < count:
                                time.sleep(interval_ms / 1000.0)
                        sl = sorted(latencies) or [0.0]
                        extra["repeat_stats"] = {
                            "count": len(latencies),
                            "p50_ms": round(statistics.median(sl), 2),
                            "p95_ms": round(sl[min(len(sl) - 1, int(len(sl) * 0.95))], 2),
                            "max_ms": round(max(sl), 2),
                        }
                    elif mode == "dataset":
                        if plan.get("dataset_file"):
                            rows = load_dataset_file(str(plan["dataset_file"]), base_dir=root_dir)
                        else:
                            rows = list(plan.get("dataset") or [{}])
                        base_vars = dict(ctx.vars)
                        prev_row_keys: set[str] = set()
                        for idx, row in enumerate(rows, 1):
                            if _is_cancelled():
                                extra["cancelled"] = True
                                break
                            # 清理上一行注入的字段，避免行间变量串扰
                            for k in prev_row_keys:
                                if k in base_vars:
                                    ctx.vars[k] = base_vars[k]
                                else:
                                    ctx.vars.pop(k, None)
                            prev_row_keys = set()
                            if isinstance(row, dict):
                                prev_row_keys = set(row.keys())
                                ctx.vars.update(row)
                            ctx.vars["row_index"] = idx
                            row_recs, stop, truncated = self._exec_once(
                                ctx, plan, branch=f"row#{idx}", start_no=len(records) + 1,
                                max_steps=max_steps, default_on_error=default_on_error, subflows=subflows,
                                stop_event=stop_event,
                            )
                            records.extend(row_recs)
                            if _is_cancelled():
                                extra["cancelled"] = True
                                break
                            if truncated:
                                extra["truncated"] = True
                                break
                            if stop:
                                extra["aborted"] = True
                                break
                        extra["dataset_size"] = len(rows)
                    else:
                        once_recs, stop, truncated = self._exec_once(
                            ctx, plan, start_no=len(records) + 1,
                            max_steps=max_steps, default_on_error=default_on_error, subflows=subflows,
                            stop_event=stop_event,
                        )
                        records.extend(once_recs)
                        if _is_cancelled():
                            extra["cancelled"] = True
                        extra["aborted"] = extra["aborted"] or stop
                        extra["truncated"] = truncated
            finally:
                # ---- Phase 3: Teardown 钩子（无论成功/失败/取消都保证执行） ----
                if plan.get("teardown"):
                    t_recs, _t_stop, _t_trunc = self._exec_once(
                        ctx, {"steps": plan["teardown"]}, branch="teardown", start_no=len(records) + 1,
                        max_steps=max_steps, default_on_error="continue", subflows=subflows,
                        ignore_cancel=True, stop_event=None,
                    )
                    records.extend(t_recs)

            for name, r in active_resources.items():
                try:
                    for line in r.drain_logs():
                        ctx.log(name, line)
                except Exception as exc:
                    ctx.log(name, f"[kernel] drain_logs 异常: {exc}")

            after_snaps: dict[str, dict[str, Any]] = {}
            for name, r in active_resources.items():
                try:
                    after_snaps[name] = r.snapshot()
                except Exception as exc:
                    ctx.log(name, f"[kernel] post-run snapshot 异常: {exc}")
                    after_snaps[name] = before_snaps.get(name) or {}
            diff: list[dict[str, Any]] = []
            for name in sorted(set(before_snaps.keys()) | set(after_snaps.keys())):
                for d in _diff_snapshots(before_snaps.get(name) or {}, after_snaps.get(name) or {}):
                    diff.append({"resource": name, **d})

            node_status: dict[str, dict[str, Any]] = {}
            for rec in records:
                nid = rec.get("node_id", "")
                if not nid:
                    continue
                st = node_status.setdefault(nid, {
                    "count": 0, "passed_count": 0, "failed_count": 0,
                    "passed": True, "last_actual": "", "total_ms": 0.0,
                })
                st["count"] += 1
                if rec.get("passed"):
                    st["passed_count"] += 1
                else:
                    st["failed_count"] += 1
                    st["passed"] = False
                st["last_actual"] = str(rec.get("actual", ""))[:160]
                st["total_ms"] = round(st["total_ms"] + float(rec.get("duration_ms", 0.0)), 2)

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
            if extra["cancelled"]:
                summary["cancelled"] = True
                summary["cancel_reason"] = ctx.cancel_token.reason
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
        subflows: dict[str, dict[str, Any]] | None = None,
        call_depth: int = 0,
        ignore_cancel: bool = False,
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

        # 预计算可达性，用于多分支 fan-out 时正确延迟执行汇合节点（join / in_deg > 1）
        def _reachable(starts: list[str]) -> set[str]:
            seen: set[str] = set()
            stack = list(starts)
            while stack:
                cur = stack.pop()
                if cur in seen or cur not in node_map:
                    continue
                seen.add(cur)
                for tgts in out_edges.get(cur, {}).values():
                    for t in tgts:
                        if t not in seen:
                            stack.append(t)
            return seen

        def _is_join_node(nid: str) -> bool:
            nd = node_map.get(nid) or {}
            return bool(nd.get("join") or (in_deg.get(nid, 0) > 1 and nd.get("action") != "control.loop"))

        records: list[dict[str, Any]] = []
        state = {"n": start_no, "stop": False, "truncated": False}
        joined_stack: list[set[str]] = [set()]
        defer_stack: list[tuple[set[str], list[str]]] = []

        def _is_cancelled() -> bool:
            if ignore_cancel:
                return False
            if stop_event is not None and stop_event.is_set() and not ctx.cancel_token.cancelled:
                ctx.cancel_token.cancel("stop_event")
            return ctx.cancel_token.cancelled

        def _run_targets(targets: list[str], cur_branch: str, depth: int) -> None:
            if not targets:
                return
            if len(targets) == 1:
                _visit(targets[0], cur_branch, depth)
                return
            local_deferred: list[str] = []
            for idx, tgt in enumerate(targets):
                if state["stop"] or _is_cancelled():
                    break
                rem_reach = _reachable(targets[idx + 1 :]) if idx + 1 < len(targets) else set()
                if rem_reach:
                    defer_stack.append((rem_reach, local_deferred))
                try:
                    _visit(tgt, cur_branch, depth)
                finally:
                    if rem_reach:
                        defer_stack.pop()
            # 等全部兄弟分支执行完，再按去重顺序执行被延迟的汇合节点
            flushed: set[str] = set()
            for jid in local_deferred:
                if state["stop"] or _is_cancelled():
                    break
                if jid in flushed:
                    continue
                flushed.add(jid)
                _visit(jid, cur_branch, depth)

        def _visit(nid: str, cur_branch: str, depth: int = 0) -> None:
            if state["stop"] or depth > 40 or nid not in node_map:
                return
            if _is_cancelled():
                state["stop"] = True
                return
            if len(records) >= max_steps:
                state["truncated"] = True
                state["stop"] = True
                return

            node = node_map[nid]
            # 菱形汇合去重与顺序保护：若后续兄弟分支仍可达该 join 节点，则延迟至兄弟分支完成后执行
            if _is_join_node(nid):
                for rem_reach, bucket in reversed(defer_stack):
                    if nid in rem_reach:
                        if nid not in bucket:
                            bucket.append(nid)
                        return
                cur_joined = joined_stack[-1]
                if nid in cur_joined:
                    return
                cur_joined.add(nid)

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
                ctx.emit_step(rec)
                body_targets = out_edges.get(nid, {}).get("body") or []
                for idx in range(1, count + 1):
                    if state["stop"] or _is_cancelled():
                        break
                    ctx.vars[var_name] = idx
                    sub_branch = f"{cur_branch}[{idx}]" if cur_branch else f"loop[{idx}]"
                    joined_stack.append(set())
                    try:
                        _run_targets(body_targets, sub_branch, depth + 1)
                    finally:
                        joined_stack.pop()
                done_targets = out_edges.get(nid, {}).get("done") or out_edges.get(nid, {}).get("out") or []
                _run_targets(done_targets, cur_branch, depth + 1)
                return

            # 内置子流程调用节点（control.call_flow）
            if action == "control.call_flow":
                fid = str(params.get("flow_id") or "").strip()
                label = str(node.get("label") or f"调用子流程 {fid}")
                if call_depth >= DEFAULT_MAX_CALL_DEPTH:
                    res = StepResult(ok=False, passed=False, error=f"子流程递归深度超过上限 ({DEFAULT_MAX_CALL_DEPTH})")
                else:
                    sub_plan = (subflows or {}).get(fid)
                    load_err = ""
                    if sub_plan is None and self.flow_loader is not None:
                        try:
                            sub_plan = self.flow_loader(fid)
                        except Exception as exc:
                            load_err = f"加载子流程失败 ({fid}): {exc}"
                    if load_err:
                        res = StepResult(ok=False, passed=False, error=load_err)
                    elif sub_plan is None:
                        res = StepResult(ok=False, passed=False, error=f"未找到子流程: {fid}")
                    else:
                        sub_branch = f"{cur_branch}/{fid}" if cur_branch else f"sub:{fid}"
                        sub_budget = max(0, max_steps - len(records) - 1)
                        sub_recs, sub_stop, sub_trunc = self._exec_once(
                            ctx, sub_plan, branch=sub_branch, start_no=state["n"],
                            max_steps=sub_budget, default_on_error=default_on_error,
                            subflows=subflows, call_depth=call_depth + 1, ignore_cancel=ignore_cancel,
                            stop_event=stop_event,
                        )
                        records.extend(sub_recs)
                        state["n"] += len(sub_recs)
                        if sub_trunc:
                            state["truncated"] = True
                        if sub_stop:
                            state["stop"] = True
                        ok_sub = all(r["passed"] for r in sub_recs)
                        res = StepResult(ok=True, passed=ok_sub, actual=f"{sum(1 for r in sub_recs if r['passed'])}/{len(sub_recs)} passed")
                rec = res.to_record(state["n"], nid, action, label, params, branch=cur_branch)
                state["n"] += 1
                records.append(rec)
                ctx.emit_step(rec)
                _run_targets(out_edges.get(nid, {}).get("out") or [], cur_branch, depth + 1)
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
            ctx.emit_step(rec)
            for m in res.measurements:
                ctx.emit_metric(m, step_no)

            if not res.passed and on_error == "stop":
                state["stop"] = True
                return

            port = res.next_port or "out"
            targets = out_edges.get(nid, {}).get(port) or out_edges.get(nid, {}).get("out") or []
            _run_targets(targets, cur_branch, depth + 1)

        _run_targets(roots, branch, 0)
        return records, state["stop"], state["truncated"]
