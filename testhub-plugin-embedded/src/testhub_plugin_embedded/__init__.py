# -*- coding: utf-8 -*-
"""TestHub standalone plugin package for the C++ 4-layer Device Gateway & minimal embedded agent."""
from __future__ import annotations

from scptest.core.registry import PluginRegistry

from .importer import EmbeddedSchemaImporter
from .resource import EmbeddedResource
from .steps import all_steps

PACK_META = {
    "id": "embedded",
    "name": "嵌入式设备网关",
    "description": "基于独立 C++ 四层网关进程（Transport/Framer/Session/IPC+Policy）的长连接嵌入式设备控制插件。",
    "locked": False,
    "order": 45,
}


def register(registry: PluginRegistry) -> None:
    registry.register_resource(EmbeddedResource)
    for step in all_steps():
        registry.register_step(step)
    registry.register_importer(EmbeddedSchemaImporter())
