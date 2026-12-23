# -*- coding: utf-8 -*-
"""
可导入、可版本化、可对比的接口定义库 (interfaces/<name>.json)
支持导入来源：
  - .zip  固件包（自动定位 Project/MS1000V01.xml 等工程 XML）
  - .xml  设备工程 XML（兼容标签含括号等非标准 XML，如 <读码超时时间(ms)>）
  - .json 已导出的接口 JSON（user_params.json 格式）
  - .xlsx 接口表 Excel（列：分组 / 组件名 / 参数名 / 默认值 / 类型 / 别名）
"""
from __future__ import annotations

import io
import json
import re
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from .protocol import ROOT_DIR, USER_PARAMS_FILE

INTERFACES_DIR = ROOT_DIR / "interfaces"


def _decode_bytes(raw: bytes) -> str:
    for enc in ("utf-8", "gb18030", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("gb18030", errors="replace")


def _slug_alias(section: str, attr: str, used: set[str]) -> str:
    m = re.search(r"-(\d+)$", section)
    prefix = f"s{m.group(1)}" if m else "sys"
    clean = re.sub(r"[^0-9A-Za-z\u4e00-\u9fa5_]+", "_", attr).strip("_")
    base = f"{prefix}.{clean}"
    alias = base
    i = 2
    while alias in used:
        alias = f"{base}_{i}"
        i += 1
    used.add(alias)
    return alias


def parse_project_xml(xml_text: str, ui_only: bool = True) -> list[dict[str, Any]]:
    """解析 MS1000V01.xml 风格工程文件，兼容 (ms) 等非标准标签。"""
    tag_re = re.compile(r'<(/?)Component(?:\s+name="([^"]*)"\s+type="([^"]*)")?\s*>')
    stack: list[tuple[str, str, int, int]] = []
    blocks: list[tuple[str, str, int, int]] = []
    for m in tag_re.finditer(xml_text):
        if m.group(1) != "/":
            stack.append((m.group(2) or "", m.group(3) or "", m.start(), m.end()))
        elif stack:
            cname, ctype, _s, ist = stack.pop()
            blocks.append((cname, ctype, ist, m.start()))

    def strip_nested(body: str) -> str:
        out, depth, pos = [], 0, 0
        for m in tag_re.finditer(body):
            if depth == 0:
                out.append(body[pos:m.start()])
            depth = max(0, depth - 1) if m.group(1) == "/" else depth + 1
            pos = m.end()
        if depth == 0:
            out.append(body[pos:])
        return "".join(out)

    attr_re = re.compile(r'<([^\s/<>]+)(?:\s+type="([^"]*)")?\s*>(.*?)</\1>', re.S)
    val_re = re.compile(r'<Val>(.*?)</Val>', re.S)
    ui_re = re.compile(r'<UILevel>(.*?)</UILevel>', re.S)

    items: list[dict[str, Any]] = []
    used: set[str] = set()
    for cname, ctype, ist, iend in blocks:
        own = strip_nested(xml_text[ist:iend])
        raw_attrs = []
        section = cname
        for am in attr_re.finditer(own):
            aname = am.group(1)
            atype = am.group(2) or "1"
            abody = am.group(3)
            vm = val_re.search(abody)
            um = ui_re.search(abody)
            dval = vm.group(1).strip() if vm else ("" if "<Val/>" in abody else abody.strip())
            ulvl = um.group(1).strip() if um else ""
            if aname == "用户注释" and dval and dval != "未描述":
                section = dval
            raw_attrs.append((aname, atype, dval, ulvl))

        is_dev_mgmt = cname == "C语言脚本组件-110"
        for aname, atype, dval, ulvl in raw_attrs:
            if ui_only and not is_dev_mgmt and ulvl != "1":
                continue
            if is_dev_mgmt and aname in ("用户注释", "区域位置", "组件源代码文件"):
                continue
            items.append({
                "alias": _slug_alias(section, aname, used),
                "section": section,
                "component": cname,
                "attr": aname,
                "type": atype,
                "default": dval,
            })
    return items


def parse_json_bytes(raw: bytes) -> list[dict[str, Any]]:
    data = json.loads(raw.decode("utf-8"))
    items: list[dict[str, Any]] = []
    used: set[str] = set()
    if isinstance(data, list) and data and "attrs" in data[0]:
        for grp in data:
            sec = grp.get("section", "")
            comp = grp.get("component", "")
            for a in grp.get("attrs", []):
                aname = a["name"]
                items.append({
                    "alias": a.get("alias") or _slug_alias(sec, aname, used),
                    "section": sec,
                    "component": comp,
                    "attr": aname,
                    "type": str(a.get("type", "1")),
                    "default": str(a.get("default", "")),
                })
    elif isinstance(data, list):
        for a in data:
            if "component" in a and "attr" in a:
                sec = a.get("section", a["component"])
                items.append({
                    "alias": a.get("alias") or _slug_alias(sec, a["attr"], used),
                    "section": sec,
                    "component": a["component"],
                    "attr": a["attr"],
                    "type": str(a.get("type", "1")),
                    "default": str(a.get("default", "")),
                })
    elif isinstance(data, dict) and "items" in data:
        return data["items"]
    return items


def parse_xlsx_bytes(raw: bytes) -> list[dict[str, Any]]:
    wb = load_workbook(io.BytesIO(raw), data_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    if len(rows) < 2:
        return []
    items: list[dict[str, Any]] = []
    used: set[str] = set()
    for r in rows[1:]:
        if not r or not r[1] or not r[2]:
            continue
        sec = str(r[0] or r[1]).strip()
        comp = str(r[1]).strip()
        attr = str(r[2]).strip()
        dval = str(r[3] if len(r) > 3 and r[3] is not None else "")
        typ = str(r[4] if len(r) > 4 and r[4] is not None else "1")
        alias = str(r[5]).strip() if len(r) > 5 and r[5] else _slug_alias(sec, attr, used)
        items.append({"alias": alias, "section": sec, "component": comp, "attr": attr, "type": typ, "default": dval})
    return items


def import_interface_file(filename: str, raw: bytes, version_name: str = "") -> dict[str, Any]:
    INTERFACES_DIR.mkdir(parents=True, exist_ok=True)
    ext = Path(filename).suffix.lower()
    if ext == ".zip":
        with zipfile.ZipFile(io.BytesIO(raw), "r") as z:
            target = next((n for n in z.namelist() if n.endswith("MS1000V01.xml")), None)
            if not target:
                target = next((n for n in z.namelist() if n.endswith(".xml") and "Project/" in n), None)
            if not target:
                raise ValueError("ZIP 包内未找到工程 XML（如 Project/MS1000V01.xml）")
            items = parse_project_xml(_decode_bytes(z.read(target)), ui_only=True)
            source_desc = f"{filename}::{target}"
    elif ext == ".xml":
        items = parse_project_xml(_decode_bytes(raw), ui_only=True)
        source_desc = filename
    elif ext == ".json":
        items = parse_json_bytes(raw)
        source_desc = filename
    elif ext == ".xlsx":
        items = parse_xlsx_bytes(raw)
        source_desc = filename
    else:
        raise ValueError(f"不支持的文件格式: {ext}（支持 .zip / .xml / .json / .xlsx）")

    if not items:
        raise ValueError("未解析到任何有效接口参数")

    safe_name = re.sub(r"[^0-9A-Za-z._\-\u4e00-\u9fa5]+", "_", (version_name or Path(filename).stem)).strip("_")
    out = {
        "name": safe_name,
        "source": source_desc,
        "imported_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "count": len(items),
        "sections": sorted({x["section"] for x in items}),
        "items": items,
    }
    out_path = INTERFACES_DIR / f"{safe_name}.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"name": safe_name, "source": source_desc, "count": len(items), "sections": len(out["sections"]), "file": str(out_path)}


def ensure_default_interface() -> None:
    INTERFACES_DIR.mkdir(parents=True, exist_ok=True)
    if not list(INTERFACES_DIR.glob("*.json")) and USER_PARAMS_FILE.is_file():
        import_interface_file("user_params.json", USER_PARAMS_FILE.read_bytes(), version_name="V2.8.25-t-c_default")


def list_interfaces() -> list[dict[str, Any]]:
    ensure_default_interface()
    out = []
    for p in sorted(INTERFACES_DIR.glob("*.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            out.append({
                "name": d.get("name", p.stem),
                "source": d.get("source", p.name),
                "imported_at": d.get("imported_at", ""),
                "count": d.get("count", len(d.get("items", []))),
                "section_count": len(d.get("sections", [])),
            })
        except Exception:
            pass
    return out


def load_interface(name: str = "") -> dict[str, Any]:
    ensure_default_interface()
    if name:
        p = INTERFACES_DIR / (name if name.endswith(".json") else f"{name}.json")
        if not p.is_file():
            raise FileNotFoundError(f"接口版本不存在: {name}")
        return json.loads(p.read_text(encoding="utf-8"))
    files = sorted(INTERFACES_DIR.glob("*.json"))
    if not files:
        return {"name": "empty", "items": [], "count": 0, "sections": []}
    return json.loads(files[0].read_text(encoding="utf-8"))


def delete_interface(name: str) -> None:
    p = INTERFACES_DIR / (name if name.endswith(".json") else f"{name}.json")
    if p.is_file() and p.resolve().parent == INTERFACES_DIR.resolve():
        p.unlink()


def diff_interfaces(base_name: str, target_name: str) -> dict[str, Any]:
    base = load_interface(base_name)
    target = load_interface(target_name)
    bm = {f"{x['component']}.{x['attr']}": x for x in base.get("items", [])}
    tm = {f"{x['component']}.{x['attr']}": x for x in target.get("items", [])}
    added = [tm[k] for k in sorted(set(tm) - set(bm))]
    removed = [bm[k] for k in sorted(set(bm) - set(tm))]
    changed = []
    for k in sorted(set(bm) & set(tm)):
        if str(bm[k].get("default", "")) != str(tm[k].get("default", "")):
            changed.append({"key": k, "section": tm[k]["section"], "before": bm[k].get("default", ""), "after": tm[k].get("default", "")})
    return {
        "base": base_name,
        "target": target_name,
        "added_count": len(added),
        "removed_count": len(removed),
        "changed_count": len(changed),
        "added": added,
        "removed": removed,
        "changed": changed,
    }
