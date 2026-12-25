# -*- coding: utf-8 -*-
"""
插件注册中心（PluginRegistry）
负责管理与自动发现四类插件：
  - StepPlugin       （原子步骤/关键字）
  - ResourcePlugin   （被测资源/设备/服务驱动）
  - ImporterPlugin   （接口描述导入器）
  - ResultListener   （运行生命周期事件监听器）
支持两种自动发现来源：
  1. 本地包（如 scptest.plugins，单模块故障隔离）
  2. Python entry_points（group="scptest.plugins"，支持第三方 pip 包扩展）
"""
from __future__ import annotations

import importlib
import importlib.metadata
import pkgutil
import threading
from typing import Any, Callable, Type

from .contracts import (
    ImporterPlugin,
    ResourcePlugin,
    ResultListener,
    StepPlugin,
)


class PluginRegistry:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._steps: dict[str, StepPlugin] = {}
        self._resources: dict[str, Type[ResourcePlugin]] = {}
        self._importers: dict[str, ImporterPlugin] = {}
        self._listeners: dict[str, Callable[[], ResultListener]] = {}
        self._loaded_packages: set[str] = set()
        self._loaded_ep_groups: set[str] = set()
        self._load_errors: list[dict[str, str]] = []

    def register_step(self, step: StepPlugin) -> None:
        if not step.action:
            raise ValueError(f"StepPlugin 缺少 action: {step}")
        with self._lock:
            self._steps[step.action] = step

    def register_resource(self, resource_cls: Type[ResourcePlugin]) -> None:
        if not resource_cls.resource_type:
            raise ValueError(f"ResourcePlugin 缺少 resource_type: {resource_cls}")
        with self._lock:
            self._resources[resource_cls.resource_type] = resource_cls

    def register_importer(self, importer: ImporterPlugin) -> None:
        if not importer.importer_id:
            raise ValueError(f"ImporterPlugin 缺少 importer_id: {importer}")
        with self._lock:
            self._importers[importer.importer_id] = importer

    def register_listener_factory(self, listener_id: str, factory: Callable[[], ResultListener]) -> None:
        with self._lock:
            self._listeners[listener_id] = factory

    # ---- 查询接口 ----
    def get_step(self, action: str) -> StepPlugin:
        with self._lock:
            if action not in self._steps:
                raise KeyError(f"未注册的步骤插件: {action}")
            return self._steps[action]

    def has_step(self, action: str) -> bool:
        with self._lock:
            return action in self._steps

    def list_steps(self) -> list[dict[str, Any]]:
        with self._lock:
            return [s.describe() for s in self._steps.values()]

    def create_resource(self, resource_type: str) -> ResourcePlugin:
        with self._lock:
            if resource_type not in self._resources:
                raise KeyError(f"未注册的资源插件: {resource_type}")
            cls = self._resources[resource_type]
        return cls()

    def has_resource(self, resource_type: str) -> bool:
        with self._lock:
            return resource_type in self._resources

    def list_resources(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {
                    "resource_type": rtype,
                    "display_name": cls.display_name or rtype,
                    "description": cls.description,
                    "exclusive": bool(getattr(cls, "exclusive", False)),
                    "config_schema": cls.config_schema,
                }
                for rtype, cls in self._resources.items()
            ]

    def get_importer(self, importer_id: str) -> ImporterPlugin:
        with self._lock:
            if importer_id not in self._importers:
                raise KeyError(f"未注册的导入器插件: {importer_id}")
            return self._importers[importer_id]

    def detect_importer(self, filename: str, raw: bytes) -> ImporterPlugin | None:
        lower = filename.lower()
        with self._lock:
            importers = list(self._importers.values())
        # 优先匹配扩展名最具体的导入器
        ext_matched: list[tuple[int, ImporterPlugin]] = []
        for imp in importers:
            best_ext_len = max(
                (len(ext) for ext in imp.extensions if lower.endswith(ext.lower())),
                default=0,
            )
            if best_ext_len > 0:
                ext_matched.append((best_ext_len, imp))
        ext_matched.sort(key=lambda x: x[0], reverse=True)
        for _, imp in ext_matched:
            if imp.can_import(filename, raw):
                return imp
        return None

    def list_importers(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {
                    "importer_id": imp.importer_id,
                    "display_name": imp.display_name or imp.importer_id,
                    "extensions": list(imp.extensions),
                }
                for imp in self._importers.values()
            ]

    def has_listener(self, listener_id: str) -> bool:
        with self._lock:
            return listener_id in self._listeners

    def create_listener(self, listener_id: str) -> ResultListener:
        with self._lock:
            if listener_id not in self._listeners:
                raise KeyError(f"未注册的监听器插件: {listener_id}")
            factory = self._listeners[listener_id]
        return factory()

    def list_load_errors(self) -> list[dict[str, str]]:
        with self._lock:
            return list(self._load_errors)

    def describe_all(self) -> dict[str, Any]:
        """返回全部插件元数据（供 Web UI 动态渲染积木栏与 MCP Server 发现）。"""
        with self._lock:
            return {
                "steps": [s.describe() for s in self._steps.values()],
                "resources": [
                    {
                        "resource_type": rtype,
                        "display_name": cls.display_name or rtype,
                        "description": cls.description,
                        "exclusive": bool(getattr(cls, "exclusive", False)),
                        "config_schema": cls.config_schema,
                    }
                    for rtype, cls in self._resources.items()
                ],
                "importers": [
                    {
                        "importer_id": imp.importer_id,
                        "display_name": imp.display_name or imp.importer_id,
                        "extensions": list(imp.extensions),
                    }
                    for imp in self._importers.values()
                ],
                "listeners": list(self._listeners.keys()),
                "load_errors": list(self._load_errors),
            }

    # ---- 自动发现 ----
    def discover_package(self, package_name: str = "scptest.plugins") -> None:
        with self._lock:
            if package_name in self._loaded_packages:
                return
            try:
                pkg = importlib.import_module(package_name)
            except Exception as exc:
                self._load_errors.append({"source": package_name, "error": str(exc)})
                return
            pkg_path = getattr(pkg, "__path__", None)
            if pkg_path:
                for mod_info in sorted(pkgutil.iter_modules(pkg_path), key=lambda m: m.name):
                    sub_name = f"{package_name}.{mod_info.name}"
                    try:
                        sub = importlib.import_module(sub_name)
                        register_fn = getattr(sub, "register", None)
                        if callable(register_fn):
                            register_fn(self)
                    except Exception as exc:
                        self._load_errors.append({"source": sub_name, "error": str(exc)})
            self._loaded_packages.add(package_name)

    def discover_entry_points(self, group: str = "scptest.plugins") -> None:
        with self._lock:
            if group in self._loaded_ep_groups:
                return
            try:
                eps = importlib.metadata.entry_points(group=group)
            except Exception as exc:
                self._load_errors.append({"source": f"entry_points:{group}", "error": str(exc)})
                return
            for ep in eps:
                try:
                    register_fn = ep.load()
                    if callable(register_fn):
                        register_fn(self)
                except Exception as exc:
                    self._load_errors.append({"source": f"ep:{ep.name}", "error": str(exc)})
            self._loaded_ep_groups.add(group)


_DEFAULT_REGISTRY: PluginRegistry | None = None
_DEFAULT_LOCK = threading.RLock()


def get_default_registry(auto_discover: bool = True) -> PluginRegistry:
    global _DEFAULT_REGISTRY
    with _DEFAULT_LOCK:
        if _DEFAULT_REGISTRY is None:
            _DEFAULT_REGISTRY = PluginRegistry()
        if auto_discover:
            _DEFAULT_REGISTRY.discover_package("scptest.plugins")
            _DEFAULT_REGISTRY.discover_entry_points("scptest.plugins")
        return _DEFAULT_REGISTRY
