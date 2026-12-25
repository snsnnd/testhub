# -*- coding: utf-8 -*-
"""Atomic StepPlugins for operating minimal embedded agents via `th_gateway`."""
from __future__ import annotations

import json
import time
from typing import Any

from scptest.core.assertions import eval_condition
from scptest.core.contracts import Metric, StepPlugin, StepResult

from .client import GatewayError
from .resource import EmbeddedResource


def _get_res(ctx: Any, params: dict[str, Any]) -> EmbeddedResource | None:
    if ctx is None:
        return None
    name = str(params.get("resource") or "").strip() or None
    try:
        res = ctx.get_resource(name)
        return res if isinstance(res, EmbeddedResource) else None
    except Exception:
        return None


def _is_cancelled(ctx: Any) -> bool:
    tok = getattr(ctx, "cancel_token", None)
    return tok is not None and tok.cancelled


def _exec_gw(
    ctx: Any,
    params: dict[str, Any],
    method: str,
    payload: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, StepResult | None, float]:
    t0 = time.perf_counter()
    if _is_cancelled(ctx):
        return None, StepResult(ok=False, passed=False, actual="cancelled", error="任务已取消"), 0.0
    res = _get_res(ctx, params)
    if res is None:
        return None, StepResult(ok=False, passed=False, error="未找到 embedded 资源连接"), 0.0
    timeout_ms = params.get("timeout_ms")
    try:
        data = res.request(method, payload, timeout_ms=int(timeout_ms) if timeout_ms else None)
    except GatewayError as exc:
        dt = (time.perf_counter() - t0) * 1000.0
        return None, StepResult(ok=False, passed=False, error=f"[{exc.code}] {exc}", duration_ms=dt), dt
    except Exception as exc:
        dt = (time.perf_counter() - t0) * 1000.0
        return None, StepResult(ok=False, passed=False, error=str(exc), duration_ms=dt), dt
    dt = (time.perf_counter() - t0) * 1000.0
    return data, None, dt


class EmbeddedPingStep(StepPlugin):
    action = "embedded.ping"
    group = "嵌入式设备网关"
    label = "设备心跳探测"
    description = "通过 C++ 网关向嵌入式设备发送心跳，返回运行时间与帧统计。"
    color = "#0f766e"
    lane = "channel"
    required_resource = "embedded"
    params_schema = {
        "type": "object",
        "properties": {
            "timeout_ms": {"type": "integer", "title": "超时(ms)", "default": 2000},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        data, err, dt = _exec_gw(ctx, params, "device.ping")
        if err is not None:
            return err
        assert data is not None
        resp = data.get("response") or {}
        ok = bool(resp.get("ok"))
        rtt = float(data.get("rtt_ms") or dt)
        return StepResult(
            ok=ok,
            passed=ok,
            actual=resp,
            error="" if ok else str(resp.get("error") or "ping failed"),
            duration_ms=dt,
            output_var=resp,
            metrics={"rtt_ms": round(rtt, 2), "uptime_ms": resp.get("uptime_ms", 0)},
            measurements=[Metric(name="rtt_ms", value=round(rtt, 2), unit="ms", passed=ok)],
        )


class EmbeddedInfoStep(StepPlugin):
    action = "embedded.info"
    group = "嵌入式设备网关"
    label = "读取设备身份"
    description = "读取设备型号、固件版本、硬件修订、序列号及参数/IO 数量。"
    color = "#0f766e"
    lane = "channel"
    required_resource = "embedded"
    params_schema = {
        "type": "object",
        "properties": {
            "timeout_ms": {"type": "integer", "title": "超时(ms)", "default": 2000},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        data, err, dt = _exec_gw(ctx, params, "device.info")
        if err is not None:
            return err
        assert data is not None
        resp = data.get("response") or {}
        ok = bool(resp.get("ok"))
        return StepResult(
            ok=ok,
            passed=ok,
            actual=resp,
            error="" if ok else str(resp.get("error") or "info failed"),
            duration_ms=dt,
            output_var=resp,
        )


class EmbeddedGetParamStep(StepPlugin):
    action = "embedded.get_param"
    group = "嵌入式设备网关"
    label = "读取参数"
    description = "按参数名读取设备参数，并可选进行条件断言。"
    color = "#0284c7"
    lane = "channel"
    required_resource = "embedded"
    params_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "参数名"},
            "expect_op": {
                "type": "string",
                "title": "断言符（可选）",
                "enum": ["", "eq", "neq", "gt", "gte", "lt", "lte", "contains", "not_empty"],
                "default": "",
            },
            "expected": {"title": "期望值（可选）", "default": ""},
            "timeout_ms": {"type": "integer", "title": "超时(ms)", "default": 3000},
        },
        "required": ["name"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        name = str(params.get("name") or "").strip()
        if not name:
            return StepResult(ok=False, passed=False, error="参数名不能为空")
        data, err, dt = _exec_gw(ctx, params, "device.param_get", {"name": name})
        if err is not None:
            return err
        assert data is not None
        resp = data.get("response") or {}
        if not resp.get("ok"):
            return StepResult(
                ok=False,
                passed=False,
                actual=resp,
                error=str(resp.get("error") or f"读取参数失败 (code={resp.get('code')})"),
                duration_ms=dt,
                output_var=resp,
            )
        val = resp.get("value")
        op = str(params.get("expect_op") or "").strip()
        passed = True
        msg = ""
        if op:
            passed, msg = eval_condition(op, params.get("expected"), val)
        return StepResult(
            ok=True,
            passed=passed,
            actual=val,
            error=msg,
            duration_ms=dt,
            output_var=resp,
        )


class EmbeddedSetParamStep(StepPlugin):
    action = "embedded.set_param"
    group = "嵌入式设备网关"
    label = "写入参数"
    description = "写入白名单参数（设备端自动校验只读与上下限）；支持 expect_reject 做负向测试。"
    color = "#2563eb"
    lane = "channel"
    required_resource = "embedded"
    params_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "参数名"},
            "value": {"title": "写入值（int/float/bool/string）"},
            "expect_reject": {"type": "boolean", "title": "期望设备拒绝（负向用例）", "default": False},
            "timeout_ms": {"type": "integer", "title": "超时(ms)", "default": 3000},
        },
        "required": ["name", "value"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        name = str(params.get("name") or "").strip()
        if not name:
            return StepResult(ok=False, passed=False, error="参数名不能为空")
        data, err, dt = _exec_gw(ctx, params, "device.param_set", {"name": name, "value": params["value"]})
        if err is not None:
            return err
        assert data is not None
        resp = data.get("response") or {}
        dev_ok = bool(resp.get("ok"))
        expect_reject = bool(params.get("expect_reject", False))
        passed = (not dev_ok) if expect_reject else dev_ok
        if passed:
            error_msg = ""
        elif expect_reject:
            error_msg = f"期望设备拒绝写入 {name}，但实际返回成功"
        else:
            error_msg = str(resp.get("error") or f"写入参数失败 (code={resp.get('code')})")
        return StepResult(
            ok=dev_ok,
            passed=passed,
            actual=resp,
            error=error_msg,
            duration_ms=dt,
            output_var=resp,
        )


class EmbeddedSaveParamsStep(StepPlugin):
    action = "embedded.save_params"
    group = "嵌入式设备网关"
    label = "持久化参数"
    description = "通知设备将当前参数表保存到非易失存储。"
    color = "#0369a1"
    lane = "channel"
    required_resource = "embedded"
    params_schema = {
        "type": "object",
        "properties": {
            "timeout_ms": {"type": "integer", "title": "超时(ms)", "default": 5000},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        data, err, dt = _exec_gw(ctx, params, "device.param_save")
        if err is not None:
            return err
        assert data is not None
        resp = data.get("response") or {}
        ok = bool(resp.get("ok"))
        return StepResult(
            ok=ok,
            passed=ok,
            actual=resp,
            error="" if ok else str(resp.get("error") or "save_params failed"),
            duration_ms=dt,
            output_var=resp,
        )


class EmbeddedIoReadStep(StepPlugin):
    action = "embedded.io_read"
    group = "嵌入式设备网关"
    label = "读取 IO/ADC"
    description = "读取指定 GPIO / PWM / ADC 通道当前值。"
    color = "#7c3aed"
    lane = "channel"
    required_resource = "embedded"
    params_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "通道名（如 LED0/PWM0/ADC0）"},
            "expect_op": {
                "type": "string",
                "title": "断言符（可选）",
                "enum": ["", "eq", "neq", "gt", "gte", "lt", "lte", "range"],
                "default": "",
            },
            "expected": {"title": "期望值（可选）", "default": ""},
            "timeout_ms": {"type": "integer", "title": "超时(ms)", "default": 3000},
        },
        "required": ["name"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        name = str(params.get("name") or "").strip()
        if not name:
            return StepResult(ok=False, passed=False, error="通道名不能为空")
        data, err, dt = _exec_gw(ctx, params, "device.io_read", {"name": name})
        if err is not None:
            return err
        assert data is not None
        resp = data.get("response") or {}
        if not resp.get("ok"):
            return StepResult(
                ok=False,
                passed=False,
                actual=resp,
                error=str(resp.get("error") or "io_read failed"),
                duration_ms=dt,
                output_var=resp,
            )
        val = resp.get("value")
        op = str(params.get("expect_op") or "").strip()
        passed = True
        msg = ""
        if op:
            passed, msg = eval_condition(op, params.get("expected"), val)
        return StepResult(
            ok=True,
            passed=passed,
            actual=val,
            error=msg,
            duration_ms=dt,
            output_var=resp,
        )


class EmbeddedIoWriteStep(StepPlugin):
    action = "embedded.io_write"
    group = "嵌入式设备网关"
    label = "写入 IO/PWM"
    description = "写入可写 GPIO / PWM 通道值；支持 expect_reject 验证安全边界。"
    color = "#6d28d9"
    lane = "channel"
    required_resource = "embedded"
    params_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "通道名（如 LED0/PWM0/RELAY0）"},
            "value": {"title": "写入值（数值或布尔）"},
            "expect_reject": {"type": "boolean", "title": "期望设备拒绝（负向用例）", "default": False},
            "timeout_ms": {"type": "integer", "title": "超时(ms)", "default": 3000},
        },
        "required": ["name", "value"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        name = str(params.get("name") or "").strip()
        if not name:
            return StepResult(ok=False, passed=False, error="通道名不能为空")
        data, err, dt = _exec_gw(ctx, params, "device.io_write", {"name": name, "value": params["value"]})
        if err is not None:
            return err
        assert data is not None
        resp = data.get("response") or {}
        dev_ok = bool(resp.get("ok"))
        expect_reject = bool(params.get("expect_reject", False))
        passed = (not dev_ok) if expect_reject else dev_ok
        error_msg = "" if passed else (
            f"期望设备拒绝写入 {name}，实际成功" if expect_reject else str(resp.get("error") or "io_write failed")
        )
        return StepResult(ok=dev_ok, passed=passed, actual=resp, error=error_msg, duration_ms=dt, output_var=resp)


class EmbeddedDrainLogsStep(StepPlugin):
    action = "embedded.drain_logs"
    group = "嵌入式设备网关"
    label = "拉取设备日志与事件"
    description = "同时拉取网关环形缓冲中的异步 EVT 事件和设备端本地日志队列。"
    color = "#475569"
    lane = "channel"
    required_resource = "embedded"
    params_schema = {
        "type": "object",
        "properties": {
            "max_events": {"type": "integer", "title": "最多拉取事件数", "default": 100},
            "include_device_logs": {"type": "boolean", "title": "同步清空设备端日志队列", "default": True},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        max_ev = max(1, int(params.get("max_events", 100)))
        ev_data, err, dt1 = _exec_gw(ctx, params, "device.events_drain", {"max_count": max_ev})
        if err is not None:
            return err
        assert ev_data is not None
        events = list(ev_data.get("events") or [])
        dev_logs: list[dict[str, Any]] = []
        dt2 = 0.0
        if bool(params.get("include_device_logs", True)):
            lg_data, lg_err, dt2 = _exec_gw(ctx, params, "device.log_drain")
            if lg_err is not None:
                return lg_err
            assert lg_data is not None
            dev_logs = list((lg_data.get("response") or {}).get("logs") or [])
        out = {"events": events, "device_logs": dev_logs}
        return StepResult(
            ok=True,
            passed=True,
            actual=f"events={len(events)}, logs={len(dev_logs)}",
            duration_ms=dt1 + dt2,
            output_var=out,
            metrics={"event_count": len(events), "log_count": len(dev_logs)},
        )


class EmbeddedRebootStep(StepPlugin):
    action = "embedded.reboot"
    group = "嵌入式设备网关"
    label = "重启设备"
    description = "触发设备受控软重启（最小系统会从非易失存储重载参数）。"
    color = "#b45309"
    lane = "channel"
    required_resource = "embedded"
    params_schema = {
        "type": "object",
        "properties": {
            "timeout_ms": {"type": "integer", "title": "超时(ms)", "default": 3000},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        data, err, dt = _exec_gw(ctx, params, "device.reboot")
        if err is not None:
            return err
        assert data is not None
        resp = data.get("response") or {}
        ok = bool(resp.get("ok"))
        return StepResult(
            ok=ok,
            passed=ok,
            actual=resp,
            error="" if ok else str(resp.get("error") or "reboot failed"),
            duration_ms=dt,
            output_var=resp,
        )


class EmbeddedRawRequestStep(StepPlugin):
    action = "embedded.raw_request"
    group = "嵌入式设备网关"
    label = "自定义命令帧"
    description = "通过网关策略校验后发送任意 CmdID 与 JSON 载荷（用于扩展调试与负向协议测试）。"
    color = "#334155"
    lane = "channel"
    required_resource = "embedded"
    params_schema = {
        "type": "object",
        "properties": {
            "cmd": {"type": "integer", "title": "命令 ID（十进制，如 64 对应 0x0040）"},
            "payload": {"type": "string", "title": "JSON 载荷", "default": "{}"},
            "timeout_ms": {"type": "integer", "title": "超时(ms)", "default": 3000},
        },
        "required": ["cmd"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        raw_payload = params.get("payload", "{}")
        if isinstance(raw_payload, str):
            try:
                parsed = json.loads(raw_payload or "{}")
            except json.JSONDecodeError as exc:
                return StepResult(ok=False, passed=False, error=f"payload 不是合法 JSON: {exc}")
        elif isinstance(raw_payload, (dict, list)):
            parsed = raw_payload
        else:
            return StepResult(ok=False, passed=False, error="payload 必须为 JSON 字符串或对象")
        data, err, dt = _exec_gw(ctx, params, "device.request", {"cmd": int(params["cmd"]), "payload": parsed})
        if err is not None:
            return err
        assert data is not None
        resp = data.get("response") or {}
        ok = bool(resp.get("ok", True))
        return StepResult(
            ok=ok,
            passed=ok,
            actual=resp,
            error="" if ok else str(resp.get("error") or "command rejected"),
            duration_ms=dt,
            output_var=resp,
        )


def all_steps() -> list[StepPlugin]:
    return [
        EmbeddedPingStep(),
        EmbeddedInfoStep(),
        EmbeddedGetParamStep(),
        EmbeddedSetParamStep(),
        EmbeddedSaveParamsStep(),
        EmbeddedIoReadStep(),
        EmbeddedIoWriteStep(),
        EmbeddedDrainLogsStep(),
        EmbeddedRebootStep(),
        EmbeddedRawRequestStep(),
    ]
