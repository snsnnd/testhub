# -*- coding: utf-8 -*-
"""
多项目管理与环境 CRUD（直接以 projects/<project_id>/ 为唯一真源）：
  projects/<project_id>/
  ├── project.yaml        # 名称、描述、default_env、enabled_plugins
  ├── environments/       # 项目专属环境配置（*.local.yaml gitignore）
  ├── flows/              # 项目专属流程
  ├── interfaces/         # 项目专属接口库（OpenAPI / SCP XML 配置集）
  └── runs/               # 项目专属运行记录与复现包
"""
from __future__ import annotations

import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from .context import _VAR_RE
from .storage import _safe_child

_SECRET_KEY_RE = re.compile(r"(password|passwd|secret|token|api[_-]?key|authorization|cookie|private[_-]?key)", re.I)

PLUGIN_PACKS: list[dict[str, Any]] = [
    {
        "id": "control",
        "name": "控制与断言",
        "description": "变量、断言、分支、循环、遍历、子流程与快照对比（内核基础能力）",
        "locked": True,
        "step_prefixes": ["control."],
        "resource_types": [],
        "importer_ids": [],
        "listener_ids": [],
    },
    {
        "id": "reporters",
        "name": "报告与复现包",
        "description": "离线 HTML 报告、JSONL 步骤记录与 1:1 复现包归档（基础能力）",
        "locked": True,
        "step_prefixes": [],
        "resource_types": [],
        "importer_ids": [],
        "listener_ids": ["repro_bundle", "html_report"],
    },
    {
        "id": "http",
        "name": "HTTP / REST 接口",
        "description": "REST 请求、multipart 上传、SHA-256 校验、JSON Schema 与 OpenAPI 导入",
        "locked": False,
        "step_prefixes": ["http."],
        "resource_types": ["http"],
        "importer_ids": ["openapi"],
        "listener_ids": [],
    },
    {
        "id": "scp",
        "name": "SCP 硬件读码器",
        "description": "MS1000 / MS1020 二进制协议参数读写、抓图、触发与固件接口包导入",
        "locked": False,
        "step_prefixes": ["scp."],
        "resource_types": ["scp_reader"],
        "importer_ids": ["scp_xml_zip"],
        "listener_ids": [],
    },
    {
        "id": "shell",
        "name": "Shell / 命令行",
        "description": "本机命令执行、脚本调用与退出码/输出断言",
        "locked": False,
        "step_prefixes": ["shell."],
        "resource_types": [],
        "importer_ids": [],
        "listener_ids": [],
    },
    {
        "id": "manual",
        "name": "人工走查",
        "description": "需人工确认视觉/物理结果的交互步骤",
        "locked": False,
        "step_prefixes": ["manual."],
        "resource_types": [],
        "importer_ids": [],
        "listener_ids": [],
    },
    {
        "id": "desktop",
        "name": "桌面 GUI 自动化",
        "description": "Windows 原生桌面窗口、鼠标、键盘、截图和 DPI 感知自动化",
        "locked": False,
        "step_prefixes": ["desktop."],
        "resource_types": ["desktop"],
        "importer_ids": [],
        "listener_ids": [],
    },
    {
        "id": "browser",
        "name": "浏览器 E2E (Playwright)",
        "description": "Web 页面跳转、输入、点击、断言与截图（需安装 Playwright）",
        "locked": False,
        "step_prefixes": ["browser."],
        "resource_types": ["browser"],
        "importer_ids": [],
        "listener_ids": [],
    },
]

LOCKED_PACK_IDS = frozenset(p["id"] for p in PLUGIN_PACKS if p["locked"])
ALL_PACK_IDS = [p["id"] for p in PLUGIN_PACKS]


def _normalize_id(project_id: str) -> str:
    pid = str(project_id or "").strip()
    if not pid or pid in (".", "..") or "/" in pid or "\\" in pid or "\x00" in pid:
        raise ValueError(f"非法项目 ID: {project_id!r}")
    if not re.fullmatch(r"[0-9A-Za-z._\-]+", pid):
        raise ValueError(f"项目 ID 仅支持字母、数字、点、横线与下划线: {project_id!r}")
    return pid


def _normalize_env_name(env_name: str) -> str:
    name = str(env_name or "").strip()
    if not name or name in (".", "..") or "/" in name or "\\" in name or "\x00" in name:
        raise ValueError(f"非法环境配置名: {env_name!r}")
    return name


def projects_root(root_dir: Path) -> Path:
    return Path(root_dir) / "projects"


def project_dir(root_dir: Path, project_id: str) -> Path:
    pid = _normalize_id(project_id)
    return _safe_child(projects_root(root_dir), pid)


def project_subdir(root_dir: Path, project_id: str, kind: str) -> Path:
    return _safe_child(project_dir(root_dir, project_id), kind)


def _ensure_subdirs(pdir: Path) -> None:
    for sub in ("environments", "flows", "interfaces", "runs"):
        (pdir / sub).mkdir(parents=True, exist_ok=True)


def normalize_enabled_plugins(plugins: list[str] | None) -> list[str]:
    if plugins is None:
        return list(ALL_PACK_IDS)
    chosen = {str(x).strip() for x in plugins if str(x).strip()}
    ordered: list[str] = []
    for pid in ALL_PACK_IDS:
        if pid in LOCKED_PACK_IDS or pid in chosen:
            ordered.append(pid)
    return ordered


def _count_files(path: Path, exts: tuple[str, ...]) -> int:
    if not path.is_dir():
        return 0
    return sum(1 for p in path.iterdir() if p.is_file() and p.suffix.lower() in exts)


def _count_runs(path: Path) -> int:
    if not path.is_dir():
        return 0
    return sum(1 for p in path.iterdir() if p.is_dir() and (p / "manifest.json").is_file())


def list_projects(root_dir: Path) -> list[dict[str, Any]]:
    pr = projects_root(root_dir)
    if not pr.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for d in sorted(pr.iterdir()):
        if not d.is_dir():
            continue
        meta_file = d / "project.yaml"
        if not meta_file.is_file():
            continue
        try:
            data = yaml.safe_load(meta_file.read_text(encoding="utf-8-sig")) or {}
        except Exception:
            data = {}
        pid = d.name
        if_dir = d / "interfaces"
        cfg_dir = if_dir / "configs"
        if_count = _count_files(if_dir, (".json", ".yaml", ".yml")) + _count_files(cfg_dir, (".yaml", ".yml"))
        items.append({
            "id": pid,
            "name": str(data.get("name") or pid),
            "description": str(data.get("description") or ""),
            "default_env": str(data.get("default_env") or ""),
            "enabled_plugins": normalize_enabled_plugins(data.get("enabled_plugins")),
            "flow_count": _count_files(d / "flows", (".yaml", ".yml")),
            "env_count": _count_files(d / "environments", (".yaml", ".yml", ".json")),
            "interface_count": if_count,
            "run_count": _count_runs(d / "runs"),
            "updated_at": str(data.get("updated_at") or ""),
        })
    return items


def load_project(root_dir: Path, project_id: str) -> dict[str, Any]:
    pdir = project_dir(root_dir, project_id)
    meta_file = pdir / "project.yaml"
    if not meta_file.is_file():
        raise FileNotFoundError(f"项目不存在: {project_id}")
    data = yaml.safe_load(meta_file.read_text(encoding="utf-8-sig")) or {}
    return {
        "id": pdir.name,
        "name": str(data.get("name") or pdir.name),
        "description": str(data.get("description") or ""),
        "default_env": str(data.get("default_env") or ""),
        "enabled_plugins": normalize_enabled_plugins(data.get("enabled_plugins")),
        "updated_at": str(data.get("updated_at") or ""),
    }


def save_project(root_dir: Path, data: dict[str, Any]) -> dict[str, Any]:
    pid = _normalize_id(str(data.get("id") or ""))
    pdir = project_dir(root_dir, pid)
    _ensure_subdirs(pdir)
    payload = {
        "id": pid,
        "name": str(data.get("name") or pid).strip() or pid,
        "description": str(data.get("description") or "").strip(),
        "default_env": str(data.get("default_env") or "").strip(),
        "enabled_plugins": normalize_enabled_plugins(data.get("enabled_plugins")),
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    (pdir / "project.yaml").write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return payload


def delete_project(root_dir: Path, project_id: str) -> bool:
    existing = list_projects(root_dir)
    if len(existing) <= 1:
        raise ValueError("至少需要保留一个项目")
    pdir = project_dir(root_dir, project_id)
    if not pdir.is_dir():
        return False
    shutil.rmtree(pdir)
    return True


def is_secret_key(key: str) -> bool:
    return bool(_SECRET_KEY_RE.search(str(key or "")))


def list_envs(root_dir: Path, project_id: str) -> list[dict[str, Any]]:
    edir = project_subdir(root_dir, project_id, "environments")
    if not edir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for p in sorted(edir.iterdir()):
        if not p.is_file() or p.suffix.lower() not in (".yaml", ".yml", ".json"):
            continue
        stem = p.stem
        if stem in seen:
            continue
        seen.add(stem)
        try:
            raw = p.read_text(encoding="utf-8-sig")
            data = json.loads(raw) if p.suffix.lower() == ".json" else (yaml.safe_load(raw) or {})
            if not isinstance(data, dict):
                data = {}
        except Exception:
            data = {}
        vars_map = data.get("vars") or {}
        res_map = data.get("resources") or {}
        out.append({
            "name": stem,
            "is_local": stem.endswith(".local"),
            "description": str(data.get("description") or ""),
            "var_keys": sorted(vars_map.keys()) if isinstance(vars_map, dict) else [],
            "secret_keys": sorted(k for k in (vars_map.keys() if isinstance(vars_map, dict) else []) if is_secret_key(k)),
            "resources": res_map if isinstance(res_map, dict) else {},
        })
    return out


def _env_file_path(root_dir: Path, project_id: str, env_name: str) -> tuple[Path, str]:
    name = _normalize_env_name(env_name)
    edir = project_subdir(root_dir, project_id, "environments")
    for ext in (".yaml", ".yml", ".json"):
        p = _safe_child(edir, f"{name}{ext}")
        if p.is_file():
            return p, ext
    return _safe_child(edir, f"{name}.yaml"), ".yaml"


def load_env(root_dir: Path, project_id: str, env_name: str, *, reveal_secrets: bool = False) -> dict[str, Any]:
    p, ext = _env_file_path(root_dir, project_id, env_name)
    if not p.is_file():
        raise FileNotFoundError(f"项目 {project_id} 中未找到环境配置: {env_name}")
    raw = p.read_text(encoding="utf-8-sig")
    data = json.loads(raw) if ext == ".json" else (yaml.safe_load(raw) or {})
    if not isinstance(data, dict):
        data = {}
    vars_in = data.get("vars") or {}
    secret_keys: list[str] = []
    vars_out: dict[str, Any] = {}
    if isinstance(vars_in, dict):
        for k, v in vars_in.items():
            if is_secret_key(str(k)):
                secret_keys.append(str(k))
                vars_out[str(k)] = v if reveal_secrets else ("__KEEP_SECRET__" if v not in ("", None) else "")
            else:
                vars_out[str(k)] = v
    return {
        "name": p.stem,
        "is_local": p.stem.endswith(".local"),
        "description": str(data.get("description") or ""),
        "resources": data.get("resources") if isinstance(data.get("resources"), dict) else {},
        "vars": vars_out,
        "secret_keys": sorted(secret_keys),
    }


def save_env(root_dir: Path, project_id: str, env_name: str, payload: dict[str, Any]) -> dict[str, Any]:
    name = _normalize_env_name(env_name)
    edir = project_subdir(root_dir, project_id, "environments")
    edir.mkdir(parents=True, exist_ok=True)
    target, ext = _env_file_path(root_dir, project_id, name)

    # 若提交 __KEEP_SECRET__，保留原值避免误覆盖
    old_vars: dict[str, Any] = {}
    if target.is_file():
        try:
            raw_old = target.read_text(encoding="utf-8-sig")
            old_obj = json.loads(raw_old) if ext == ".json" else (yaml.safe_load(raw_old) or {})
            if isinstance(old_obj, dict) and isinstance(old_obj.get("vars"), dict):
                old_vars = old_obj["vars"]
        except Exception:
            old_vars = {}

    new_vars_in = payload.get("vars") if isinstance(payload.get("vars"), dict) else {}
    merged_vars: dict[str, Any] = {}
    for k, v in new_vars_in.items():
        ks = str(k).strip()
        if not ks:
            continue
        if v == "__KEEP_SECRET__" and ks in old_vars:
            merged_vars[ks] = old_vars[ks]
        elif v != "__KEEP_SECRET__":
            merged_vars[ks] = v

    doc: dict[str, Any] = {}
    desc = str(payload.get("description") or "").strip()
    if desc:
        doc["description"] = desc
    doc["resources"] = payload.get("resources") if isinstance(payload.get("resources"), dict) else {}
    doc["vars"] = merged_vars

    if ext == ".json":
        target.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        target.write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return load_env(root_dir, project_id, name, reveal_secrets=False)


def delete_env(root_dir: Path, project_id: str, env_name: str) -> bool:
    p, _ = _env_file_path(root_dir, project_id, env_name)
    if not p.is_file():
        return False
    p.unlink()
    return True


def pack_for_action(action: str) -> str:
    act = str(action or "")
    for p in PLUGIN_PACKS:
        if any(act.startswith(pref) for pref in p["step_prefixes"]):
            return p["id"]
    return "control"


def pack_for_resource(resource_type: str) -> str:
    rt = str(resource_type or "")
    for p in PLUGIN_PACKS:
        if rt in p["resource_types"]:
            return p["id"]
    return "control"


def pack_for_importer(importer_id: str) -> str:
    iid = str(importer_id or "")
    for p in PLUGIN_PACKS:
        if iid in p["importer_ids"]:
            return p["id"]
    return "control"


def pack_for_listener(listener_id: str) -> str:
    lid = str(listener_id or "")
    for p in PLUGIN_PACKS:
        if lid in p["listener_ids"]:
            return p["id"]
    return "reporters"


def annotate_plugins_meta(desc: dict[str, Any], enabled_plugins: list[str] | None = None) -> dict[str, Any]:
    en = set(normalize_enabled_plugins(enabled_plugins))
    raw_steps = desc.get("steps") or []
    raw_resources = desc.get("resources") or []
    raw_importers = desc.get("importers") or []
    active_packs = set()
    for s in raw_steps:
        active_packs.add(pack_for_action(s.get("action", "")))
    for r in raw_resources:
        active_packs.add(pack_for_resource(r.get("resource_type", "")))
    for im in raw_importers:
        active_packs.add(pack_for_importer(im.get("importer_id", "")))
    packs = [
        {**p, "enabled": p["id"] in en}
        for p in PLUGIN_PACKS
        if p.get("locked") or p["id"] in active_packs
    ]
    steps = [
        {**s, "pack_id": pack_for_action(s.get("action", "")), "enabled": pack_for_action(s.get("action", "")) in en}
        for s in raw_steps
    ]
    resources = [
        {**r, "pack_id": pack_for_resource(r.get("resource_type", "")), "enabled": pack_for_resource(r.get("resource_type", "")) in en}
        for r in raw_resources
    ]
    importers = [
        {**im, "pack_id": pack_for_importer(im.get("importer_id", "")), "enabled": pack_for_importer(im.get("importer_id", "")) in en}
        for im in raw_importers
    ]
    listeners = list(desc.get("listeners") or [])
    return {
        "packs": packs,
        "steps": steps,
        "resources": resources,
        "importers": importers,
        "listeners": listeners,
        "load_errors": list(desc.get("load_errors") or []),
    }


def plan_used_packs(plan: dict[str, Any]) -> list[str]:
    used: set[str] = set()
    for section in ("nodes", "steps", "setup", "teardown"):
        for item in (plan.get(section) or []):
            if isinstance(item, dict) and item.get("action"):
                used.add(pack_for_action(str(item["action"])))
    for rcfg in (plan.get("resources") or {}).values():
        if isinstance(rcfg, dict) and rcfg.get("type"):
            used.add(pack_for_resource(str(rcfg["type"])))
    return sorted(used)


def find_plan_template_vars(plan: dict[str, Any]) -> list[str]:
    """扫描流程中引用但未在流程自身 vars 或提取规则中定义的 {{var}} 键名。"""
    defined: set[str] = set((plan.get("vars") or {}).keys())
    referenced: set[str] = set()

    def _collect_defs(node: dict[str, Any]) -> None:
        if node.get("save_as"):
            defined.add(str(node["save_as"]))
        params = node.get("params") or {}
        if not isinstance(params, dict):
            return
        if node.get("action") == "control.set_var" and params.get("name"):
            defined.add(str(params["name"]))
        if node.get("action") == "control.loop" and params.get("var"):
            defined.add(str(params["var"]))
        if node.get("action") == "control.for_each":
            defined.add(str(params.get("var") or "item"))
            defined.add(str(params.get("index_var") or "index"))
        if node.get("action") == "control.while" and params.get("var"):
            defined.add(str(params["var"]))
        for k in ("extract", "extract_headers"):
            ex = params.get(k)
            if isinstance(ex, dict):
                defined.update(str(v) for v in ex.keys())
        for k in ("extract_status", "extract_sha256"):
            if params.get(k):
                defined.add(str(params[k]))

    def _scan_refs(obj: Any) -> None:
        if isinstance(obj, str) and "{{" in obj:
            for m in _VAR_RE.finditer(obj):
                expr = m.group(1).strip()
                if not expr or expr.startswith(("=", "expr:")):
                    continue
                root = re.split(r"[\.\[]", expr, maxsplit=1)[0]
                if root:
                    referenced.add(root)
        elif isinstance(obj, list):
            for x in obj:
                _scan_refs(x)
        elif isinstance(obj, dict):
            for x in obj.values():
                _scan_refs(x)

    for section in ("setup", "nodes", "steps", "teardown"):
        for item in (plan.get(section) or []):
            if isinstance(item, dict):
                _collect_defs(item)
                _scan_refs(item.get("params") or {})

    builtin = {"last", "iteration"}
    return sorted(referenced - defined - builtin)


# ---- 项目级接口库（区分 HTTP OpenAPI 与 SCP 硬件配置集） ----
def list_project_interfaces(root_dir: Path, project_id: str) -> list[dict[str, Any]]:
    if_dir = project_subdir(root_dir, project_id, "interfaces")
    if not if_dir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    # OpenAPI / 通用 JSON/YAML 接口定义
    for p in sorted(if_dir.iterdir()):
        if not p.is_file() or p.suffix.lower() not in (".json", ".yaml", ".yml"):
            continue
        kind = "openapi"
        count = 0
        title = p.stem
        try:
            raw = p.read_text(encoding="utf-8-sig")
            obj = json.loads(raw) if p.suffix.lower() == ".json" else (yaml.safe_load(raw) or {})
            if isinstance(obj, dict) and ("openapi" in obj or "swagger" in obj) and isinstance(obj.get("paths"), dict):
                kind = "openapi"
                title = str((obj.get("info") or {}).get("title") or p.stem)
                count = sum(
                    len([m for m in v.keys() if m.lower() in ("get", "post", "put", "patch", "delete", "head", "options")])
                    for v in obj["paths"].values() if isinstance(v, dict)
                )
            elif isinstance(obj, dict) and isinstance(obj.get("items"), list):
                kind = "scp"
                title = str(obj.get("version") or obj.get("name") or p.stem)
                count = len(obj["items"])
        except Exception:
            pass
        out.append({"name": p.stem, "filename": p.name, "kind": kind, "title": title, "count": count, "source": "root"})
    # SCP 配置集（interfaces/configs/*.yaml）
    cfg_dir = if_dir / "configs"
    if cfg_dir.is_dir():
        for p in sorted(cfg_dir.iterdir()):
            if not p.is_file() or p.suffix.lower() not in (".yaml", ".yml"):
                continue
            try:
                obj = yaml.safe_load(p.read_text(encoding="utf-8-sig")) or {}
                items = obj.get("items") or []
            except Exception:
                obj, items = {}, []
            out.append({
                "name": p.stem,
                "filename": f"configs/{p.name}",
                "kind": "scp",
                "title": str(obj.get("name") or p.stem),
                "count": len(items),
                "source": "configs",
            })
    return out


def load_project_interface(root_dir: Path, project_id: str, name: str, source: str = "root") -> dict[str, Any]:
    if_dir = project_subdir(root_dir, project_id, "interfaces")
    base = (if_dir / "configs") if source == "configs" else if_dir
    for ext in (".json", ".yaml", ".yml"):
        p = _safe_child(base, f"{name}{ext}")
        if p.is_file():
            raw = p.read_text(encoding="utf-8-sig")
            obj = json.loads(raw) if ext == ".json" else (yaml.safe_load(raw) or {})
            if isinstance(obj, dict) and ("openapi" in obj or "swagger" in obj) and isinstance(obj.get("paths"), dict):
                endpoints = []
                for path, methods in obj["paths"].items():
                    if not isinstance(methods, dict):
                        continue
                    for m, op in methods.items():
                        if m.lower() not in ("get", "post", "put", "patch", "delete", "head", "options"):
                            continue
                        if not isinstance(op, dict):
                            continue
                        hdrs = [
                            pr.get("name", "")
                            for pr in (op.get("parameters") or [])
                            if isinstance(pr, dict) and pr.get("in") == "header"
                        ]
                        endpoints.append({
                            "method": m.upper(),
                            "path": path,
                            "summary": str(op.get("summary") or op.get("operationId") or ""),
                            "tags": list(op.get("tags") or []),
                            "headers": hdrs,
                            "has_body": bool(op.get("requestBody")),
                        })
                return {"name": name, "kind": "openapi", "title": str((obj.get("info") or {}).get("title") or name), "endpoints": endpoints}
            items = obj.get("items") or [] if isinstance(obj, dict) else []
            return {"name": name, "kind": "scp", "title": str((obj or {}).get("name") or name), "items": items}
    raise FileNotFoundError(f"项目 {project_id} 中未找到接口集: {name}")
