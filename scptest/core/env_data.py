# -*- coding: utf-8 -*-
"""
环境配置分层（dev / staging / prod）与外部参数化数据源加载（.csv / .json / .yaml / .xlsx）
"""
from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import yaml


def load_env_profile(root_dir: Path, env_name: str) -> dict[str, Any]:
    """加载 environments/<env_name>.yaml|json，返回 {vars: {...}, resources: {...}}。"""
    if not env_name:
        return {}
    env_dir = (Path(root_dir) / "environments").resolve()
    for ext in (".yaml", ".yml", ".json"):
        p = (env_dir / f"{env_name}{ext}").resolve()
        if not p.is_relative_to(env_dir):
            raise ValueError(f"非法环境配置名: {env_name!r}")
        if p.is_file():
            raw = p.read_text(encoding="utf-8")
            data = json.loads(raw) if ext == ".json" else (yaml.safe_load(raw) or {})
            return data if isinstance(data, dict) else {}
    raise FileNotFoundError(f"未找到环境配置: environments/{env_name}.yaml")


def merge_env_into_plan(
    env_profile: dict[str, Any],
    plan: dict[str, Any],
    initial_vars: dict[str, Any] | None = None,
    resources_config: dict[str, dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """合并顺序：plan 默认 < env 配置 < 显式调用参数。"""
    merged_vars: dict[str, Any] = {}
    merged_vars.update(plan.get("vars") or {})
    merged_vars.update(env_profile.get("vars") or {})
    if initial_vars:
        merged_vars.update(initial_vars)

    merged_res: dict[str, dict[str, Any]] = {}
    for k, v in (plan.get("resources") or {}).items():
        merged_res[k] = dict(v)
    for k, v in (env_profile.get("resources") or {}).items():
        cur = dict(merged_res.get(k) or {})
        cur.update(v or {})
        merged_res[k] = cur
    if resources_config:
        for k, v in resources_config.items():
            cur = dict(merged_res.get(k) or {})
            cur.update(v or {})
            merged_res[k] = cur
    return merged_vars, merged_res


def load_dataset_file(path_str: str, base_dir: Path | None = None) -> list[dict[str, Any]]:
    """读取 CSV / JSON / YAML / XLSX 数据源为字典行列表。"""
    p = Path(path_str)
    if not p.is_file() and base_dir is not None:
        p = Path(base_dir) / path_str
    if not p.is_file():
        raise FileNotFoundError(f"未找到数据源文件: {path_str}")

    ext = p.suffix.lower()
    if ext == ".csv":
        with p.open("r", encoding="utf-8-sig", newline="") as f:
            return [dict(row) for row in csv.DictReader(f)]
    if ext == ".json":
        obj = json.loads(p.read_text(encoding="utf-8"))
        return list(obj) if isinstance(obj, list) else [obj]
    if ext in (".yaml", ".yml"):
        obj = yaml.safe_load(p.read_text(encoding="utf-8")) or []
        return list(obj) if isinstance(obj, list) else [obj]
    if ext == ".xlsx":
        from openpyxl import load_workbook
        wb = load_workbook(p, read_only=True, data_only=True)
        try:
            ws = wb.active
            rows = list(ws.iter_rows(values_only=True))
            if not rows:
                return []
            headers = [str(h or f"col_{i}") for i, h in enumerate(rows[0])]
            return [
                {headers[i]: ("" if v is None else v) for i, v in enumerate(r)}
                for r in rows[1:]
            ]
        finally:
            wb.close()
    raise ValueError(f"不支持的数据源格式: {ext}")
