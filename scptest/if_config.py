# -*- coding: utf-8 -*-
"""
模块 01 接口配置集管理 (interfaces/configs/<name>.yaml)
- 支持从固件 .zip / 工程 .xml / .json / .xlsx 导入生成 YAML 配置集
- 已确认决策：
  1. 刚导入默认全部为 strategy='read'（只读，最安全）
  2. 底层存为可读 YAML，同时支持导出/导入 Excel (.xlsx)
"""
from __future__ import annotations

import io
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill

from . import interfaces
from .protocol import ROOT_DIR

CONFIGS_DIR = ROOT_DIR / "interfaces" / "configs"

STRATEGY_LABELS = {
    "read": "只读",
    "read_write": "读写回读",
    "skip": "跳过",
}

EXPECT_LABELS = {
    "ok": "读通即可",
    "not_empty": "非空",
    "eq_test": "等于测试值",
}

XLSX_HEADERS = ["启用(1/0)", "分类", "别名", "组件名", "属性名", "测试策略(read/read_write/skip)", "测试值", "期望规则(ok/not_empty/eq_test)", "备注"]


def _safe_name(name: str) -> str:
    return re.sub(r"[^0-9A-Za-z._\-\u4e00-\u9fa5]+", "_", name.strip()).strip("_") or "default"


def _make_item_from_raw(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "enabled": True,
        "category": str(raw.get("section") or raw.get("category") or raw.get("component") or "未分类"),
        "alias": str(raw.get("alias") or ""),
        "component": str(raw.get("component") or ""),
        "attr": str(raw.get("attr") or ""),
        "strategy": "read",  # 已确认决策：默认全部只读，最安全
        "test_value": "",
        "expect": "ok",
        "default": str(raw.get("default") or ""),
        "note": "",
    }


def import_to_config(filename: str, raw_bytes: bytes, config_name: str = "") -> dict[str, Any]:
    CONFIGS_DIR.mkdir(parents=True, exist_ok=True)
    ext = Path(filename).suffix.lower()

    # 若上传的是本模块导出的 Excel 配置表（首列为 启用(1/0)）
    if ext == ".xlsx":
        wb = load_workbook(io.BytesIO(raw_bytes), data_only=True)
        ws = wb.active
        rows = list(ws.iter_rows(values_only=True))
        if rows and rows[0] and str(rows[0][0] or "").startswith("启用"):
            items = []
            cats = []
            for r in rows[1:]:
                if not r or not r[3] or not r[4]:
                    continue
                cat = str(r[1] or "未分类").strip()
                if cat not in cats:
                    cats.append(cat)
                st = str(r[5] or "read").strip()
                if st not in STRATEGY_LABELS:
                    st = "read"
                exp = str(r[7] or "ok").strip()
                if exp not in EXPECT_LABELS:
                    exp = "ok"
                items.append({
                    "enabled": str(r[0] if r[0] is not None else "1").strip() not in ("0", "false", "False"),
                    "category": cat,
                    "alias": str(r[2] or f"{r[3]}.{r[4]}").strip(),
                    "component": str(r[3]).strip(),
                    "attr": str(r[4]).strip(),
                    "strategy": st,
                    "test_value": str(r[6] or "") if len(r) > 6 and r[6] is not None else "",
                    "expect": exp,
                    "default": "",
                    "note": str(r[8] or "") if len(r) > 8 and r[8] is not None else "",
                })
            name = _safe_name(config_name or Path(filename).stem)
            cfg = {
                "name": name,
                "source": filename,
                "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "categories": cats,
                "items": items,
            }
            return save_config(cfg)

    # 其余格式 (.zip / .xml / .json / 普通接口 .xlsx) 走 interfaces 解析器
    imp = interfaces.import_interface_file(filename, raw_bytes, version_name=config_name or Path(filename).stem)
    if_doc = interfaces.load_interface(imp["name"])
    items = [_make_item_from_raw(x) for x in if_doc.get("items", [])]
    cats = []
    for it in items:
        if it["category"] not in cats:
            cats.append(it["category"])
    cfg = {
        "name": _safe_name(config_name or imp["name"]),
        "source": imp["source"],
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "categories": cats,
        "items": items,
    }
    return save_config(cfg)


def ensure_seed_config() -> None:
    CONFIGS_DIR.mkdir(parents=True, exist_ok=True)
    if list(CONFIGS_DIR.glob("*.yaml")):
        return
    ifaces = interfaces.list_interfaces()
    if ifaces:
        doc = interfaces.load_interface(ifaces[0]["name"])
        items = [_make_item_from_raw(x) for x in doc.get("items", [])]
        cats = []
        for it in items:
            if it["category"] not in cats:
                cats.append(it["category"])
        save_config({
            "name": _safe_name(ifaces[0]["name"]),
            "source": doc.get("source", ifaces[0]["name"]),
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "categories": cats,
            "items": items,
        })


def list_configs() -> list[dict[str, Any]]:
    ensure_seed_config()
    out = []
    for p in sorted(CONFIGS_DIR.glob("*.yaml")):
        try:
            d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            items = d.get("items", [])
            out.append({
                "name": d.get("name", p.stem),
                "source": d.get("source", ""),
                "updated_at": d.get("updated_at", ""),
                "total": len(items),
                "enabled_count": sum(1 for x in items if x.get("enabled", True)),
                "rw_count": sum(1 for x in items if x.get("strategy") == "read_write"),
                "skip_count": sum(1 for x in items if x.get("strategy") == "skip"),
                "category_count": len(d.get("categories", [])),
            })
        except Exception:
            pass
    return out


def load_config(name: str) -> dict[str, Any]:
    ensure_seed_config()
    p = CONFIGS_DIR / (name if name.endswith(".yaml") else f"{name}.yaml")
    if not p.is_file() or p.resolve().parent != CONFIGS_DIR.resolve():
        raise FileNotFoundError(f"接口配置集不存在: {name}")
    d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    # 保证 categories 包含所有 item.category
    cats = list(d.get("categories") or [])
    for it in d.get("items", []):
        c = it.get("category") or "未分类"
        if c not in cats:
            cats.append(c)
    d["categories"] = cats
    return d


def save_config(cfg: dict[str, Any]) -> dict[str, Any]:
    CONFIGS_DIR.mkdir(parents=True, exist_ok=True)
    name = _safe_name(str(cfg.get("name") or "default"))
    cfg["name"] = name
    cfg["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cats = list(cfg.get("categories") or [])
    for it in cfg.get("items", []):
        c = str(it.get("category") or "未分类")
        it["category"] = c
        if c not in cats:
            cats.append(c)
    cfg["categories"] = cats
    p = CONFIGS_DIR / f"{name}.yaml"
    p.write_text(yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return cfg


def delete_config(name: str) -> None:
    p = CONFIGS_DIR / (name if name.endswith(".yaml") else f"{name}.yaml")
    if p.is_file() and p.resolve().parent == CONFIGS_DIR.resolve():
        p.unlink()


def export_config_xlsx(name: str) -> bytes:
    cfg = load_config(name)
    wb = Workbook()
    ws = wb.active
    ws.title = "接口配置集"
    ws.append(XLSX_HEADERS)
    hfill = PatternFill("solid", fgColor="0F172A")
    hfont = Font(color="FFFFFF", bold=True)
    for col in range(1, len(XLSX_HEADERS) + 1):
        cell = ws.cell(1, col)
        cell.fill = hfill
        cell.font = hfont
        cell.alignment = Alignment(horizontal="center", vertical="center")
    for it in cfg.get("items", []):
        ws.append([
            1 if it.get("enabled", True) else 0,
            it.get("category", ""),
            it.get("alias", ""),
            it.get("component", ""),
            it.get("attr", ""),
            it.get("strategy", "read"),
            it.get("test_value", ""),
            it.get("expect", "ok"),
            it.get("note", ""),
        ])
    for i, w in enumerate([10, 18, 24, 20, 22, 22, 16, 20, 24], 1):
        ws.column_dimensions[ws.cell(1, i).column_letter].width = w
    ws.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
