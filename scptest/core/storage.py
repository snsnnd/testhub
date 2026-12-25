# -*- coding: utf-8 -*-
"""
统一存储抽象层（Storage / Repository Interface）
- 当前默认实现：LocalFileStorage（完全兼容现有 profiles/、flows/、interfaces/、runs/ 目录）
- 未来多人协作平台：只需新增 DatabaseStorage / ObjectStorage 实现同一套接口，无需改动内核与插件
"""
from __future__ import annotations

import hashlib
import json
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

import yaml

from .contracts import EntityMeta


def compute_content_hash(data: Any) -> str:
    if isinstance(data, dict) and "content_hash" in data:
        data = {k: v for k, v in data.items() if k != "content_hash"}
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:12]


def _safe_child(base: Path, name: str) -> Path:
    if not isinstance(name, str) or not name or name in (".", "..") or "/" in name or "\\" in name or "\x00" in name:
        raise ValueError(f"非法路径标识: {name!r}")
    base_res = base.resolve()
    target = (base / name).resolve()
    if target == base_res or not target.is_relative_to(base_res):
        raise ValueError(f"非法路径标识: {name!r}")
    return target


class StorageBackend(ABC):
    """存储后端抽象接口（支持多项目 project_id 隔离）。"""

    @abstractmethod
    def list_entities(self, kind: str, project_id: str = "default") -> list[EntityMeta]:
        pass

    @abstractmethod
    def load_entity(self, kind: str, entity_id: str, project_id: str = "default") -> dict[str, Any]:
        pass

    @abstractmethod
    def save_entity(
        self,
        kind: str,
        entity_id: str,
        data: dict[str, Any],
        project_id: str = "default",
        created_by: str = "local",
    ) -> EntityMeta:
        pass

    @abstractmethod
    def create_run_dir(self, run_id: str, project_id: str = "default") -> Path:
        pass

    @abstractmethod
    def list_runs(self, project_id: str = "default") -> list[dict[str, Any]]:
        pass


class LocalFileStorage(StorageBackend):
    """基于本地 YAML / JSON 文件的存储实现（Git 友好、零数据库依赖）。"""

    def __init__(self, root_dir: Path) -> None:
        self.root_dir = Path(root_dir)

    def _kind_dir(self, kind: str, project_id: str = "default") -> Path:
        proj_dir = _safe_child(self.root_dir / "projects", project_id)
        return _safe_child(proj_dir, kind)

    def list_entities(self, kind: str, project_id: str = "default") -> list[EntityMeta]:
        d = self._kind_dir(kind, project_id)
        if not d.is_dir():
            return []
        metas: list[EntityMeta] = []
        for p in sorted(d.iterdir()):
            if not p.is_file() or p.suffix.lower() not in (".yaml", ".yml", ".json"):
                continue
            try:
                data = self._read_file(p)
                metas.append(EntityMeta(
                    id=str(data.get("id") or p.stem),
                    name=str(data.get("name") or p.stem),
                    project_id=str(data.get("project_id") or project_id),
                    version=str(data.get("version") or "1"),
                    content_hash=str(data.get("content_hash") or compute_content_hash(data)),
                    created_by=str(data.get("created_by") or "local"),
                    tags=list(data.get("tags") or []),
                ))
            except Exception:
                continue
        return metas

    def load_entity(self, kind: str, entity_id: str, project_id: str = "default") -> dict[str, Any]:
        d = self._kind_dir(kind, project_id)
        for ext in (".yaml", ".yml", ".json"):
            p = _safe_child(d, f"{entity_id}{ext}")
            if p.is_file():
                data = self._read_file(p)
                data.setdefault("id", entity_id)
                data.setdefault("project_id", project_id)
                data.setdefault("version", "1")
                data.setdefault("created_by", "local")
                data.setdefault("tags", [])
                data["content_hash"] = compute_content_hash(data)
                return data
        raise FileNotFoundError(f"未找到 {kind}/{entity_id} (project={project_id})")

    def save_entity(
        self,
        kind: str,
        entity_id: str,
        data: dict[str, Any],
        project_id: str = "default",
        created_by: str = "local",
    ) -> EntityMeta:
        d = self._kind_dir(kind, project_id)
        d.mkdir(parents=True, exist_ok=True)
        payload = dict(data)
        payload.setdefault("id", entity_id)
        payload.setdefault("name", entity_id)
        payload["project_id"] = project_id
        payload.setdefault("version", "1")
        payload["created_by"] = created_by
        payload.setdefault("tags", [])
        payload["content_hash"] = compute_content_hash(payload)

        fmt = "json" if kind == "interfaces" else "yaml"
        target = _safe_child(d, f"{entity_id}.{fmt}")
        if fmt == "json":
            target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        else:
            target.write_text(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False), encoding="utf-8")

        return EntityMeta(
            id=str(payload["id"]),
            name=str(payload["name"]),
            project_id=project_id,
            version=str(payload["version"]),
            content_hash=str(payload["content_hash"]),
            created_by=created_by,
            tags=list(payload["tags"]),
        )

    def create_run_dir(self, run_id: str, project_id: str = "default") -> Path:
        rdir = _safe_child(self._kind_dir("runs", project_id), run_id)
        rdir.mkdir(parents=True, exist_ok=True)
        return rdir

    def list_runs(self, project_id: str = "default") -> list[dict[str, Any]]:
        d = self._kind_dir("runs", project_id)
        if not d.is_dir():
            return []
        out: list[dict[str, Any]] = []
        for sub in sorted(d.iterdir(), reverse=True):
            if not sub.is_dir():
                continue
            mp = sub / "manifest.json"
            if not mp.is_file():
                continue
            try:
                m = json.loads(mp.read_text(encoding="utf-8"))
                sp = sub / "summary.json"
                s = json.loads(sp.read_text(encoding="utf-8")) if sp.is_file() else {}
                out.append({"run_id": sub.name, "manifest": m, "summary": s})
            except Exception:
                continue
        return out

    @staticmethod
    def _read_file(path: Path) -> dict[str, Any]:
        text = path.read_text(encoding="utf-8")
        if path.suffix.lower() == ".json":
            obj = json.loads(text)
        else:
            obj = yaml.safe_load(text) or {}
        return obj if isinstance(obj, dict) else {"data": obj}
