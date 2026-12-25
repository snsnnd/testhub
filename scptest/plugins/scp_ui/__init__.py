# -*- coding: utf-8 -*-
"""
SCP 上位机专用自动化插件（MGDevConfiger.exe）：
  - 基于 MGManger 真实 C++/Qt 源码与 .ui 定义构建，零额外第三方依赖。
  - 结合 Win32 界面控制（复用 desktop 插件）+ 上位机原生 GBK 调试日志校验 + 截图证据。
  - 删除整个 scptest/plugins/scp_ui/ 目录即可完整卸载，不影响微内核及其他插件。
"""
from .steps import register

__all__ = ["register"]
