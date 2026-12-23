# -*- coding: utf-8 -*-
"""
插件注册中心（PluginRegistry）
负责管理与自动发现四类插件：
  - StepPlugin       （原子步骤/关键字）
  - ResourcePlugin   （被测资源/设备/服务驱动 + 可选 MockFactory）
  - ImporterPlugin   （接口描述导入器）
  - ResultListener   （运行生命周期事件监听器）
支持两种自动发现来源：
  1. 本地包（如 scptest.plugins）
  2. Python entry_points（group="scptest.plugins"，支持第三方 pip 包扩展）
"""
from __future__ import annotations

import importlib
import importlib.metadata
import pkgutil
from typing import Any, Callable, Type

from .contracts import (
    ImporterPlugin,
    MockFactory,
    ResourcePlugin,
    ResultListener,
    StepPlugin,
)


class PluginRegistry:
    def __init__(self) -> None:
        self._steps: dict[str, StepPlugin] = {}
        self._resources: dict[str, Type[ResourcePlugin]] = {}
        self._mock_factories: dict[str, MockFactory] = {}
        self._importers: dict[str, ImporterPlugin] = {}
        self._listeners: dict[str, Callable[[], ResultListener]] = {}
        self._loaded_packages: set[str] = set()
        self._loaded_ep_groups: set[str] = set()

    def register_step(self, step: StepPlugin) -> None:
        if not step.action:
            raise ValueError(f"StepPlugin 缺少 action: {step}")
        self._steps[step.action] = step

    def register_resource(
        self,
        resource_cls: Type[ResourcePlugin],
        mock_factory: MockFactory | None = None,
    ) -> None:
        if not resource_cls.resource_type:
            raise ValueError(f"ResourcePlugin 缺少 resource_type: {resource_cls}")
        self._resources[resource_cls.resource_type] = resource_cls
        if mock_factory is not None:
            self._mock_factories[resource_cls.resource_type] = mock_factory

    def register_importer(self, importer: ImporterPlugin) -> None:
        if not importer.importer_id:
            raise ValueError(f"ImporterPlugin 缺少 importer_id: {importer}")
        self._importers[importer.importer_id] = importer

    def register_listener_factory(self, listener_id: str, factory: Callable[[], ResultListener]) -> None:
        self._listeners[listener_id] = factory

    # ---- 查询接口 ----
    def get_step(self, action: str) -> StepPlugin:
        if action not in self._steps:
            raise KeyError(f"未注册的步骤插件: {action}")
        return self._steps[action]

    def has_step(self, action: str) -> bool:
        return action in self._steps

    def list_steps(self) -> list[dict[str, Any]]:
        return [s.describe() for s in self._steps.values()]

    def create_resource(
        self,
        resource_type: str,
        use_mock: bool = False,
        mock_options: dict[str, Any] | None = None,
    ) -> ResourcePlugin:
        if use_mock and resource_type in self._mock_factories:
            return self._mock_factories[resource_type](mock_options or {})
        if resource_type not in self._resources:
            raise KeyError(f"未注册的资源插件: {resource_type}")
        return self._resources[resource_type]()

    def list_resources(self) -> list[dict[str, Any]]:
        return [
            {
                "resource_type": rtype,
                "display_name": cls.display_name or rtype,
                "description": cls.description,
                "has_mock": rtype in self._mock_factories,
                "config_schema": cls.config_schema,
            }
            for rtype, cls in self._resources.items()
        ]

    def get_importer(self, importer_id: str) -> ImporterPlugin:
        if importer_id not in self._importers:
            raise KeyError(f"未注册的导入器插件: {importer_id}")
        return self._importers[importer_id]

    def detect_importer(self, filename: str, raw: bytes) -> ImporterPlugin | None:
        for imp in self._importers.values():
            if imp.can_import(filename, raw):
                return imp
        return None

    def list_importers(self) -> list[dict[str, Any]]:
        return [
            {
                "importer_id": imp.importer_id,
                "display_name": imp.display_name or imp.importer_id,
                "extensions": list(imp.extensions),
            }
            for imp in self._importers.values()
        ]

    def create_listener(self, listener_id: str) -> ResultListener:
        if listener_id not in self._listeners:
            raise KeyError(f"未注册的监听器插件: {listener_id}")
        return self._listeners[listener_id]()

    def describe_all(self) -> dict[str, Any]:
        """返回全部插件元数据（供 Web UI 动态渲染积木栏与 MCP Server 发现）。"""
        return {
            "steps": self.list_steps(),
            "resources": self.list_resources(),
            "importers": self.list_importers(),
            "listeners": list(self._listeners.keys()),
        }

    # ---- 自动发现 ----
    def discover_package(self, package_name: str = "scptest.plugins") -> None:
        if package_name in self._loaded_packages:
            return
        pkg = importlib.import_module(package_name)
        pkg_path = getattr(pkg, "__path__", None)
        if pkg_path:
            for mod_info in pkgutil.iter_modules(pkg_path):
                sub_name = f"{package_name}.{mod_info.name}"
                sub = importlib.import_module(sub_name)
                register_fn = getattr(sub, "register", None)
                if callable(register_fn):
                    register_fn(self)
        self._loaded_packages.add(package_name)

    def discover_entry_points(self, group: str = "scptest.plugins") -> None:
        if group in self._loaded_ep_groups:
            return
        eps = importlib.metadata.entry_points(group=group)
        for ep in eps:
            try:
                register_fn = ep.load()
                if callable(register_fn):
                    register_fn(self)
            except Exception:
                continue
        self._loaded_ep_groups.add(group)


_DEFAULT_REGISTRY: PluginRegistry | None = None


def get_default_registry(auto_discover: bool = True) -> PluginRegistry:
    global _DEFAULT_REGISTRY
    if _DEFAULT_REGISTRY is None:
        _DEFAULT_REGISTRY = PluginRegistry()
    if auto_discover:
        _DEFAULT_REGISTRY.discover_package("scptest.plugins")
        _DEFAULT_REGISTRY.discover_entry_points("scptest.plugins")
    return _DEFAULT_REGISTRY
