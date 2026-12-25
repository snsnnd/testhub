# -*- coding: utf-8 -*-
"""
安全 AST 表达式求值器（零 eval / exec，白名单语法与函数）
支持：
  - 字面量：int / float / str / bool / None / list / tuple / dict
  - 变量与路径：count、user.roles[0].name
  - 运算符：+ - * / // %、== != < <= > >= in not in is is not、and or not、三元 a if c else b
  - 函数白名单：len / int / float / str / bool / min / max / abs / round / sum / lower / upper / strip
"""
from __future__ import annotations

import ast
from typing import Any

_SAFE_FUNCS: dict[str, Any] = {
    "len": len,
    "int": int,
    "float": float,
    "str": str,
    "bool": bool,
    "min": min,
    "max": max,
    "abs": abs,
    "round": round,
    "sum": sum,
    "lower": lambda s: str(s).lower(),
    "upper": lambda s: str(s).upper(),
    "strip": lambda s: str(s).strip(),
}

_MISSING = object()
_MAX_SEQ_MULT_LEN = 100_000


def _lookup_attr(obj: Any, name: str) -> Any:
    if name.startswith("_"):
        raise ValueError(f"禁止访问私有属性: {name!r}")
    if isinstance(obj, dict):
        if name in obj:
            return obj[name]
        raise KeyError(f"字典中不存在键: {name!r}")
    raise ValueError(f"不支持属性访问: {type(obj).__name__}.{name}")


def _eval_node(node: ast.AST, vars_map: dict[str, Any], *, strict: bool = False) -> Any:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body, vars_map, strict=strict)

    if isinstance(node, ast.Constant):
        return node.value

    if isinstance(node, ast.Name):
        if node.id in vars_map:
            return vars_map[node.id]
        if node.id == "true":
            return True
        if node.id == "false":
            return False
        if node.id == "null":
            return None
        if strict:
            raise KeyError(f"未定义变量: {node.id}")
        raise KeyError(f"未定义变量: {node.id}")

    if isinstance(node, ast.List):
        return [_eval_node(e, vars_map, strict=strict) for e in node.elts]
    if isinstance(node, ast.Tuple):
        return tuple(_eval_node(e, vars_map, strict=strict) for e in node.elts)
    if isinstance(node, ast.Dict):
        return {
            _eval_node(k, vars_map, strict=strict): _eval_node(v, vars_map, strict=strict)
            for k, v in zip(node.keys, node.values)
            if k is not None
        }

    if isinstance(node, ast.Attribute):
        base = _eval_node(node.value, vars_map, strict=strict)
        return _lookup_attr(base, node.attr)

    if isinstance(node, ast.Subscript):
        base = _eval_node(node.value, vars_map, strict=strict)
        idx = _eval_node(node.slice, vars_map, strict=strict)
        return base[idx]

    if isinstance(node, ast.UnaryOp):
        val = _eval_node(node.operand, vars_map, strict=strict)
        if isinstance(node.op, ast.Not):
            return not val
        if isinstance(node.op, ast.UAdd):
            return +val
        if isinstance(node.op, ast.USub):
            return -val
        raise ValueError(f"不支持的一元运算符: {type(node.op).__name__}")

    if isinstance(node, ast.BinOp):
        lhs = _eval_node(node.left, vars_map, strict=strict)
        rhs = _eval_node(node.right, vars_map, strict=strict)
        op = node.op
        if isinstance(op, ast.Add):
            return lhs + rhs
        if isinstance(op, ast.Sub):
            return lhs - rhs
        if isinstance(op, ast.Mult):
            if isinstance(lhs, (str, bytes, list, tuple)) and isinstance(rhs, int):
                if rhs > 0 and len(lhs) * rhs > _MAX_SEQ_MULT_LEN:
                    raise ValueError(f"序列重复长度超过上限 ({_MAX_SEQ_MULT_LEN})")
            elif isinstance(rhs, (str, bytes, list, tuple)) and isinstance(lhs, int):
                if lhs > 0 and len(rhs) * lhs > _MAX_SEQ_MULT_LEN:
                    raise ValueError(f"序列重复长度超过上限 ({_MAX_SEQ_MULT_LEN})")
            return lhs * rhs
        if isinstance(op, ast.Div):
            return lhs / rhs
        if isinstance(op, ast.FloorDiv):
            return lhs // rhs
        if isinstance(op, ast.Mod):
            return lhs % rhs
        raise ValueError(f"不支持的二元运算符: {type(op).__name__}")

    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            result: Any = True
            for v in node.values:
                result = _eval_node(v, vars_map, strict=strict)
                if not result:
                    return result
            return result
        if isinstance(node.op, ast.Or):
            result = False
            for v in node.values:
                result = _eval_node(v, vars_map, strict=strict)
                if result:
                    return result
            return result
        raise ValueError(f"不支持的布尔运算符: {type(node.op).__name__}")

    if isinstance(node, ast.Compare):
        lhs = _eval_node(node.left, vars_map, strict=strict)
        for op, comp in zip(node.ops, node.comparators):
            rhs = _eval_node(comp, vars_map, strict=strict)
            if isinstance(op, ast.Eq):
                ok = lhs == rhs
            elif isinstance(op, ast.NotEq):
                ok = lhs != rhs
            elif isinstance(op, ast.Lt):
                ok = lhs < rhs
            elif isinstance(op, ast.LtE):
                ok = lhs <= rhs
            elif isinstance(op, ast.Gt):
                ok = lhs > rhs
            elif isinstance(op, ast.GtE):
                ok = lhs >= rhs
            elif isinstance(op, ast.In):
                ok = lhs in rhs
            elif isinstance(op, ast.NotIn):
                ok = lhs not in rhs
            elif isinstance(op, ast.Is):
                ok = lhs is rhs
            elif isinstance(op, ast.IsNot):
                ok = lhs is not rhs
            else:
                raise ValueError(f"不支持的比较运算符: {type(op).__name__}")
            if not ok:
                return False
            lhs = rhs
        return True

    if isinstance(node, ast.IfExp):
        cond = _eval_node(node.test, vars_map, strict=strict)
        return _eval_node(node.body if cond else node.orelse, vars_map, strict=strict)

    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in _SAFE_FUNCS:
            fname = getattr(node.func, "id", type(node.func).__name__)
            raise ValueError(f"禁止调用未授权函数: {fname!r}")
        if node.keywords:
            raise ValueError("表达式函数暂不支持关键字参数")
        args = [_eval_node(a, vars_map, strict=strict) for a in node.args]
        return _SAFE_FUNCS[node.func.id](*args)

    raise ValueError(f"表达式包含不支持的语法: {type(node).__name__}")


def check_expr_syntax(expr: str) -> str:
    """静态检查表达式语法与白名单，合法返回空串，否则返回错误说明。"""
    text = str(expr or "").strip()
    if not text:
        return "表达式不能为空"
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError as exc:
        return f"表达式语法错误: {exc.msg}"
    # 静态遍历禁用不安全节点
    for node in ast.walk(tree):
        if isinstance(node, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp, ast.Await, ast.Yield, ast.NamedExpr)):
            return f"表达式包含不支持的语法: {type(node).__name__}"
        if isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            return f"禁止访问私有属性: {node.attr!r}"
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in _SAFE_FUNCS:
                fname = getattr(node.func, "id", type(node.func).__name__)
                return f"禁止调用未授权函数: {fname!r}"
    return ""


def safe_eval_expr(expr: str, vars_map: dict[str, Any], *, strict: bool = True) -> Any:
    """安全求值表达式（禁用 eval/exec 与未授权调用）。"""
    text = str(expr or "").strip()
    err = check_expr_syntax(text)
    if err:
        raise ValueError(err)
    tree = ast.parse(text, mode="eval")
    return _eval_node(tree, vars_map, strict=strict)
