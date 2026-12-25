# -*- coding: utf-8 -*-
"""
微内核公共纯函数（零硬件/协议耦合）：
  - default_root_dir   — 项目根目录解析（脱离 protocol.py）
  - eval_condition     — 通用条件断言求值
  - validate_params    — JSON Schema 基础校验（required / type / enum / min / max）
  - redact_sensitive   — 落盘前敏感字段脱敏
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

_SENSITIVE_KEY_RE = re.compile(
    r"(?:^|[_\-])(password|passwd|pwd|secret|token|access[_\-]?token|refresh[_\-]?token|api[_\-]?key|authorization|auth|credential|set[_\-]?cookie|cookie)(?:$|[_\-])",
    re.IGNORECASE,
)

# 声明性字段容器：键名可能含 token/auth，但值通常是字段名/路径/预期类型字面量，不做值脱敏
_NON_SECRET_CONTAINERS = frozenset({"expect_json", "extract", "extract_headers"})

_SENSITIVE_TEXT_JSON_RE = re.compile(
    r'("(?:access_token|refresh_token|id_token|token|password|passwd|secret|api_key|client_secret)"\s*:\s*")([^"]*)(")',
    re.IGNORECASE,
)
_SENSITIVE_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-+/=]{8,}", re.IGNORECASE)

_FALSY_STRINGS = frozenset({"", "false", "0", "no", "fail", "failed", "error", "err", "none", "null"})


def default_root_dir() -> Path:
    """返回 scptest 项目根目录（不依赖任何硬件协议模块）。"""
    return Path(__file__).resolve().parents[2]


def eval_condition(
    op: str,
    expect_val: Any,
    actual: Any,
    *,
    ok: bool = True,
    strip: bool = False,
) -> tuple[bool, str]:
    """通用条件断言求值。"""
    op_n = str(op or "ok").strip().lower()
    act_s = str(actual if actual is not None else "")
    exp_s = str(expect_val if expect_val is not None else "")

    if op_n == "ok":
        if not ok:
            return False, f"期望成功，实际失败: {act_s}"
        if act_s.strip().lower() in _FALSY_STRINGS and actual in (False, 0, None):
            return False, f"期望成功，实际值判定为假: {act_s}"
        return True, ""

    if op_n == "fail":
        if not ok:
            return True, ""
        if actual in (False, 0, None) or act_s.strip().lower() in _FALSY_STRINGS:
            return True, ""
        return False, f"期望失败/假值，实际返回: {act_s}"

    if not ok:
        return False, f"操作失败无法断言({op_n}): {act_s}"

    if op_n == "eq":
        lhs = act_s.strip() if strip else act_s
        rhs = exp_s.strip() if strip else exp_s
        p = lhs == rhs
        return p, "" if p else f"期望 {rhs!r}，实际 {lhs!r}"

    if op_n == "eq_trim":
        p = act_s.strip() == exp_s.strip()
        return p, "" if p else f"期望(去空白) {exp_s.strip()!r}，实际 {act_s.strip()!r}"

    if op_n == "neq":
        lhs = act_s.strip() if strip else act_s
        rhs = exp_s.strip() if strip else exp_s
        p = lhs != rhs
        return p, "" if p else f"期望不等于 {rhs!r}，实际 {lhs!r}"

    if op_n == "neq_trim":
        p = act_s.strip() != exp_s.strip()
        return p, "" if p else f"期望(去空白)不等于 {exp_s.strip()!r}，实际 {act_s.strip()!r}"

    if op_n == "contains":
        p = exp_s in act_s
        return p, "" if p else f"期望包含 {exp_s!r}，实际 {act_s!r}"

    if op_n == "not_contains":
        p = exp_s not in act_s
        return p, "" if p else f"期望不包含 {exp_s!r}，实际 {act_s!r}"

    if op_n == "not_empty":
        p = bool(act_s.strip())
        return p, "" if p else "期望非空，实际为空"

    if op_n == "empty":
        p = not act_s.strip()
        return p, "" if p else f"期望为空，实际 {act_s!r}"

    if op_n == "regex":
        try:
            p = bool(re.search(exp_s, act_s))
            return p, "" if p else f"正则 {exp_s!r} 未匹配 {act_s!r}"
        except re.error as exc:
            return False, f"断言正则非法: {exc}"

    if op_n == "range":
        try:
            lo_s, hi_s = exp_s.split(",", 1)
            lo, hi = float(lo_s.strip()), float(hi_s.strip())
            if lo > hi:
                return False, f"区间下界大于上界: [{lo}, {hi}]"
            num = float(act_s.strip())
            p = lo <= num <= hi
            return p, "" if p else f"期望区间 [{lo}, {hi}]，实际 {num}"
        except Exception as exc:
            return False, f"区间断言解析失败: {exc}"

    if op_n in ("gt", "gte", "lt", "lte"):
        try:
            lhs_f = float(act_s.strip())
            rhs_f = float(exp_s.strip())
        except Exception as exc:
            return False, f"数值比较解析失败({op_n}): {exc}"
        ok_cmp = {
            "gt": lhs_f > rhs_f,
            "gte": lhs_f >= rhs_f,
            "lt": lhs_f < rhs_f,
            "lte": lhs_f <= rhs_f,
        }[op_n]
        sym = {"gt": ">", "gte": ">=", "lt": "<", "lte": "<="}[op_n]
        return ok_cmp, "" if ok_cmp else f"期望 {lhs_f} {sym} {rhs_f}"

    return False, f"未知断言符: {op_n}"


def _check_type(val: Any, expected_type: str) -> bool:
    if expected_type == "string":
        return isinstance(val, str)
    if expected_type == "boolean":
        return isinstance(val, bool)
    if expected_type == "integer":
        return isinstance(val, int) and not isinstance(val, bool)
    if expected_type == "number":
        return isinstance(val, (int, float)) and not isinstance(val, bool)
    if expected_type == "array":
        return isinstance(val, list)
    if expected_type == "object":
        return isinstance(val, dict)
    return True


def validate_params(schema: dict[str, Any], params: dict[str, Any]) -> str:
    """校验 params 是否满足 params_schema（required / type / enum / minimum / maximum）。"""
    if not isinstance(schema, dict):
        return ""
    required = schema.get("required") or []
    missing = [k for k in required if k not in params or params[k] is None]
    if missing:
        return f"缺少必填参数: {', '.join(missing)}"

    props = schema.get("properties") or {}
    if not isinstance(props, dict):
        return ""

    for k, rule in props.items():
        if k not in params or params[k] is None or not isinstance(rule, dict):
            continue
        val = params[k]
        expected_type = rule.get("type")
        if isinstance(expected_type, str) and not _check_type(val, expected_type):
            return f"参数 '{k}' 类型错误: 期望 {expected_type}，实际 {type(val).__name__} ({val!r})"
        enum_vals = rule.get("enum")
        if isinstance(enum_vals, list) and enum_vals and val not in enum_vals:
            return f"参数 '{k}' 取值非法: {val!r}，允许值为 {enum_vals}"
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            if "minimum" in rule and val < rule["minimum"]:
                return f"参数 '{k}' 小于最小值 {rule['minimum']}: {val}"
            if "maximum" in rule and val > rule["maximum"]:
                return f"参数 '{k}' 大于最大值 {rule['maximum']}: {val}"
    return ""


def redact_text(text: str) -> str:
    """对自由文本 / JSON 响应片段中的敏感值与 Bearer Token 进行脱敏。"""
    if not text:
        return text
    out = _SENSITIVE_TEXT_JSON_RE.sub(lambda m: f"{m.group(1)}***{m.group(3)}", text)
    out = _SENSITIVE_BEARER_RE.sub(lambda m: f"{m.group(1)}***", out)
    return out


def redact_sensitive(obj: Any, *, _parent_key: str = "") -> Any:
    """递归脱敏敏感键与文本中的凭据；跳过 expect_json / extract 等声明容器防止过脱敏。"""
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, dict):
        if _parent_key in _NON_SECRET_CONTAINERS:
            return dict(obj)
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if isinstance(k, str) and _SENSITIVE_KEY_RE.search(k):
                out[k] = "***" if v not in ("", None) else v
            else:
                out[k] = redact_sensitive(v, _parent_key=k if isinstance(k, str) else "")
        return out
    if isinstance(obj, list):
        return [redact_sensitive(x, _parent_key=_parent_key) for x in obj]
    return obj


def _matches_json_type(val: Any, expected: str) -> bool:
    if expected == "null":
        return val is None
    if expected == "string":
        return isinstance(val, str)
    if expected == "boolean":
        return isinstance(val, bool)
    if expected == "integer":
        return isinstance(val, int) and not isinstance(val, bool)
    if expected == "number":
        return isinstance(val, (int, float)) and not isinstance(val, bool)
    if expected == "array":
        return isinstance(val, list)
    if expected == "object":
        return isinstance(val, dict)
    return True


def validate_json_schema(value: Any, schema: dict[str, Any], path: str = "$") -> str:
    """零依赖轻量 JSON Schema 校验器（返回空串表示通过，否则返回具体失败路径与原因）。"""
    if not isinstance(schema, dict):
        return ""
    if "enum" in schema and isinstance(schema["enum"], list):
        if value not in schema["enum"]:
            return f"{path}: 值 {value!r} 不在枚举 {schema['enum']} 内"
    t = schema.get("type")
    if isinstance(t, str):
        if not _matches_json_type(value, t):
            return f"{path}: 期望类型 {t}，实际 {type(value).__name__}"
    elif isinstance(t, list) and t:
        if not any(_matches_json_type(value, str(one)) for one in t):
            return f"{path}: 期望类型 {t}，实际 {type(value).__name__}"

    if isinstance(value, str):
        if "minLength" in schema and len(value) < int(schema["minLength"]):
            return f"{path}: 字符串长度 {len(value)} < minLength {schema['minLength']}"
        if "maxLength" in schema and len(value) > int(schema["maxLength"]):
            return f"{path}: 字符串长度 {len(value)} > maxLength {schema['maxLength']}"
        if "pattern" in schema:
            try:
                if not re.search(str(schema["pattern"]), value):
                    return f"{path}: 字符串 {value!r} 未匹配正则 {schema['pattern']!r}"
            except re.error as exc:
                return f"{path}: schema 正则非法: {exc}"

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            return f"{path}: 数值 {value} < minimum {schema['minimum']}"
        if "maximum" in schema and value > schema["maximum"]:
            return f"{path}: 数值 {value} > maximum {schema['maximum']}"

    if isinstance(value, list):
        if "minItems" in schema and len(value) < int(schema["minItems"]):
            return f"{path}: 数组长度 {len(value)} < minItems {schema['minItems']}"
        if "maxItems" in schema and len(value) > int(schema["maxItems"]):
            return f"{path}: 数组长度 {len(value)} > maxItems {schema['maxItems']}"
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for i, elem in enumerate(value):
                err = validate_json_schema(elem, item_schema, f"{path}[{i}]")
                if err:
                    return err

    if isinstance(value, dict):
        for req_k in schema.get("required") or []:
            if req_k not in value:
                return f"{path}: 缺少必填字段 {req_k!r}"
        props = schema.get("properties") or {}
        if schema.get("additionalProperties") is False and isinstance(props, dict):
            extra = [k for k in value if k not in props]
            if extra:
                return f"{path}: 存在未允许字段 {extra}"
        if isinstance(props, dict):
            for k, sub_s in props.items():
                if k in value and isinstance(sub_s, dict):
                    err = validate_json_schema(value[k], sub_s, f"{path}.{k}")
                    if err:
                        return err
    return ""
