# -*- coding: utf-8 -*-
"""
拟人操作插件（human）：
  - 以贝塞尔曲线轨迹、加减速缓动、轻微抖动/过冲回正、按键按住时长、
    逐字输入节拍、错字退格重输、对数正态思考停顿等方式模拟真实人工操作速度。
  - 支持固定 seed 复现相同操作节奏；零额外第三方依赖。
  - 删除整个 scptest/plugins/human/ 目录即可完整卸载，不影响微内核及其他插件。
"""
PACK_META = {
    "id": "human",
    "name": "拟人操作",
    "description": "模拟人工节奏的鼠标轨迹、逐字输入、停顿与交互动作",
    "order": 50,
}

from .steps import register

__all__ = ["register"]
