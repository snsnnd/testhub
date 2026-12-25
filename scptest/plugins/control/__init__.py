# -*- coding: utf-8 -*-
"""通用控制流与断言插件（与任何硬件/软件协议无关）。"""
from __future__ import annotations

from typing import Any

from ...core.assertions import eval_condition
from ...core.contracts import StepPlugin, StepResult
from ...core.registry import PluginRegistry


class SetVarStep(StepPlugin):
    action = "control.set_var"
    group = "控制与断言"
    label = "设置变量"
    color = "#0891b2"
    lane = "control"
    params_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "变量名"},
            "value": {"title": "变量值（支持 {{var}}）"},
        },
        "required": ["name", "value"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        name = str(params.get("name") or "").strip()
        val = params.get("value", "")
        if not name:
            return StepResult(ok=False, passed=False, error="变量名不能为空")
        ctx.vars[name] = val
        return StepResult(ok=True, passed=True, actual=val, output_var=val)


class SleepStep(StepPlugin):
    action = "control.sleep"
    group = "控制与断言"
    label = "等待延时"
    color = "#64748b"
    lane = "control"
    params_schema = {
        "type": "object",
        "properties": {
            "ms": {"type": "integer", "title": "延时(ms)", "default": 100, "minimum": 0},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        ms = max(0, int(params.get("ms", 100)))
        if ctx.cancel_token.wait(ms / 1000.0):
            return StepResult(ok=False, passed=False, actual="cancelled", error=f"等待被取消: {ctx.cancel_token.reason}")
        return StepResult(ok=True, passed=True, actual=f"{ms}ms")


class AssertStep(StepPlugin):
    action = "control.assert"
    group = "控制与断言"
    label = "条件断言"
    color = "#059669"
    lane = "control"
    ports = ["pass", "fail"]
    params_schema = {
        "type": "object",
        "properties": {
            "actual": {"title": "实际值（支持 {{var}}）"},
            "op": {
                "type": "string",
                "title": "比较符",
                "default": "eq",
                "enum": [
                    "eq", "neq", "eq_trim", "neq_trim",
                    "contains", "not_contains", "regex", "range",
                    "gt", "gte", "lt", "lte",
                    "not_empty", "empty", "ok", "fail",
                ],
            },
            "expected": {"title": "期望值"},
            "strip": {"type": "boolean", "title": "比较前去除首尾空白", "default": False},
        },
        "required": ["actual"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        actual = params.get("actual", "")
        op = str(params.get("op") or "eq")
        expected = params.get("expected") if params.get("expected") is not None else ""
        strip = bool(params.get("strip", False))
        passed, err = eval_condition(op, expected, actual, ok=True, strip=strip)
        return StepResult(
            ok=True,
            passed=passed,
            actual=actual if isinstance(actual, (int, float, bool)) else str(actual),
            error=err,
            next_port="pass" if passed else "fail",
        )


class BranchStep(StepPlugin):
    action = "control.branch"
    group = "控制与断言"
    label = "条件分支"
    color = "#7c3aed"
    lane = "control"
    ports = ["true", "false"]
    params_schema = {
        "type": "object",
        "properties": {
            "actual": {"title": "判断值"},
            "op": {
                "type": "string",
                "title": "比较符",
                "default": "eq",
                "enum": [
                    "eq", "neq", "eq_trim", "neq_trim",
                    "contains", "not_contains", "regex", "range",
                    "gt", "gte", "lt", "lte",
                    "not_empty", "empty", "ok", "fail",
                ],
            },
            "expected": {"title": "期望值"},
            "strip": {"type": "boolean", "title": "比较前去除首尾空白", "default": False},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        actual = params.get("actual", "")
        op = str(params.get("op") or "eq")
        expected = params.get("expected") if params.get("expected") is not None else ""
        strip = bool(params.get("strip", False))
        matched, _ = eval_condition(op, expected, actual, ok=True, strip=strip)
        return StepResult(
            ok=True,
            passed=True,
            actual=actual if isinstance(actual, (int, float, bool)) else str(actual),
            next_port="true" if matched else "false",
        )


class SnapshotStep(StepPlugin):
    action = "control.snapshot"
    group = "控制与断言"
    label = "状态快照"
    description = "保存当前资源的配置状态快照，供后续对比（control.diff_check）或恢复（control.restore_snapshot）使用。"
    color = "#0284c7"
    lane = "control"
    params_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "快照名", "default": "base"},
            "resource": {"type": "string", "title": "资源名", "default": "default"},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        snap_name = str(params.get("name") or "base")
        res = ctx.get_resource(params.get("resource"))
        snap = res.snapshot()
        ctx.snapshots[snap_name] = snap
        return StepResult(ok=True, passed=True, actual=f"captured {len(snap)} keys")


class DiffCheckStep(StepPlugin):
    action = "control.diff_check"
    group = "控制与断言"
    label = "快照对比"
    color = "#0369a1"
    lane = "control"
    params_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "快照名", "default": "base"},
            "resource": {"type": "string", "title": "资源名", "default": "default"},
            "expect_changes": {"type": "integer", "title": "期望变更数", "default": 0},
            "ignore_keys": {"type": "array", "title": "忽略的动态字段", "items": {"type": "string"}, "default": []},
            "track_keys": {"type": "array", "title": "仅追踪记录不判失败的动态字段", "items": {"type": "string"}, "default": []},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        import fnmatch

        snap_name = str(params.get("name") or "base")
        expect_changes = int(params.get("expect_changes", 0))
        ignore_patterns = [str(p) for p in (params.get("ignore_keys") or []) if str(p).strip()]
        track_patterns = [str(p) for p in (params.get("track_keys") or []) if str(p).strip()]
        res = ctx.get_resource(params.get("resource"))
        before = ctx.snapshots.get(snap_name) or {}
        after = res.snapshot()
        raw_changes = [k for k in sorted(set(before) | set(after)) if before.get(k) != after.get(k)]
        ignored: list[str] = []
        tracked: list[dict[str, Any]] = []
        changes: list[str] = []
        for k in raw_changes:
            if any(fnmatch.fnmatch(k, pat) for pat in track_patterns):
                tracked.append({"key": k, "before": before.get(k), "after": after.get(k)})
            elif any(fnmatch.fnmatch(k, pat) for pat in ignore_patterns):
                ignored.append(k)
            else:
                changes.append(k)
        passed = len(changes) == expect_changes
        actual_text = len(changes)
        err = "" if passed else f"期望变化 {expect_changes} 项，实际变化 {len(changes)} 项: {changes[:5]}"
        meta: dict[str, Any] = {}
        if ignored:
            meta["ignored_keys"] = ignored
        if tracked:
            meta["tracked_changes"] = tracked
        if changes:
            meta["changed_keys"] = changes
        return StepResult(
            ok=True,
            passed=passed,
            actual=actual_text,
            error=err,
            metrics={
                "diff_count": len(changes),
                "tracked_diff_count": len(tracked),
                "ignored_diff_count": len(ignored),
            },
            meta=meta,
        )


class RestoreSnapshotStep(StepPlugin):
    action = "control.restore_snapshot"
    group = "控制与断言"
    label = "按快照回滚"
    description = "调用资源的 restore(snapshot) 钩子，将漂移参数回滚至指定快照（即使由 shell.exec 外部脚本修改或异常中断也能兜底恢复）。"
    color = "#059669"
    lane = "control"
    params_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "快照名", "default": "base"},
            "resource": {"type": "string", "title": "资源名", "default": "default"},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        snap_name = str(params.get("name") or "base")
        snap = ctx.snapshots.get(snap_name)
        if not isinstance(snap, dict):
            return StepResult(ok=False, passed=False, actual="", error=f"未找到快照: {snap_name!r}")
        res = ctx.get_resource(params.get("resource"))
        out = res.restore(snap)
        if out.get("unsupported"):
            return StepResult(ok=False, passed=False, actual="unsupported", error="当前资源插件未实现 restore() 回滚接口")
        failed = list(out.get("failed") or [])
        restored = int(out.get("restored") or 0)
        skipped = list(out.get("skipped") or [])
        passed = len(failed) == 0
        actual = f"已回滚 {restored} 项" + (f"（跳过动态/脉冲 {len(skipped)} 项）" if skipped else "")
        err = "" if passed else f"回滚失败 {len(failed)} 项: {', '.join(failed[:5])}"
        return StepResult(
            ok=True,
            passed=passed,
            actual=actual,
            error=err,
            metrics={"restored_count": restored, "restore_failed_count": len(failed)},
            meta={"failed": failed, "skipped": skipped},
        )


class AllEqualStep(StepPlugin):
    action = "control.all_equal"
    group = "控制与断言"
    label = "多值一致性断言"
    description = "断言一组结果（如多通道 TCP/UDP 返回）全部完全相等，防止空值或局部不一致。"
    color = "#059669"
    lane = "control"
    params_schema = {
        "type": "object",
        "properties": {
            "values": {"type": "array", "title": "待比较值列表（支持 {{var}}）"},
            "require_non_empty": {"type": "boolean", "title": "禁止全为空（防空跑误判）", "default": True},
        },
        "required": ["values"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        vals = list(params.get("values") or [])
        if len(vals) < 2:
            return StepResult(ok=False, passed=False, actual=str(vals), error="至少需要 2 个值才能做一致性对比")
        norm = [str(v) for v in vals]
        if bool(params.get("require_non_empty", True)) and any(v == "" for v in norm):
            return StepResult(ok=True, passed=False, actual=str(norm), error="存在空值，无法确认多路一致性")
        uniq = list(dict.fromkeys(norm))
        passed = len(uniq) == 1
        return StepResult(
            ok=True,
            passed=passed,
            actual=f"{len(norm)} 路一致: {uniq[0][:80]}" if passed else f"存在 {len(uniq)} 种不同值: {uniq[:3]}",
            error="" if passed else f"多值不一致（共 {len(uniq)} 种）",
            metrics={"value_count": len(norm), "unique_count": len(uniq)},
        )


class CollectStep(StepPlugin):
    action = "control.collect"
    group = "控制与断言"
    label = "收集采样值"
    description = "将循环中产生的耗时或结果追加到列表变量，供 control.aggregate 汇总统计。"
    color = "#0891b2"
    lane = "control"
    params_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "列表变量名", "default": "samples"},
            "value": {"title": "追加值（支持 {{var}}）"},
        },
        "required": ["name", "value"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        name = str(params.get("name") or "").strip()
        if not name:
            return StepResult(ok=False, passed=False, error="变量名不能为空")
        buf = ctx.vars.get(name)
        if not isinstance(buf, list):
            buf = []
            ctx.vars[name] = buf
        buf.append(params.get("value"))
        return StepResult(ok=True, passed=True, actual=f"{name}[{len(buf)}]={params.get('value')}")


class AggregateStep(StepPlugin):
    action = "control.aggregate"
    group = "控制与断言"
    label = "指标聚合与阈值断言"
    description = "对收集的数值列表计算 count/avg/p50/p95/max，可选断言 max_p95、max_value、min_count 或针对状态列表计算 ok_rate。"
    color = "#0369a1"
    lane = "control"
    params_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "列表变量名", "default": "samples"},
            "max_p95": {"type": "number", "title": "P95 上限（可选）"},
            "max_value": {"type": "number", "title": "最大值上限（可选）"},
            "min_count": {"type": "integer", "title": "最小采样数（可选）"},
            "expect_ok_regex": {"type": "string", "title": "按文本列表算成功率时的成功正则（可选）"},
            "min_ok_rate": {"type": "number", "title": "最小成功率 0~100（可选）"},
        },
        "required": ["name"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        import re
        import statistics

        name = str(params.get("name") or "").strip()
        raw = ctx.vars.get(name)
        if not isinstance(raw, list) or not raw:
            return StepResult(ok=True, passed=False, actual="0 samples", error=f"列表变量 {name!r} 为空")
        errs: list[str] = []
        metrics: dict[str, float | int | str | bool] = {"count": len(raw)}
        if params.get("min_count") not in (None, "") and len(raw) < int(params["min_count"]):
            errs.append(f"采样数 {len(raw)} < 最小要求 {params['min_count']}")

        ok_re = str(params.get("expect_ok_regex") or "").strip()
        if ok_re:
            pat = re.compile(ok_re)
            ok_cnt = sum(1 for x in raw if pat.search(str(x)))
            ok_rate = round(ok_cnt / len(raw) * 100.0, 2)
            metrics.update({"ok_count": ok_cnt, "ok_rate": ok_rate})
            if params.get("min_ok_rate") not in (None, "") and ok_rate < float(params["min_ok_rate"]):
                errs.append(f"成功率 {ok_rate}% < 阈值 {params['min_ok_rate']}%")
            actual = f"ok={ok_cnt}/{len(raw)} ({ok_rate}%)"
        else:
            nums = [float(x) for x in raw]
            nums.sort()
            p95_idx = min(len(nums) - 1, max(0, (95 * len(nums) + 99) // 100 - 1))
            avg = round(statistics.mean(nums), 2)
            p50 = round(statistics.median(nums), 2)
            p95 = round(nums[p95_idx], 2)
            mx = round(nums[-1], 2)
            metrics.update({"avg": avg, "p50": p50, "p95": p95, "max": mx, "min": round(nums[0], 2)})
            if params.get("max_p95") not in (None, "") and p95 > float(params["max_p95"]):
                errs.append(f"P95={p95} > 阈值 {params['max_p95']}")
            if params.get("max_value") not in (None, "") and mx > float(params["max_value"]):
                errs.append(f"MAX={mx} > 阈值 {params['max_value']}")
            actual = f"n={len(nums)} avg={avg} p50={p50} p95={p95} max={mx}"
        return StepResult(
            ok=True,
            passed=not errs,
            actual=actual,
            error="; ".join(errs),
            output_var=metrics,
            metrics=metrics,
        )


class CompareLedgersStep(StepPlugin):
    action = "control.compare_ledgers"
    group = "控制与断言"
    label = "多本账交叉对账"
    description = "把多个来源的账目（如触发数/统计计数/通道输出/日志增量/存图增量）放到一起核对是否全部符合预期。"
    color = "#7c3aed"
    lane = "control"
    params_schema = {
        "type": "object",
        "properties": {
            "ledgers": {
                "type": "object",
                "title": "账本映射 {名称: {actual, expected}}",
            },
        },
        "required": ["ledgers"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        ledgers = params.get("ledgers") or {}
        if not isinstance(ledgers, dict) or not ledgers:
            return StepResult(ok=False, passed=False, error="ledgers 必须为非空字典")
        sub_steps: list[dict[str, Any]] = []
        errs: list[str] = []
        for k, spec in ledgers.items():
            if not isinstance(spec, dict):
                continue
            act = spec.get("actual")
            exp = spec.get("expected")
            ok = str(act) == str(exp)
            if not ok:
                errs.append(f"{k}: 期望 {exp!r}, 实际 {act!r}")
            sub_steps.append({
                "id": str(k),
                "label": f"对账：{k}",
                "passed": ok,
                "actual": act,
                "expected": exp,
            })
        ok_cnt = sum(1 for s in sub_steps if s["passed"])
        return StepResult(
            ok=True,
            passed=not errs,
            actual=f"对账一致 {ok_cnt}/{len(sub_steps)}",
            error="; ".join(errs),
            metrics={"ledgers_total": len(sub_steps), "ledgers_matched": ok_cnt},
            sub_steps=sub_steps,
        )


PACK_META = {
    "id": "control",
    "name": "控制与断言",
    "description": "变量、断言、分支、循环、遍历、子流程与快照对比（内核基础能力）",
    "locked": True,
    "order": 1,
}


def register(registry: PluginRegistry) -> None:
    registry.register_step(SetVarStep())
    registry.register_step(SleepStep())
    registry.register_step(AssertStep())
    registry.register_step(BranchStep())
    registry.register_step(SnapshotStep())
    registry.register_step(DiffCheckStep())
    registry.register_step(RestoreSnapshotStep())
    registry.register_step(AllEqualStep())
    registry.register_step(CollectStep())
    registry.register_step(AggregateStep())
    registry.register_step(CompareLedgersStep())
