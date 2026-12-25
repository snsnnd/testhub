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


def load_env_profile(root_dir: Path, env_name: str, project_id: str = "hub") -> dict[str, Any]:
    """加载 projects/<project_id>/environments/<env_name>.yaml|json，返回 {vars: {...}, resources: {...}}。"""
    if not env_name:
        return {}
    if "/" in env_name or "\\" in env_name or "\x00" in env_name or env_name in (".", ".."):
        raise ValueError(f"非法环境配置名: {env_name!r}")
    if "/" in project_id or "\\" in project_id or "\x00" in project_id or project_id in (".", ".."):
        raise ValueError(f"非法项目 ID: {project_id!r}")
    env_dir = (Path(root_dir) / "projects" / project_id / "environments").resolve()
    for ext in (".yaml", ".yml", ".json"):
        p = (env_dir / f"{env_name}{ext}").resolve()
        if not p.is_relative_to(env_dir):
            raise ValueError(f"非法环境配置名: {env_name!r}")
        if p.is_file():
            raw = p.read_text(encoding="utf-8-sig")
            data = json.loads(raw) if ext == ".json" else (yaml.safe_load(raw) or {})
            return data if isinstance(data, dict) else {}
    raise FileNotFoundError(f"未找到环境配置: projects/{project_id}/environments/{env_name}.yaml")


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


def load_dataset_file(
    path_str: str,
    base_dir: Path | None = None,
    *,
    allow_external: bool = False,
) -> list[dict[str, Any]]:
    """
    读取 CSV / JSON / YAML / XLSX 数据源为字典行列表。
    当传入 base_dir 且 allow_external=False 时，严格禁止路径穿越出 base_dir。
    """
    raw_p = Path(path_str)
    if base_dir is not None:
        base_res = Path(base_dir).resolve()
        candidate = raw_p.resolve() if raw_p.is_absolute() else (base_res / raw_p).resolve()
        if not allow_external and not candidate.is_relative_to(base_res):
            raise ValueError(f"非法数据源路径（超出项目根目录）: {path_str!r}")
        p = candidate
    else:
        p = raw_p

    if not p.is_file():
        raise FileNotFoundError(f"未找到数据源文件: {path_str}")

    ext = p.suffix.lower()
    if ext == ".csv":
        for enc in ("utf-8-sig", "gb18030"):
            try:
                with p.open("r", encoding=enc, newline="") as f:
                    return [dict(row) for row in csv.DictReader(f)]
            except UnicodeDecodeError:
                continue
        raise ValueError(f"CSV 编码无法识别: {path_str}")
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
            headers = [
                f"col_{i}" if (h is None or str(h).strip() == "") else str(h)
                for i, h in enumerate(rows[0])
            ]
            out: list[dict[str, Any]] = []
            for r in rows[1:]:
                row_dict: dict[str, Any] = {}
                for i, h in enumerate(headers):
                    val = r[i] if i < len(r) else ""
                    row_dict[h] = "" if val is None else val
                out.append(row_dict)
            return out
        finally:
            wb.close()
    raise ValueError(f"不支持的数据源格式: {ext}")
