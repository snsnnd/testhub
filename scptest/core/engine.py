# -*- coding: utf-8 -*-
"""
通用执行引擎 v3（零硬件/协议耦合、零 Mock 耦合）
能力清单：
  - validate_plan() 静态预检（唯一 ID、环路检测、必填 action、数值配置、边引用、Schema）
  - 同时支持 DAG 节点图（nodes + edges）与线性步骤列表（steps）
  - 3 种通用运行策略：once / repeat / dataset（行间完整变量作用域隔离）
  - setup / teardown 生命周期钩子（即使主流程失败/异常/被取消，teardown 依然保证执行）
  - CancelToken 线程安全取消令牌（穿透 retry / retry_delay / repeat.interval / sleep）
  - on_step_start / on_progress 实时进度回调与异常隔离监听器分发
  - control.call_flow 完整子计划复用（支持子计划 setup/teardown/mode/on_error/vars）
  - control.loop 图级循环节点（严格上限告警、参与汇合去重防重入）
  - join 节点防重复执行（支持 join_mode: any | all）
  - 步骤级超时（timeout_s + 晚写隔离 + reset_on_timeout + 防止重试线程重叠）
  - params_schema 校验（required / type / enum / min / max）与敏感参数脱敏
  - 终态保证：无论任何异常，保证 on_run_end 落盘与 ResourcePlugin disconnect()
"""
from __future__ import annotations

import json
import platform
import random
import re
import statistics
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .assertions import redact_sensitive, validate_params
from .context import _MISSING, _VAR_RE, CancelToken, RunContext, resolve_var_path
from .contracts import ResourcePlugin, ResultListener, StepResult
from .env_data import load_dataset_file, load_env_profile, merge_env_into_plan
from .expr import check_expr_syntax, safe_eval_expr
from .registry import PluginRegistry, get_default_registry
from .storage import compute_content_hash

DEFAULT_MAX_STEPS = 500
DEFAULT_MAX_LOOPS = 200
HARD_MAX_LOOPS = 10000
DEFAULT_MAX_CALL_DEPTH = 8
MAX_GRAPH_DEPTH = 40
DEFAULT_MAX_PARALLEL_WORKERS = 16

_VALID_MODES = frozenset({"once", "repeat", "dataset"})
_BUILTIN_ACTIONS = frozenset({"control.loop", "control.for_each", "control.while", "control.call_flow"})


def _diff_snapshots(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    diff = []
    for k in sorted(set(before.keys()) | set(after.keys())):
        if before.get(k) != after.get(k):
            diff.append({"key": k, "before": before.get(k), "after": after.get(k)})
    return diff


def _find_undefined_vars(obj: Any, vars_map: dict[str, Any]) -> list[str]:
    missing: list[str] = []
    seen: set[str] = set()

    def _scan(val: Any) -> None:
        if isinstance(val, str) and "{{" in val:
            for m in _VAR_RE.finditer(val):
                expr = m.group(1).strip()
                if not expr or expr.startswith(("=", "expr:")) or expr in seen:
                    continue
                if resolve_var_path(vars_map, expr) is _MISSING:
                    seen.add(expr)
                    missing.append(expr)
        elif isinstance(val, list):
            for x in val:
                _scan(x)
        elif isinstance(val, dict):
            for x in val.values():
                _scan(x)

    _scan(obj)
    return missing


def _is_template(val: Any) -> bool:
    return isinstance(val, str) and "{{" in val and "}}" in val


def normalize_graph(plan: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """统一将线性 steps 转换为 nodes + edges（容错缺失 action/id，由 validate_plan 报错）。"""
    if plan.get("nodes"):
        return list(plan["nodes"]), list(plan.get("edges") or [])
    steps = plan.get("steps") or []
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, str]] = []
    prev_id = ""
    for i, st in enumerate(steps, 1):
        if not isinstance(st, dict):
            nodes.append({"id": f"n{i}", "action": "", "label": f"n{i}", "params": {}})
            continue
        nid = str(st.get("id") or f"n{i}")
        action = str(st.get("action") or "")
        node: dict[str, Any] = {
            "id": nid,
            "action": action,
            "label": st.get("label") or action or nid,
            "params": st.get("params") or {},
            "save_as": st.get("save_as") or "",
            "resource": st.get("resource") or "",
        }
        for k in ("timeout_s", "retry", "retry_delay_ms", "retry_backoff", "retry_max_delay_ms", "retry_jitter", "retry_on_status", "on_error", "join", "join_mode", "parallel", "max_workers", "when", "skip_if_undefined"):
            if k in st:
                node[k] = st[k]
        nodes.append(node)
        if prev_id:
            edges.append({"from": prev_id, "to": nid, "port": "always"})
        prev_id = nid
    return nodes, edges


_normalize_graph = normalize_graph


def _detect_cycles(node_ids: list[str], out_edges: dict[str, dict[str, list[str]]]) -> list[str]:
    """3 色 DFS 检测全部有向环（含孤立环）。"""
    color: dict[str, int] = {nid: 0 for nid in node_ids}  # 0=white, 1=gray, 2=black
    cycles: list[str] = []

    def _dfs(u: str) -> None:
        color[u] = 1
        for tgts in out_edges.get(u, {}).values():
            for v in tgts:
                if v not in color:
                    continue
                if color[v] == 1:
                    cycles.append(f"{u} -> {v}")
                elif color[v] == 0:
                    _dfs(v)
        color[u] = 2

    for nid in node_ids:
        if color[nid] == 0:
            _dfs(nid)
    return cycles


def _nearest_rank_percentile(values: list[float], percentile: int) -> float:
    """Nearest-rank 百分位：返回排序后第 ceil(p/100 * N) 个样本。"""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, (int(percentile) * len(ordered) + 99) // 100)
    return ordered[min(len(ordered) - 1, rank - 1)]


class _GuardedVars(dict):
    """超时后阻止孤儿线程继续写入 ctx.vars。"""

    def __init__(self, backing: dict[str, Any], expired: threading.Event) -> None:
        super().__init__(backing)
        self._backing = backing
        self._expired = expired

    def __setitem__(self, key: Any, value: Any) -> None:
        if not self._expired.is_set():
            super().__setitem__(key, value)
            self._backing[key] = value

    def __delitem__(self, key: Any) -> None:
        if self._expired.is_set():
            return
        if key in self:
            super().__delitem__(key)
        self._backing.pop(key, None)

    def pop(self, key: Any, *args: Any) -> Any:
        if self._expired.is_set():
            return args[0] if args else None
        super().pop(key, None)
        return self._backing.pop(key, *args)

    def clear(self) -> None:
        if self._expired.is_set():
            return
        super().clear()
        self._backing.clear()

    def setdefault(self, key: Any, default: Any = None) -> Any:
        if key in self:
            return self[key]
        if self._expired.is_set():
            return default
        self[key] = default
        return default

    def update(self, *args: Any, **kwargs: Any) -> None:
        if not self._expired.is_set():
            super().update(*args, **kwargs)
            self._backing.update(*args, **kwargs)

    def popitem(self) -> tuple[Any, Any]:
        if self._expired.is_set():
            raise KeyError("step context expired")
        item = super().popitem()
        self._backing.pop(item[0], None)
        return item


class _GuardedCtx:
    """步骤超时隔离包装器：超时事件置位后屏蔽孤儿线程对上下文的副作用写入。"""

    def __init__(self, real: RunContext, expired: threading.Event) -> None:
        self._real = real
        self._expired = expired
        self.vars = _GuardedVars(real.vars, expired)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)

    def log(self, channel: str, message: str) -> None:
        if not self._expired.is_set():
            self._real.log(channel, message)


def _exec_with_timeout(
    ctx: RunContext,
    fn: Callable[[Any], StepResult],
    timeout_s: float | None,
) -> tuple[StepResult, bool, threading.Thread | None]:
    """执行单步；返回 (result, timed_out, live_thread_if_timed_out)。"""
    if not timeout_s or timeout_s <= 0:
        return fn(ctx), False, None
    done = threading.Event()
    expired = threading.Event()
    guarded = _GuardedCtx(ctx, expired)
    box: dict[str, Any] = {}

    def _runner() -> None:
        try:
            box["result"] = fn(guarded)
        except Exception as exc:
            box["error"] = exc
        finally:
            done.set()

    t = threading.Thread(target=_runner, daemon=True, name="scptest-step-timeout")
    t.start()
    if not done.wait(timeout=timeout_s):
        expired.set()
        return (
            StepResult(
                ok=False,
                passed=False,
                error=f"步骤执行超时 (>{timeout_s}s)",
                meta={"timed_out": True},
            ),
            True,
            t,
        )
    if "error" in box:
        raise box["error"]
    return box["result"], False, None


class GenericEngine:
    def __init__(
        self,
        registry: PluginRegistry | None = None,
        flow_loader: Callable[[str], dict[str, Any]] | None = None,
    ) -> None:
        self.registry = registry or get_default_registry()
        self.flow_loader = flow_loader

    def validate_plan(
        self,
        plan: dict[str, Any],
        resources_config: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """静态预检测试计划（可在连接资源前独立调用 / --dry-run）。"""
        errors: list[str] = []
        warnings: list[str] = []
        if not isinstance(plan, dict):
            return {"ok": False, "errors": ["plan 必须为字典对象"], "warnings": []}

        mode = str(plan.get("mode") or "once")
        if mode not in _VALID_MODES:
            errors.append(f"不支持的运行模式: {mode!r}（可选: once / repeat / dataset）")

        if "max_steps" in plan and plan["max_steps"] is not None:
            try:
                if int(plan["max_steps"]) < 1:
                    errors.append("max_steps 必须为正整数")
            except (TypeError, ValueError):
                errors.append(f"max_steps 非法数值: {plan['max_steps']!r}")

        if mode == "repeat":
            rcfg = plan.get("repeat") or {}
            if not isinstance(rcfg, dict):
                errors.append("repeat 配置必须为字典对象")
            else:
                for key in ("count", "interval_ms"):
                    if key in rcfg and rcfg[key] is not None:
                        try:
                            val = int(rcfg[key])
                            if key == "count" and val < 1:
                                errors.append("repeat.count 必须 >= 1")
                            if key == "interval_ms" and val < 0:
                                errors.append("repeat.interval_ms 不能为负数")
                        except (TypeError, ValueError):
                            errors.append(f"repeat.{key} 非法数值: {rcfg[key]!r}")

        nodes, edges = _normalize_graph(plan)
        seen_ids: set[str] = set()
        node_ids: list[str] = []
        node_map: dict[str, dict[str, Any]] = {}
        for i, n in enumerate(nodes, 1):
            if not isinstance(n, dict):
                errors.append(f"第 {i} 个节点必须为字典对象")
                continue
            nid = str(n.get("id") or "").strip()
            if not nid:
                errors.append(f"第 {i} 个节点缺少 id")
                continue
            if nid in seen_ids:
                errors.append(f"节点 id 重复: {nid!r}")
                continue
            seen_ids.add(nid)
            node_ids.append(nid)
            node_map[nid] = n

            action = str(n.get("action") or "").strip()
            if not action:
                errors.append(f"节点 {nid!r} 缺少 action")
            elif action not in _BUILTIN_ACTIONS and not self.registry.has_step(action):
                warnings.append(f"节点 {nid!r} 引用的插件尚未注册: {action!r}")

            if "retry" in n and n["retry"] is not None:
                try:
                    if int(n["retry"]) < 0:
                        errors.append(f"节点 {nid!r} 的 retry 不能为负数")
                except (TypeError, ValueError):
                    errors.append(f"节点 {nid!r} 的 retry 非法数值: {n['retry']!r}")

            if "retry_delay_ms" in n and n["retry_delay_ms"] is not None:
                try:
                    if int(n["retry_delay_ms"]) < 0:
                        errors.append(f"节点 {nid!r} 的 retry_delay_ms 不能为负数")
                except (TypeError, ValueError):
                    errors.append(f"节点 {nid!r} 的 retry_delay_ms 非法数值: {n['retry_delay_ms']!r}")

            if "retry_backoff" in n and n["retry_backoff"] is not None:
                try:
                    if float(n["retry_backoff"]) < 1.0:
                        errors.append(f"节点 {nid!r} 的 retry_backoff 必须 >= 1.0")
                except (TypeError, ValueError):
                    errors.append(f"节点 {nid!r} 的 retry_backoff 非法数值: {n['retry_backoff']!r}")

            if "retry_max_delay_ms" in n and n["retry_max_delay_ms"] is not None:
                try:
                    if int(n["retry_max_delay_ms"]) < 0:
                        errors.append(f"节点 {nid!r} 的 retry_max_delay_ms 不能为负数")
                except (TypeError, ValueError):
                    errors.append(f"节点 {nid!r} 的 retry_max_delay_ms 非法数值: {n['retry_max_delay_ms']!r}")

            if "retry_on_status" in n and n["retry_on_status"] is not None:
                ros = n["retry_on_status"]
                if not isinstance(ros, (list, tuple)):
                    errors.append(f"节点 {nid!r} 的 retry_on_status 必须为状态码数组")
                else:
                    for code in ros:
                        try:
                            int(code)
                        except (TypeError, ValueError):
                            errors.append(f"节点 {nid!r} 的 retry_on_status 包含非法状态码: {code!r}")
                            break

            if "timeout_s" in n and n["timeout_s"] is not None:
                try:
                    if float(n["timeout_s"]) < 0:
                        errors.append(f"节点 {nid!r} 的 timeout_s 不能为负数")
                except (TypeError, ValueError):
                    errors.append(f"节点 {nid!r} 的 timeout_s 非法数值: {n['timeout_s']!r}")

            when_expr = n.get("when")
            if when_expr not in (None, ""):
                werr = check_expr_syntax(str(when_expr))
                if werr:
                    errors.append(f"节点 {nid!r} 的 when 表达式非法: {werr}")

            if action == "control.loop":
                lparams = n.get("params") or {}
                cnt = lparams.get("count", 1)
                if not _is_template(cnt):
                    try:
                        if int(cnt) < 0:
                            errors.append(f"循环节点 {nid!r} 的 count 不能为负数")
                    except (TypeError, ValueError):
                        errors.append(f"循环节点 {nid!r} 的 count 非法数值: {cnt!r}")

            if action == "control.for_each":
                fparams = n.get("params") or {}
                if "items" not in fparams:
                    errors.append(f"遍历节点 {nid!r} 缺少必填参数: items")
                if "max_items" in fparams and fparams["max_items"] is not None and not _is_template(fparams["max_items"]):
                    try:
                        if int(fparams["max_items"]) < 1:
                            errors.append(f"遍历节点 {nid!r} 的 max_items 必须 >= 1")
                    except (TypeError, ValueError):
                        errors.append(f"遍历节点 {nid!r} 的 max_items 非法数值: {fparams['max_items']!r}")

            if action == "control.while":
                wparams = n.get("params") or {}
                cond_s = str(wparams.get("condition") or "").strip()
                if not cond_s:
                    errors.append(f"条件循环节点 {nid!r} 缺少必填参数: condition")
                elif not _is_template(cond_s):
                    cerr = check_expr_syntax(cond_s)
                    if cerr:
                        errors.append(f"条件循环节点 {nid!r} 的 condition 非法: {cerr}")
                for wk in ("max_iters", "interval_ms"):
                    if wk in wparams and wparams[wk] is not None and not _is_template(wparams[wk]):
                        try:
                            wv = int(wparams[wk])
                            if wk == "max_iters" and wv < 1:
                                errors.append(f"条件循环节点 {nid!r} 的 max_iters 必须 >= 1")
                            if wk == "interval_ms" and wv < 0:
                                errors.append(f"条件循环节点 {nid!r} 的 interval_ms 不能为负数")
                        except (TypeError, ValueError):
                            errors.append(f"条件循环节点 {nid!r} 的 {wk} 非法数值: {wparams[wk]!r}")

        out_edges: dict[str, dict[str, list[str]]] = {}
        in_deg: dict[str, int] = {nid: 0 for nid in node_ids}
        for e in edges:
            if not isinstance(e, dict):
                warnings.append("存在非字典格式的边定义")
                continue
            fr, to, port = str(e.get("from") or ""), str(e.get("to") or ""), str(e.get("port") or "out")
            if fr not in node_map or to not in node_map:
                warnings.append(f"边引用了不存在的节点: {fr!r} -> {to!r}")
                continue
            out_edges.setdefault(fr, {}).setdefault(port, []).append(to)
            in_deg[to] = in_deg.get(to, 0) + 1

        cycles = _detect_cycles(node_ids, out_edges)
        for cyc in cycles:
            errors.append(f"检测到有向环路: {cyc}（请改用 control.loop 节点表达循环）")

        # 检查孤立节点或不可达节点（从入度为 0 的根出发）
        roots = [nid for nid, deg in in_deg.items() if deg == 0]
        if node_ids and roots and not cycles:
            reached: set[str] = set()
            stack = list(roots)
            while stack:
                cur = stack.pop()
                if cur in reached:
                    continue
                reached.add(cur)
                for tgts in out_edges.get(cur, {}).values():
                    stack.extend(tgts)
            for nid in node_ids:
                if nid not in reached:
                    warnings.append(f"节点 {nid!r} 不可达")

        return {"ok": len(errors) == 0, "errors": errors, "warnings": warnings}

    def run(
        self,
        plan: dict[str, Any],
        resources_config: dict[str, dict[str, Any]] | None = None,
        listeners: list[ResultListener] | None = None,
        initial_vars: dict[str, Any] | None = None,
        interface_items: list[dict[str, Any]] | None = None,
        command_line: str = "",
        cancel_token: CancelToken | None = None,
        stop_event: threading.Event | None = None,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
        env: str = "",
        root_dir: Any = None,
        strict_vars: bool = False,
        allow_external_dataset: bool | None = None,
    ) -> dict[str, Any]:
        plan_id = str(plan.get("id") or "custom")
        safe_id = re.sub(r"[^0-9A-Za-z_\-\u4e00-\u9fa5]+", "_", plan_id).strip("_") or "run"
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        mode = str(plan.get("mode") or "once")
        short_uid = uuid.uuid4().hex[:6]
        run_id = f"{ts}_{mode}_{safe_id}_{short_uid}"
        max_steps = DEFAULT_MAX_STEPS
        try:
            if plan.get("max_steps") is not None:
                max_steps = max(1, int(plan["max_steps"]))
        except (TypeError, ValueError):
            pass
        default_on_error = str(plan.get("on_error") or "continue")
        subflows: dict[str, dict[str, Any]] = dict(plan.get("subflows") or {})
        allow_ext_ds = (root_dir is None) if allow_external_dataset is None else bool(allow_external_dataset)

        tok = cancel_token or CancelToken()
        if stop_event is not None and stop_event.is_set():
            tok.cancel("stop_event")

        manifest: dict[str, Any] = {
            "run_id": run_id,
            "plan_id": plan_id,
            "plan_name": str(plan.get("name") or plan_id),
            "project_id": str(plan.get("project_id") or "default"),
            "env": str(env or "").strip(),
            "version": str(plan.get("version") or "1"),
            "content_hash": compute_content_hash(plan),
            "created_by": str(plan.get("created_by") or "local"),
            "tags": list(plan.get("tags") or []),
            "mode": mode,
            "os": platform.platform(),
            "command": command_line,
            "resources": {},
            "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

        ctx = RunContext(
            run_id=run_id,
            resources={},
            listeners=listeners or [],
            initial_vars=initial_vars,
            interface_items=interface_items,
            cancel_token=tok,
            on_progress=on_progress,
            strict_vars=strict_vars,
            env=str(env or "").strip(),
        )

        # ---- Phase 0: 静态预检（无需连接外部资源） ----
        preflight = self.validate_plan(plan, resources_config=resources_config)
        records: list[dict[str, Any]] = []
        extra: dict[str, Any] = {
            "truncated": False,
            "aborted": False,
            "cancelled": False,
            "error": "",
            "preflight": preflight,
            "parallel_conflicts": [],
        }
        diff: list[dict[str, Any]] = []
        active_resources: dict[str, ResourcePlugin] = {}
        before_snaps: dict[str, dict[str, Any]] = {}
        t_all = time.perf_counter()
        started = False

        try:
            if not preflight["ok"]:
                ctx.emit_start(manifest, plan)
                started = True
                err_msg = "; ".join(preflight["errors"])
                extra["error"] = err_msg
                extra["aborted"] = True
                rec = StepResult(ok=False, passed=False, error=f"计划预检失败: {err_msg}").to_record(
                    1, "__preflight__", "kernel.preflight", "计划预检", {}, branch="preflight"
                )
                records.append(rec)
                ctx.emit_step(rec)
            else:
                proj_id = str(plan.get("project_id") or "default")
                # 注入内置运行时路径变量，避免 Flow 中硬编码本机绝对路径
                ctx.vars.setdefault("run_id", run_id)
                ctx.vars.setdefault("python_exe", sys.executable)
                if root_dir is not None:
                    root_p = Path(root_dir).resolve()
                    ctx.vars.setdefault("root_dir", str(root_p))
                    ctx.vars.setdefault("project_dir", str(root_p / "projects" / proj_id))
                env_profile = load_env_profile(root_dir, env, project_id=proj_id) if (env and root_dir) else {}
                merged_vars, res_defs = merge_env_into_plan(
                    env_profile, plan, initial_vars=initial_vars, resources_config=resources_config
                )
                ctx.vars.update(merged_vars)

                for name, cfg in res_defs.items():
                    rtype = str(cfg.get("type") or "")
                    if not rtype:
                        continue
                    inst = self.registry.create_resource(rtype)
                    inst.connect(cfg)
                    active_resources[name] = inst
                    ctx.resources[name] = inst
                    ctx.resource_locks[name] = threading.RLock()

                identities = {name: r.identity() for name, r in active_resources.items()}
                manifest["resources"] = identities

                def _snap_resource(res_obj: ResourcePlugin) -> dict[str, Any]:
                    had_attr = hasattr(res_obj, "_cancel_token")
                    old_tok = getattr(res_obj, "_cancel_token", None)
                    try:
                        setattr(res_obj, "_cancel_token", tok)
                        return res_obj.snapshot()
                    finally:
                        if had_attr:
                            setattr(res_obj, "_cancel_token", old_tok)
                        else:
                            try:
                                delattr(res_obj, "_cancel_token")
                            except Exception:
                                pass

                before_snaps = {}
                for name, r in active_resources.items():
                    if stop_event is not None and stop_event.is_set() and not tok.cancelled:
                        tok.cancel("stop_event")
                    if tok.cancelled:
                        extra["cancelled"] = True
                        break
                    try:
                        before_snaps[name] = _snap_resource(r)
                    except Exception as exc:
                        ctx.log(name, f"[kernel] pre-run snapshot 异常: {exc}")
                        before_snaps[name] = {}
                ctx.snapshots["__before__"] = before_snaps

                ctx.emit_start(manifest, plan)
                started = True

                # ---- Phase 1-3: 执行主计划（setup / body / teardown） ----
                if tok.cancelled or (stop_event is not None and stop_event.is_set()):
                    if not tok.cancelled:
                        tok.cancel("stop_event")
                    extra["cancelled"] = True
                    plan_recs, p_stop, p_trunc, p_cancel = [], False, False, True
                else:
                    plan_recs, p_stop, p_trunc, p_cancel = self._exec_plan_body(
                        ctx,
                        plan,
                        branch="",
                        start_no=1,
                        max_steps=max_steps,
                        default_on_error=default_on_error,
                        subflows=subflows,
                        call_depth=0,
                        stop_event=stop_event,
                        root_dir=root_dir,
                        allow_external_dataset=allow_ext_ds,
                        extra_out=extra,
                    )
                records.extend(plan_recs)
                extra["aborted"] = extra["aborted"] or p_stop
                extra["truncated"] = extra["truncated"] or p_trunc
                extra["cancelled"] = extra["cancelled"] or p_cancel

                for name, r in active_resources.items():
                    try:
                        for line in r.drain_logs():
                            ctx.log(name, line)
                    except Exception as exc:
                        ctx.log(name, f"[kernel] drain_logs 异常: {exc}")

                after_snaps: dict[str, dict[str, Any]] = {}
                if not extra["cancelled"]:
                    for name, r in active_resources.items():
                        if tok.cancelled:
                            extra["cancelled"] = True
                            break
                        try:
                            after_snaps[name] = _snap_resource(r)
                        except Exception as exc:
                            ctx.log(name, f"[kernel] post-run snapshot 异常: {exc}")
                            after_snaps[name] = before_snaps.get(name) or {}
                    for name in sorted(set(before_snaps.keys()) | set(after_snaps.keys())):
                        for d in _diff_snapshots(before_snaps.get(name) or {}, after_snaps.get(name) or {}):
                            diff.append({"resource": name, **d})

        except Exception as exc:
            if not started:
                ctx.emit_start(manifest, plan)
                started = True
            err_msg = f"{type(exc).__name__}: {exc}"
            extra["error"] = err_msg
            extra["aborted"] = True
            rec = StepResult(ok=False, passed=False, error=err_msg).to_record(
                len(records) + 1, "__kernel__", "kernel.error", "内核异常", {}, branch="kernel"
            )
            records.append(rec)
            ctx.emit_step(rec)
        finally:
            for r in active_resources.values():
                try:
                    r.disconnect()
                except Exception:
                    pass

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
        skipped = sum(1 for r in records if (r.get("meta") or {}).get("skipped") is True)
        total = len(records)
        if extra["error"]:
            status = "error"
        elif extra["cancelled"]:
            status = "cancelled"
        elif extra["truncated"]:
            status = "truncated"
        elif extra["aborted"]:
            status = "aborted"
        elif failed > 0:
            status = "failed"
        elif total == 0:
            status = "empty"
        else:
            status = "passed"

        overall_passed = (status == "passed")
        summary: dict[str, Any] = {
            "status": status,
            "total": total,
            "passed": passed,
            "failed": failed,
            "skipped": skipped,
            "pass_rate": round(passed / total * 100, 1) if total else 0.0,
            "overall_passed": overall_passed,
            "duration_ms": round((time.perf_counter() - t_all) * 1000, 2),
            "config_changed_count": len(diff),
        }
        if extra["cancelled"]:
            summary["cancelled"] = True
            summary["cancel_reason"] = ctx.cancel_token.reason
        if extra["error"]:
            summary["error"] = extra["error"]
        teardown_failed = any(
            (not r.get("passed", True)) and str(r.get("branch", "")).endswith("teardown")
            for r in records
        )
        if teardown_failed:
            extra["teardown_failed"] = True
            summary["teardown_failed"] = True
        if "repeat_stats" in extra:
            summary["repeat_stats"] = extra["repeat_stats"]
        if extra.get("parallel_conflicts"):
            summary["parallel_conflicts"] = len(extra["parallel_conflicts"])
        if ctx.listener_errors:
            extra["listener_errors"] = list(ctx.listener_errors)

        listener_out = ctx.emit_end(summary, diff, extra) if started else {}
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

    def _exec_plan_body(
        self,
        ctx: RunContext,
        plan: dict[str, Any],
        *,
        branch: str,
        start_no: int,
        max_steps: int,
        default_on_error: str,
        subflows: dict[str, dict[str, Any]],
        call_depth: int,
        stop_event: threading.Event | None,
        root_dir: Any,
        allow_external_dataset: bool,
        ignore_cancel: bool = False,
        extra_out: dict[str, Any] | None = None,
    ) -> tuple[list[dict[str, Any]], bool, bool, bool]:
        """执行完整计划结构（setup / once|repeat|dataset / teardown），供主流程和 call_flow 共用。"""
        mode = str(plan.get("mode") or "once")
        local_on_error = str(plan.get("on_error") or default_on_error)
        merged_subflows = dict(subflows)
        if plan.get("subflows"):
            merged_subflows.update(plan["subflows"])

        records: list[dict[str, Any]] = []
        aborted = False
        truncated = False
        cancelled = False
        conflicts: list[str] = []

        def _is_cancelled() -> bool:
            if ignore_cancel:
                return False
            if stop_event is not None and stop_event.is_set() and not ctx.cancel_token.cancelled:
                ctx.cancel_token.cancel("stop_event")
            return ctx.cancel_token.cancelled

        def _br(tag: str) -> str:
            return f"{branch}/{tag}" if branch else tag

        # ---- Setup ----
        setup_failed = False
        if plan.get("setup"):
            s_recs, s_stop, s_trunc, s_conf = self._exec_once(
                ctx, {"steps": plan["setup"]}, branch=_br("setup"), start_no=start_no + len(records),
                max_steps=max(0, max_steps - len(records)), default_on_error="stop",
                subflows=merged_subflows, call_depth=call_depth, ignore_cancel=ignore_cancel,
                stop_event=stop_event, root_dir=root_dir, allow_external_dataset=allow_external_dataset,
            )
            records.extend(s_recs)
            conflicts.extend(s_conf)
            if s_stop or s_trunc or any(not r["passed"] for r in s_recs):
                setup_failed = True
                aborted = True
                truncated = truncated or s_trunc

        # ---- Main ----
        try:
            if not setup_failed:
                if mode == "repeat":
                    repeat_cfg = plan.get("repeat") or {}
                    count = max(1, int(repeat_cfg.get("count", 1)))
                    interval_ms = max(0, int(repeat_cfg.get("interval_ms", 0)))
                    latencies: list[float] = []
                    for idx in range(1, count + 1):
                        if _is_cancelled():
                            cancelled = True
                            break
                        ctx.vars["iteration"] = idx
                        t_iter = time.perf_counter()
                        iter_recs, stop, trunc, iter_conf = self._exec_once(
                            ctx, plan, branch=_br(f"iter#{idx}"), start_no=start_no + len(records),
                            max_steps=max(0, max_steps - len(records)), default_on_error=local_on_error,
                            subflows=merged_subflows, call_depth=call_depth, ignore_cancel=ignore_cancel,
                            stop_event=stop_event, root_dir=root_dir, allow_external_dataset=allow_external_dataset,
                        )
                        records.extend(iter_recs)
                        conflicts.extend(iter_conf)
                        latencies.append((time.perf_counter() - t_iter) * 1000.0)
                        if _is_cancelled():
                            cancelled = True
                            break
                        if trunc:
                            truncated = True
                            break
                        if stop:
                            aborted = True
                            break
                        if interval_ms > 0 and idx < count:
                            if not ignore_cancel and ctx.cancel_token.wait(interval_ms / 1000.0):
                                cancelled = True
                                break
                            if ignore_cancel:
                                time.sleep(interval_ms / 1000.0)
                    sl = sorted(latencies) or [0.0]
                    if extra_out is not None:
                        extra_out["repeat_stats"] = {
                            "count": len(latencies),
                            "p50_ms": round(statistics.median(sl), 2),
                            "p95_ms": round(_nearest_rank_percentile(sl, 95), 2),
                            "max_ms": round(max(sl), 2),
                        }
                elif mode == "dataset":
                    if plan.get("dataset_file"):
                        rows = load_dataset_file(
                            str(plan["dataset_file"]),
                            base_dir=root_dir,
                            allow_external=allow_external_dataset,
                        )
                    else:
                        rows = list(plan.get("dataset") or [{}])
                    base_vars = dict(ctx.vars)
                    for idx, row in enumerate(rows, 1):
                        if _is_cancelled():
                            cancelled = True
                            break
                        # 每行重置到进入 dataset 前的干净变量快照，彻底防止行间变量串扰
                        ctx.vars.clear()
                        ctx.vars.update(base_vars)
                        if isinstance(row, dict):
                            ctx.vars.update(row)
                        ctx.vars["row_index"] = idx
                        row_recs, stop, trunc, row_conf = self._exec_once(
                            ctx, plan, branch=_br(f"row#{idx}"), start_no=start_no + len(records),
                            max_steps=max(0, max_steps - len(records)), default_on_error=local_on_error,
                            subflows=merged_subflows, call_depth=call_depth, ignore_cancel=ignore_cancel,
                            stop_event=stop_event, root_dir=root_dir, allow_external_dataset=allow_external_dataset,
                        )
                        records.extend(row_recs)
                        conflicts.extend(row_conf)
                        if _is_cancelled():
                            cancelled = True
                            break
                        if trunc:
                            truncated = True
                            break
                        if stop:
                            aborted = True
                            break
                    # 结束后还原变量快照
                    ctx.vars.clear()
                    ctx.vars.update(base_vars)
                    if extra_out is not None:
                        extra_out["dataset_size"] = len(rows)
                else:
                    once_recs, stop, trunc, once_conf = self._exec_once(
                        ctx, plan, branch=branch, start_no=start_no + len(records),
                        max_steps=max(0, max_steps - len(records)), default_on_error=local_on_error,
                        subflows=merged_subflows, call_depth=call_depth, ignore_cancel=ignore_cancel,
                        stop_event=stop_event, root_dir=root_dir, allow_external_dataset=allow_external_dataset,
                    )
                    records.extend(once_recs)
                    conflicts.extend(once_conf)
                    if _is_cancelled():
                        cancelled = True
                    aborted = aborted or stop
                    truncated = truncated or trunc
        finally:
            # ---- Teardown（始终执行，且不受 cancel 阻断） ----
            if plan.get("teardown"):
                t_recs, _t_stop, _t_trunc, t_conf = self._exec_once(
                    ctx, {"steps": plan["teardown"]}, branch=_br("teardown"), start_no=start_no + len(records),
                    max_steps=max(0, max_steps - len(records)) + len(plan["teardown"]),
                    default_on_error="continue", subflows=merged_subflows, call_depth=call_depth,
                    ignore_cancel=True, stop_event=None, root_dir=root_dir,
                    allow_external_dataset=allow_external_dataset,
                )
                records.extend(t_recs)
                conflicts.extend(t_conf)

        if extra_out is not None:
            extra_out["parallel_conflicts"] = list(conflicts)

        return records, aborted, truncated, cancelled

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
        root_dir: Any = None,
        allow_external_dataset: bool = True,
    ) -> tuple[list[dict[str, Any]], bool, bool, list[str]]:
        nodes, edges = _normalize_graph(plan)
        node_map = {n["id"]: n for n in nodes if isinstance(n, dict) and n.get("id")}
        out_edges: dict[str, dict[str, list[str]]] = {}
        in_edges: dict[str, list[str]] = {nid: [] for nid in node_map}
        in_deg: dict[str, int] = {nid: 0 for nid in node_map}
        for e in edges:
            fr, to, port = e.get("from", ""), e.get("to", ""), e.get("port") or "out"
            if fr in node_map and to in node_map:
                out_edges.setdefault(fr, {}).setdefault(port, []).append(to)
                in_edges.setdefault(to, []).append(fr)
                in_deg[to] = in_deg.get(to, 0) + 1

        roots = [nid for nid, deg in in_deg.items() if deg == 0]
        if not roots and node_map:
            roots = [next(iter(node_map.keys()))]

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
            # control.loop 也遵循汇合去重，避免多分支汇入同一循环导致重复运行
            return bool(nd.get("join") or in_deg.get(nid, 0) > 1)

        records: list[dict[str, Any]] = []
        state: dict[str, Any] = {"n": start_no, "stop": False, "truncated": False, "parallel_conflicts": []}
        joined_stack: list[set[str]] = [set()]
        arrived_stack: list[dict[str, set[str]]] = [{}]
        defer_stack: list[tuple[set[str], list[str]]] = []
        state_lock = ctx._state_lock

        def _is_cancelled() -> bool:
            if ignore_cancel:
                return False
            if stop_event is not None and stop_event.is_set() and not ctx.cancel_token.cancelled:
                ctx.cancel_token.cancel("stop_event")
            return ctx.cancel_token.cancelled

        def _emit_rec(
            target_ctx: RunContext,
            nid: str,
            action: str,
            label: str,
            params: dict[str, Any],
            res: StepResult,
            cur_branch: str,
        ) -> None:
            with state_lock:
                step_no = state["n"]
                state["n"] += 1
            safe_params = redact_sensitive(params)
            rec = res.to_record(step_no, nid, action, label, safe_params, branch=cur_branch)
            # 同步对 actual / error / meta 做脱敏，防止响应体中的 access_token 等明文落盘
            rec["actual"] = redact_sensitive(rec.get("actual"))
            if rec.get("error"):
                rec["error"] = redact_sensitive(rec["error"])
            if rec.get("meta"):
                rec["meta"] = redact_sensitive(rec["meta"])
            saved_files: list[str] = []
            for att in res.attachments:
                saved_files.extend(target_ctx.emit_attachment(att, step_no))
            if saved_files:
                rec["saved_files"] = saved_files
            with state_lock:
                records.append(rec)
            target_ctx.emit_step(rec)
            for m in res.measurements:
                target_ctx.emit_metric(m, step_no)

        def _merge_branch_vars(parent_ctx: RunContext, base_vars: dict[str, Any], branch_results: list[tuple[int, dict[str, Any]]]) -> None:
            written_by: dict[str, tuple[int, Any]] = {}
            for b_idx, b_vars in branch_results:
                for k, v in b_vars.items():
                    changed = (k not in base_vars) or (base_vars[k] != v)
                    if not changed:
                        continue
                    # "last" 是内核每步自动写入的最近输出变量，不是用户业务变量；
                    # 并行分支各自执行不同步骤时必然不同，不应报告为变量冲突。
                    if k == "last":
                        parent_ctx.vars[k] = v
                        continue
                    if k in written_by and written_by[k][1] != v:
                        prev_idx, prev_val = written_by[k]
                        msg = f"并行分支变量冲突: '{k}' (分支 p{prev_idx + 1}={prev_val!r} vs p{b_idx + 1}={v!r})，已按分支顺序取 p{b_idx + 1}"
                        with state_lock:
                            state["parallel_conflicts"].append(msg)
                        parent_ctx.log("kernel", msg)
                    written_by[k] = (b_idx, v)
                    parent_ctx.vars[k] = v

        def _run_targets(
            target_ctx: RunContext,
            targets: list[str],
            cur_branch: str,
            depth: int,
            from_nid: str = "",
            *,
            parallel: bool = False,
            max_workers: int = DEFAULT_MAX_PARALLEL_WORKERS,
            local_joined: set[str] | None = None,
            local_arrived: dict[str, set[str]] | None = None,
            local_defer: list[tuple[set[str], list[str]]] | None = None,
        ) -> None:
            if not targets:
                return
            if len(targets) == 1:
                _visit(
                    target_ctx, targets[0], cur_branch, depth, from_nid=from_nid,
                    local_joined=local_joined, local_arrived=local_arrived, local_defer=local_defer,
                )
                return

            if parallel:
                # 预计算被 >=2 个兄弟分支共同可达的汇合节点，并行结束后统一在父上下文按序执行
                reach_counts: dict[str, int] = {}
                for t in targets:
                    for rn in _reachable([t]):
                        reach_counts[rn] = reach_counts.get(rn, 0) + 1
                shared_joins = {
                    rn for rn, cnt in reach_counts.items()
                    if cnt >= 2 and _is_join_node(rn)
                }
                deferred_list: list[str] = []
                base_vars = dict(target_ctx.vars)
                workers = max(1, min(len(targets), max_workers, DEFAULT_MAX_PARALLEL_WORKERS))

                def _run_one(idx: int, tgt: str) -> tuple[int, dict[str, Any]]:
                    b_ctx = target_ctx.spawn_branch()
                    b_tag = f"{cur_branch}[p{idx + 1}]" if cur_branch else f"p{idx + 1}"
                    b_defer: list[tuple[set[str], list[str]]] = list(local_defer if local_defer is not None else defer_stack)
                    if shared_joins:
                        b_defer.append((shared_joins, deferred_list))
                    b_joined = set(local_joined if local_joined is not None else joined_stack[-1])
                    b_arrived: dict[str, set[str]] = local_arrived if local_arrived is not None else arrived_stack[-1]
                    _visit(
                        b_ctx, tgt, b_tag, depth, from_nid=from_nid,
                        local_joined=b_joined, local_arrived=b_arrived, local_defer=b_defer,
                    )
                    return idx, b_ctx.vars

                branch_outputs: list[tuple[int, dict[str, Any]]] = []
                with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="scptest-fanout") as pool:
                    futs = [pool.submit(_run_one, idx, tgt) for idx, tgt in enumerate(targets)]
                    for fut in futs:
                        branch_outputs.append(fut.result())

                branch_outputs.sort(key=lambda x: x[0])
                _merge_branch_vars(target_ctx, base_vars, branch_outputs)

                # 去重保持稳定顺序后在父上下文执行被延迟的汇合节点
                flushed: set[str] = set()
                for jid in deferred_list:
                    if state["stop"] or _is_cancelled():
                        break
                    if jid in flushed:
                        continue
                    flushed.add(jid)
                    nd = node_map.get(jid) or {}
                    if str(nd.get("join_mode") or "any").lower() == "all":
                        needed = set(in_edges.get(jid) or [])
                        got = (local_arrived if local_arrived is not None else arrived_stack[-1]).get(jid, set())
                        if not needed.issubset(got):
                            continue
                    _visit(
                        target_ctx, jid, cur_branch, depth, from_nid="",
                        local_joined=local_joined, local_arrived=local_arrived, local_defer=local_defer,
                    )
                return

            local_deferred: list[str] = []
            d_stack = local_defer if local_defer is not None else defer_stack
            for idx, tgt in enumerate(targets):
                if state["stop"] or _is_cancelled():
                    break
                rem_reach = _reachable(targets[idx + 1 :]) if idx + 1 < len(targets) else set()
                if rem_reach:
                    d_stack.append((rem_reach, local_deferred))
                try:
                    _visit(
                        target_ctx, tgt, cur_branch, depth, from_nid=from_nid,
                        local_joined=local_joined, local_arrived=local_arrived, local_defer=local_defer,
                    )
                finally:
                    if rem_reach:
                        d_stack.pop()
            flushed_s: set[str] = set()
            for jid in local_deferred:
                if state["stop"] or _is_cancelled():
                    break
                if jid in flushed_s:
                    continue
                flushed_s.add(jid)
                nd = node_map.get(jid) or {}
                if str(nd.get("join_mode") or "any").lower() == "all":
                    needed = set(in_edges.get(jid) or [])
                    got = (local_arrived if local_arrived is not None else arrived_stack[-1]).get(jid, set())
                    if not needed.issubset(got):
                        continue
                _visit(
                    target_ctx, jid, cur_branch, depth, from_nid="",
                    local_joined=local_joined, local_arrived=local_arrived, local_defer=local_defer,
                )

        def _visit(
            v_ctx: RunContext,
            nid: str,
            cur_branch: str,
            depth: int = 0,
            from_nid: str = "",
            *,
            local_joined: set[str] | None = None,
            local_arrived: dict[str, set[str]] | None = None,
            local_defer: list[tuple[set[str], list[str]]] | None = None,
        ) -> None:
            with state_lock:
                if state["stop"] or nid not in node_map:
                    return
                if depth > MAX_GRAPH_DEPTH:
                    state["truncated"] = True
                    state["stop"] = True
                    err = f"图执行深度超过上限 ({MAX_GRAPH_DEPTH})，可能存在环路"
                    hit_depth = True
                else:
                    hit_depth = False
            if hit_depth:
                _emit_rec(v_ctx, nid, "kernel.guard", "深度保护", {}, StepResult(ok=False, passed=False, error=err), cur_branch)
                return
            if _is_cancelled():
                with state_lock:
                    state["stop"] = True
                return
            with state_lock:
                if len(records) >= max_steps:
                    state["truncated"] = True
                    state["stop"] = True
                    return

            node = node_map[nid]
            d_stack = local_defer if local_defer is not None else defer_stack
            cur_joined = local_joined if local_joined is not None else joined_stack[-1]
            cur_arrived = local_arrived if local_arrived is not None else arrived_stack[-1]
            if _is_join_node(nid):
                with state_lock:
                    if from_nid:
                        cur_arrived.setdefault(nid, set()).add(from_nid)
                    for rem_reach, bucket in reversed(d_stack):
                        if nid in rem_reach:
                            if nid not in bucket:
                                bucket.append(nid)
                            return
                    if nid in cur_joined:
                        return
                    if str(node.get("join_mode") or "any").lower() == "all" and from_nid:
                        needed = set(in_edges.get(nid) or [])
                        if not needed.issubset(cur_arrived.get(nid, set())):
                            return
                    cur_joined.add(nid)

            action = str(node.get("action") or "")
            raw_params = dict(node.get("params") or {})
            if node.get("resource") and "resource" not in raw_params:
                raw_params["resource"] = node["resource"]

            raw_label = str(node.get("label") or action)
            try:
                label = str(v_ctx.interpolate(raw_label)) if "{{" in raw_label else raw_label
            except Exception:
                label = raw_label

            # ---- 条件跳过：skip_if_undefined / when ----
            skip_reason = ""
            skip_cfg = node.get("skip_if_undefined")
            if skip_cfg:
                if isinstance(skip_cfg, (list, tuple)):
                    undef = [str(v) for v in skip_cfg if resolve_var_path(v_ctx.vars, str(v)) is _MISSING]
                else:
                    undef = _find_undefined_vars(raw_params, v_ctx.vars)
                if undef:
                    skip_reason = f"未定义变量: {', '.join(undef)}"

            if not skip_reason and node.get("when") not in (None, ""):
                when_expr = str(node["when"]).strip()
                try:
                    cond_ok = bool(safe_eval_expr(when_expr, v_ctx.vars, strict=False))
                except Exception:
                    cond_ok = False
                if not cond_ok:
                    skip_reason = f"条件不满足: {when_expr}"

            if skip_reason:
                _emit_rec(
                    v_ctx,
                    nid,
                    action,
                    label,
                    raw_params,
                    StepResult(ok=True, passed=True, actual=f"skipped ({skip_reason})", meta={"skipped": True, "reason": skip_reason}),
                    cur_branch,
                )
                edge_map = out_edges.get(nid, {})
                next_tgts = edge_map.get("always") or edge_map.get("out") or []
                _run_targets(
                    v_ctx, next_tgts, cur_branch, depth + 1, from_nid=nid,
                    parallel=bool(node.get("parallel", False)),
                    max_workers=int(node.get("max_workers") or DEFAULT_MAX_PARALLEL_WORKERS),
                    local_joined=local_joined, local_arrived=local_arrived, local_defer=local_defer,
                )
                return

            # control.while 的 condition 需要保留原始表达式，每轮动态求值
            raw_while_cond = raw_params.pop("condition", None) if action == "control.while" else None
            try:
                params = v_ctx.interpolate(raw_params)
            except Exception as exc:
                res = StepResult(ok=False, passed=False, error=f"参数插值失败: {exc}")
                v_ctx.last_ok = False
                _emit_rec(v_ctx, nid, action, label, raw_params, res, cur_branch)
                if str(node.get("on_error") or default_on_error) == "stop":
                    with state_lock:
                        state["stop"] = True
                return
            if action == "control.while" and raw_while_cond is not None:
                params["condition"] = raw_while_cond

            on_error = str(node.get("on_error") or default_on_error)
            fan_parallel = bool(node.get("parallel", False))
            fan_workers = int(node.get("max_workers") or DEFAULT_MAX_PARALLEL_WORKERS)

            # ---- 内置图级 loop 节点（body / done 端口） ----
            if action == "control.loop":
                label = str(node.get("label") or "循环")
                v_ctx.emit_step_start(nid, action, label, cur_branch)
                try:
                    raw_cnt = int(params.get("count", 1))
                except (TypeError, ValueError):
                    res = StepResult(ok=False, passed=False, error=f"循环次数非法: {params.get('count')!r}")
                    v_ctx.last_ok = False
                    _emit_rec(v_ctx, nid, action, label, params, res, cur_branch)
                    if on_error == "stop":
                        with state_lock:
                            state["stop"] = True
                    return

                try:
                    explicit_cap = params.get("max_loops") if params.get("max_loops") not in (None, "") else plan.get("max_loops")
                    loop_cap = int(explicit_cap) if explicit_cap not in (None, "") else DEFAULT_MAX_LOOPS
                except (TypeError, ValueError):
                    loop_cap = DEFAULT_MAX_LOOPS
                loop_cap = max(1, min(loop_cap, HARD_MAX_LOOPS))
                capped = raw_cnt > loop_cap
                count = max(0, min(raw_cnt, loop_cap))
                var_name = str(params.get("var") or "i")
                loop_res = StepResult(
                    ok=not capped,
                    passed=not capped,
                    actual=f"{count} 次",
                    error=f"循环次数 {raw_cnt} 超过上限 {loop_cap}，已截断" if capped else "",
                )
                if capped:
                    with state_lock:
                        state["truncated"] = True
                v_ctx.last_ok = loop_res.passed
                _emit_rec(v_ctx, nid, action, label, params, loop_res, cur_branch)
                body_targets = out_edges.get(nid, {}).get("body") or []
                for idx in range(1, count + 1):
                    if state["stop"] or _is_cancelled():
                        break
                    v_ctx.vars[var_name] = idx
                    sub_branch = f"{cur_branch}[{idx}]" if cur_branch else f"loop[{idx}]"
                    _run_targets(
                        v_ctx, body_targets, sub_branch, depth + 1, from_nid=nid,
                        parallel=fan_parallel, max_workers=fan_workers,
                        local_joined=set(), local_arrived={}, local_defer=[],
                    )
                if state["stop"] or _is_cancelled():
                    return
                done_targets = out_edges.get(nid, {}).get("done") or out_edges.get(nid, {}).get("out") or []
                _run_targets(
                    v_ctx, done_targets, cur_branch, depth + 1, from_nid=nid,
                    local_joined=local_joined, local_arrived=local_arrived, local_defer=local_defer,
                )
                return

            # ---- 内置图级 for_each 节点（body / done 端口） ----
            if action == "control.for_each":
                label = str(node.get("label") or "遍历集合")
                v_ctx.emit_step_start(nid, action, label, cur_branch)
                raw_items = params.get("items")
                items_list: list[Any] | None = None
                if isinstance(raw_items, (list, tuple)):
                    items_list = list(raw_items)
                elif isinstance(raw_items, str):
                    try:
                        parsed = json.loads(raw_items)
                        if isinstance(parsed, list):
                            items_list = parsed
                    except Exception:
                        items_list = None
                if items_list is None:
                    res = StepResult(ok=False, passed=False, error=f"for_each 的 items 必须为列表或 JSON 数组，实际: {type(raw_items).__name__}")
                    v_ctx.last_ok = False
                    _emit_rec(v_ctx, nid, action, label, params, res, cur_branch)
                    if on_error == "stop":
                        with state_lock:
                            state["stop"] = True
                    return

                try:
                    explicit_fe_cap = params.get("max_items") if params.get("max_items") not in (None, "") else plan.get("max_loops")
                    fe_cap = int(explicit_fe_cap) if explicit_fe_cap not in (None, "") else DEFAULT_MAX_LOOPS
                except (TypeError, ValueError):
                    fe_cap = DEFAULT_MAX_LOOPS
                max_items = max(1, min(fe_cap, HARD_MAX_LOOPS))
                capped = len(items_list) > max_items
                run_items = items_list[:max_items]
                item_var = str(params.get("var") or "item")
                idx_var = str(params.get("index_var") or "index")
                fe_res = StepResult(
                    ok=not capped,
                    passed=not capped,
                    actual=f"{len(run_items)}/{len(items_list)} 项",
                    error=f"集合长度 {len(items_list)} 超过上限 {max_items}，已截断" if capped else "",
                )
                if capped:
                    with state_lock:
                        state["truncated"] = True
                v_ctx.last_ok = fe_res.passed
                _emit_rec(v_ctx, nid, action, label, params, fe_res, cur_branch)
                body_targets = out_edges.get(nid, {}).get("body") or []
                for idx, item in enumerate(run_items, 1):
                    if state["stop"] or _is_cancelled():
                        break
                    v_ctx.vars[item_var] = item
                    v_ctx.vars[idx_var] = idx
                    sub_branch = f"{cur_branch}[{idx}]" if cur_branch else f"each[{idx}]"
                    _run_targets(
                        v_ctx, body_targets, sub_branch, depth + 1, from_nid=nid,
                        parallel=fan_parallel, max_workers=fan_workers,
                        local_joined=set(), local_arrived={}, local_defer=[],
                    )
                if state["stop"] or _is_cancelled():
                    return
                done_targets = out_edges.get(nid, {}).get("done") or out_edges.get(nid, {}).get("out") or []
                _run_targets(
                    v_ctx, done_targets, cur_branch, depth + 1, from_nid=nid,
                    local_joined=local_joined, local_arrived=local_arrived, local_defer=local_defer,
                )
                return

            # ---- 内置图级 while 节点（body / done 端口，动态表达式条件） ----
            if action == "control.while":
                label = str(node.get("label") or "条件循环")
                v_ctx.emit_step_start(nid, action, label, cur_branch)
                cond_expr = str(params.get("condition") or "").strip()
                try:
                    explicit_w_cap = params.get("max_loops") if params.get("max_loops") not in (None, "") else plan.get("max_loops")
                    w_cap = int(explicit_w_cap) if explicit_w_cap not in (None, "") else DEFAULT_MAX_LOOPS
                    w_cap = max(1, min(w_cap, HARD_MAX_LOOPS))
                    max_iters = max(1, min(int(params.get("max_iters", 50)), w_cap))
                    interval_ms = max(0, int(params.get("interval_ms", 0)))
                except (TypeError, ValueError) as exc:
                    res = StepResult(ok=False, passed=False, error=f"while 参数非法: {exc}")
                    v_ctx.last_ok = False
                    _emit_rec(v_ctx, nid, action, label, params, res, cur_branch)
                    if on_error == "stop":
                        with state_lock:
                            state["stop"] = True
                    return

                var_name = str(params.get("var") or "i")
                body_targets = out_edges.get(nid, {}).get("body") or []

                # 与 control.loop / control.for_each 保持一致：先输出进入记录，保证报告顺序自然
                _emit_rec(
                    v_ctx,
                    nid,
                    action,
                    label,
                    params,
                    StepResult(ok=True, passed=True, actual=f"condition: {cond_expr} (max={max_iters})"),
                    cur_branch,
                )

                def _eval_cond() -> bool:
                    eff = v_ctx.interpolate(cond_expr) if "{{" in cond_expr else cond_expr
                    if isinstance(eff, bool):
                        return eff
                    return bool(safe_eval_expr(str(eff), v_ctx.vars, strict=v_ctx.strict_vars))

                iters = 0
                hit_limit = False
                cond_err = ""
                try:
                    while True:
                        if state["stop"] or _is_cancelled():
                            break
                        if not _eval_cond():
                            break
                        if iters >= max_iters:
                            hit_limit = True
                            break
                        iters += 1
                        v_ctx.vars[var_name] = iters
                        sub_branch = f"{cur_branch}[w{iters}]" if cur_branch else f"while[{iters}]"
                        _run_targets(
                            v_ctx, body_targets, sub_branch, depth + 1, from_nid=nid,
                            parallel=fan_parallel, max_workers=fan_workers,
                            local_joined=set(), local_arrived={}, local_defer=[],
                        )
                        if state["stop"] or _is_cancelled():
                            break
                        if interval_ms > 0:
                            if not ignore_cancel and v_ctx.cancel_token.wait(interval_ms / 1000.0):
                                with state_lock:
                                    state["stop"] = True
                                break
                            if ignore_cancel:
                                time.sleep(interval_ms / 1000.0)
                except Exception as exc:
                    cond_err = f"while 条件求值失败: {exc}"

                if hit_limit:
                    with state_lock:
                        state["truncated"] = True
                ok_w = (not hit_limit) and (not cond_err)
                v_ctx.last_ok = ok_w
                if not ok_w:
                    err_w = cond_err or f"while 超过最大轮询次数 ({max_iters}) 仍未退出"
                    _emit_rec(
                        v_ctx,
                        nid,
                        action,
                        f"{label} (异常退出)",
                        params,
                        StepResult(ok=False, passed=False, actual=f"{iters} 轮", error=err_w),
                        cur_branch,
                    )
                    if on_error == "stop":
                        with state_lock:
                            state["stop"] = True
                        return
                if state["stop"] or _is_cancelled():
                    return
                done_targets = out_edges.get(nid, {}).get("done") or out_edges.get(nid, {}).get("out") or []
                _run_targets(
                    v_ctx, done_targets, cur_branch, depth + 1, from_nid=nid,
                    local_joined=local_joined, local_arrived=local_arrived, local_defer=local_defer,
                )
                return

            # ---- 内置子流程调用节点（control.call_flow） ----
            if action == "control.call_flow":
                fid = str(params.get("flow_id") or "").strip()
                label = str(node.get("label") or f"调用子流程 {fid}")
                v_ctx.emit_step_start(nid, action, label, cur_branch)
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
                        with state_lock:
                            sub_budget = max(0, max_steps - len(records))
                            sub_start_no = state["n"]
                        saved_vars = dict(v_ctx.vars) if bool(params.get("isolate_vars", False)) else None
                        sub_extra: dict[str, Any] = {}
                        if sub_plan.get("vars"):
                            for k, v in sub_plan["vars"].items():
                                v_ctx.vars.setdefault(k, v)
                        try:
                            sub_recs, sub_stop, sub_trunc, sub_cancel = self._exec_plan_body(
                                v_ctx,
                                sub_plan,
                                branch=sub_branch,
                                start_no=sub_start_no,
                                max_steps=sub_budget,
                                default_on_error=default_on_error,
                                subflows=subflows or {},
                                call_depth=call_depth + 1,
                                stop_event=stop_event,
                                root_dir=root_dir,
                                allow_external_dataset=allow_external_dataset,
                                ignore_cancel=ignore_cancel,
                                extra_out=sub_extra,
                            )
                        finally:
                            if saved_vars is not None:
                                v_ctx.vars.clear()
                                v_ctx.vars.update(saved_vars)
                        with state_lock:
                            records.extend(sub_recs)
                            state["n"] += len(sub_recs)
                            if sub_trunc:
                                state["truncated"] = True
                            if sub_stop or sub_cancel:
                                state["stop"] = True
                            sub_conflicts = sub_extra.get("parallel_conflicts") or []
                            if sub_conflicts:
                                state["parallel_conflicts"].extend(sub_conflicts)
                        ok_sub = all(r["passed"] for r in sub_recs) and not sub_stop and not sub_trunc and not sub_cancel
                        res = StepResult(
                            ok=True,
                            passed=ok_sub,
                            actual=f"{sum(1 for r in sub_recs if r['passed'])}/{len(sub_recs)} passed",
                            next_port="pass" if ok_sub else "fail",
                        )
                v_ctx.last_ok = res.passed
                _emit_rec(v_ctx, nid, action, label, params, res, cur_branch)
                if not res.passed and on_error == "stop":
                    with state_lock:
                        state["stop"] = True
                    return
                port = res.next_port or "out"
                edge_map = out_edges.get(nid, {})
                targets = edge_map.get(port)
                if targets is None:
                    targets = edge_map.get("always") or edge_map.get("out") or []
                _run_targets(
                    v_ctx, targets, cur_branch, depth + 1, from_nid=nid,
                    parallel=fan_parallel, max_workers=fan_workers,
                    local_joined=local_joined, local_arrived=local_arrived, local_defer=local_defer,
                )
                return

            # ---- 普通插件步骤 ----
            t0 = time.perf_counter()
            res = StepResult(ok=False, passed=False, error="未执行")
            attempts = 0
            retry_delays_ms: list[int] = []
            explicit_ports = False
            try:
                timeout_raw = node.get("timeout_s")
                timeout_s = float(timeout_raw) if timeout_raw not in (None, "") else None
                retry = max(0, int(node.get("retry") or 0))
                retry_delay_ms = max(0, int(node.get("retry_delay_ms") or 0))
                retry_backoff = max(1.0, float(node.get("retry_backoff") if node.get("retry_backoff") not in (None, "") else 1.0))
                retry_max_delay_ms = max(0, int(node.get("retry_max_delay_ms") if node.get("retry_max_delay_ms") not in (None, "") else 30000))
                retry_jitter = bool(node.get("retry_jitter", False))
                raw_ros = node.get("retry_on_status")
                retry_on_status = {int(x) for x in raw_ros} if isinstance(raw_ros, (list, tuple)) and raw_ros else None
                retry_delays_ms: list[int] = []

                plugin = self.registry.get_step(action)
                raw_step_label = str(node.get("label") or plugin.label or action)
                try:
                    label = str(v_ctx.interpolate(raw_step_label)) if "{{" in raw_step_label else raw_step_label
                except Exception:
                    label = raw_step_label
                explicit_ports = bool(set(plugin.ports) - {"out"})
                v_ctx.emit_step_start(nid, action, label, cur_branch)
                val_err = validate_params(plugin.params_schema, params)
                if val_err:
                    res = StepResult(ok=False, passed=False, error=val_err)
                else:
                    res_key = ""
                    req_name = str(params.get("resource") or "").strip()
                    if req_name:
                        res_key = req_name if req_name in v_ctx.resources else ""
                    elif plugin.required_resource:
                        if "default" in v_ctx.resources:
                            res_key = "default"
                        elif len(v_ctx.resources) == 1:
                            res_key = next(iter(v_ctx.resources.keys()))
                    res_obj = v_ctx.resources.get(res_key) if res_key else None
                    ex_lock = (
                        v_ctx.resource_locks.get(res_key)
                        if (res_obj is not None and getattr(res_obj, "exclusive", False))
                        else None
                    )

                    for attempt in range(retry + 1):
                        if attempt > 0 and _is_cancelled():
                            with state_lock:
                                state["stop"] = True
                            break
                        attempts = attempt + 1
                        if ex_lock is not None:
                            with ex_lock:
                                res, timed_out, live_t = _exec_with_timeout(
                                    v_ctx,
                                    lambda c: plugin.execute(c, params),
                                    timeout_s,
                                )
                                if timed_out and res_obj is not None:
                                    try:
                                        res_obj.reset_on_timeout()
                                    except Exception:
                                        pass
                        else:
                            res, timed_out, live_t = _exec_with_timeout(
                                v_ctx,
                                lambda c: plugin.execute(c, params),
                                timeout_s,
                            )
                            if timed_out:
                                res_name = str(params.get("resource") or "")
                                try:
                                    if plugin.required_resource or res_name:
                                        r_obj = v_ctx.get_resource(res_name or None)
                                        r_obj.reset_on_timeout()
                                except Exception:
                                    pass
                        if timed_out and live_t is not None and live_t.is_alive() and attempt < retry:
                            res.meta["retry_suppressed_after_timeout"] = True
                            v_ctx.log("kernel", f"步骤 {nid} 超时且后台线程未退出，中止重试以防并发污染")
                            break
                        if res.passed:
                            break
                        if attempt < retry:
                            if retry_on_status is not None:
                                got_st = res.meta.get("status_code")
                                if got_st is not None and int(got_st) not in retry_on_status:
                                    break
                            delay_ms = min(float(retry_max_delay_ms), float(retry_delay_ms) * (retry_backoff ** attempt))
                            if retry_jitter and delay_ms > 0:
                                delay_ms *= random.uniform(0.8, 1.2)
                            delay_ms_int = max(0, int(round(delay_ms)))
                            retry_delays_ms.append(delay_ms_int)
                            if delay_ms_int > 0:
                                if not ignore_cancel and v_ctx.cancel_token.wait(delay_ms_int / 1000.0):
                                    with state_lock:
                                        state["stop"] = True
                                    break
                                if ignore_cancel:
                                    time.sleep(delay_ms_int / 1000.0)
            except Exception as exc:
                res = StepResult(ok=False, passed=False, error=str(exc))

            if res.duration_ms <= 0:
                res.duration_ms = (time.perf_counter() - t0) * 1000.0
            if attempts > 1:
                res.meta["attempts"] = attempts
            if retry_delays_ms:
                res.meta["retry_delays_ms"] = retry_delays_ms

            v_ctx.last_ok = res.passed
            if res.output_var is not None:
                v_ctx.vars["last"] = res.output_var
                save_as = str(node.get("save_as") or params.get("save_as") or "").strip()
                if save_as:
                    v_ctx.vars[save_as] = res.output_var

            _emit_rec(v_ctx, nid, action, label, params, res, cur_branch)

            # 展开结构化子步骤（如 shell.exec 读取 result_file 产出的 cases[]），让前端/报告直观展示每条子用例
            if res.sub_steps:
                sub_branch = f"{cur_branch}/{nid}" if cur_branch else nid
                for s_idx, sub in enumerate(res.sub_steps, 1):
                    if not isinstance(sub, dict):
                        continue
                    s_id = str(sub.get("id") or f"c{s_idx}")
                    s_label = str(sub.get("label") or sub.get("name") or s_id)
                    s_passed = bool(sub.get("passed", False))
                    s_ok = bool(sub.get("ok", True))
                    s_actual = sub.get("actual", "")
                    s_err = str(sub.get("error") or "")
                    if not s_passed and not s_err and sub.get("expected") not in (None, ""):
                        s_err = f"期望 {sub.get('expected')!r}，实际 {s_actual!r}"
                    s_dur = 0.0
                    try:
                        s_dur = float(sub.get("duration_ms") or 0.0)
                    except (TypeError, ValueError):
                        pass
                    s_res = StepResult(
                        ok=s_ok,
                        passed=s_passed,
                        actual=s_actual,
                        error=s_err,
                        duration_ms=s_dur,
                        metrics=sub.get("metrics") if isinstance(sub.get("metrics"), dict) else {},
                        meta={"parent_node": nid, **({"expected": sub.get("expected")} if "expected" in sub else {})},
                    )
                    _emit_rec(v_ctx, f"{nid}.{s_id}", str(sub.get("action") or f"{action}.case"), s_label, {}, s_res, sub_branch)

            if not res.passed and on_error == "stop":
                with state_lock:
                    state["stop"] = True
                return

            port = res.next_port or "out"
            edge_map = out_edges.get(nid, {})
            if explicit_ports:
                targets = edge_map.get(port) or edge_map.get("always") or []
            else:
                targets = edge_map.get(port) or edge_map.get("always") or edge_map.get("out") or []
            _run_targets(
                v_ctx, targets, cur_branch, depth + 1, from_nid=nid,
                parallel=fan_parallel, max_workers=fan_workers,
                local_joined=local_joined, local_arrived=local_arrived, local_defer=local_defer,
            )

        _run_targets(ctx, roots, branch, 0, from_nid="")
        return records, state["stop"], state["truncated"], list(state["parallel_conflicts"])
