# -*- coding: utf-8 -*-
"""
SCP 读码器插件包（多文件自包含插件）：
  - steps.py       ScpResource + 12 个 scp.* 原子步骤 + ScpXmlImporter
  - protocol.py    TCP 18066 二进制协议与抓图
  - frame_codec.py 报文编解码
  - interfaces.py  固件包 / XML 解析与版本 Diff
  - if_config.py   SCP 接口配置集管理
  - if_runner.py   SCP 分类批量接口测试

删除整个 scptest/plugins/scp/ 目录即可完整卸载该硬件插件，不影响微内核及其他插件。
"""
from .steps import register

__all__ = ["register"]
