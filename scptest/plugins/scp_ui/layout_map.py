# -*- coding: utf-8 -*-
"""
MGDevConfiger 上位机控件与布局映射表（源自 MGManger/bin/x64/UI/default/*.ui）。
提供：
  - 主框架页签与按钮（f_mainFrame.ui）
  - MS1000 用户配置页控件（objectName / whatsThis / statusTip / 千分比参考坐标）
  - 图像浮动工具栏与右键菜单项（f_image_toolbar.ui / InspectorView.cpp）
  - 数字键盘对话框控件（f_InputNumDlg.ui）
  - 可选的实时 .ui XML 解析器（load_ui_controls）
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

DEFAULT_WINDOW_TITLE = "敏光视觉设备配置界面"
DEFAULT_EXE_CANDIDATES = (
    r"D:\vision_work\测试\配置界面V2.1.3\配置界面V2.1.3\MGDevConfiger.exe",
    r"D:\vision_work\测试\MGManger\MGManger\bin\x64\MGDevConfiger.exe",
)

# f_mainFrame.ui（1027x736）中的关键页签与按钮（窗口千分比坐标 0~1000‰）
MAIN_TABS: dict[str, dict[str, Any]] = {
    "devices": {"label": "设备列表", "object_name": "f_DevInfoTab", "px": 40, "py": 978},
    "config": {"label": "设备配置", "object_name": "f_UserDefineTab", "px": 135, "py": 978},
    "params": {"label": "参数列表", "object_name": "f_PropertyTab", "px": 225, "py": 978},
}

MAIN_BUTTONS: dict[str, dict[str, Any]] = {
    "refresh_devices": {"label": "重新搜索在线设备", "object_name": "f_RefreshButton", "px": 305, "py": 110},
    "add_device": {"label": "添加设备", "object_name": "f_AddDeviceButton", "px": 270, "py": 110},
    "clear_syslog": {"label": "清除系统综合信息", "object_name": "f_btnClear", "px": 950, "py": 970},
    "minimize": {"label": "窗口最小化", "object_name": "f_btnMinimize", "px": 900, "py": 25},
    "maximize": {"label": "窗口最大化", "object_name": "f_btnMaximize", "px": 942, "py": 25},
    "exit": {"label": "窗口关闭", "object_name": "f_btnExit", "px": 980, "py": 25},
}

# 设备树与图像区常用锚点（千分比坐标）
TREE_ANCHORS: dict[str, tuple[int, int]] = {
    "scp_category": (100, 310),
    "first_device_row": (140, 345),
    "image_center": (660, 420),
}

# MS1000.ui（嵌入 f_UserDefineTab）的语义控件映射：
# whatsThis 直接对应 MGDev_ComUi.cpp 绑定的 SCP 组件.属性；
# px/py 为常规 1280x900 左右布局下在主窗口内的千分比参考坐标。
MS1000_CONTROLS: dict[str, dict[str, Any]] = {
    "model": {
        "object_name": "lineEdit_2",
        "class": "QLineEdit",
        "attr": "C语言脚本组件-1.设备型号",
        "label": "设备型号",
        "readonly": True,
        "cursor": "PointingHandCursor",
        "px": 185, "py": 122,
    },
    "work_mode": {
        "object_name": "comboBox_2",
        "class": "QComboBox",
        "attr": "C语言脚本组件-1.工作模式",
        "label": "读码器工作模式",
        "items": ["视频流模式", "触发模式"],
        "px": 256, "py": 212,
    },
    "trigger": {
        "object_name": "pushButton",
        "class": "QPushButton",
        "attr": "C语言脚本组件-1.命令触发读码",
        "label": "▶",
        "px": 256, "py": 296,
    },
    "stop": {
        "object_name": "pushButton_3",
        "class": "QPushButton",
        "attr": "C语言脚本组件-1.命令停止读码",
        "label": "■",
        "px": 256, "py": 344,
    },
    "exposure": {
        "object_name": "lineEdit",
        "class": "QLineEdit",
        "attr": "敏光MIPI相机-3.曝光时间(ms)",
        "label": "曝光时间（毫秒）",
        "px": 256, "py": 392,
    },
    "gain": {
        "object_name": "lineEdit_3",
        "class": "QLineEdit",
        "attr": "敏光MIPI相机-3.增益",
        "label": "增益",
        "px": 256, "py": 438,
    },
    "fps": {
        "object_name": "lineEdit_4",
        "class": "QLineEdit",
        "attr": "敏光MIPI相机-3.帧率",
        "label": "帧率",
        "px": 256, "py": 484,
    },
    "save": {
        "object_name": "pushButton_4",
        "class": "QPushButton",
        "attr": "C语言脚本组件-1.保存配置参数",
        "label": "保存参数",
        "px": 256, "py": 532,
    },
    "reboot": {
        "object_name": "pushButton_5",
        "class": "QPushButton",
        "attr": "C语言脚本组件-110.一键重启",
        "label": "一键重启",
        "status_tip": "popup;确定要重启吗？",
        "px": 256, "py": 580,
    },
    "stats_ok": {
        "object_name": "checkBox",
        "class": "QCheckBox",
        "attr": "C语言脚本组件-46.读码是否合格",
        "status_tip": "runinfo",
        "readonly": True,
    },
    "stats_total": {
        "object_name": "lcdNumber",
        "class": "QLCDNumber",
        "attr": "C语言脚本组件-46.读码总数",
        "status_tip": "runinfo",
        "readonly": True,
    },
    "stats_err": {
        "object_name": "lcdNumber_3",
        "class": "QLCDNumber",
        "attr": "C语言脚本组件-46.读码错误数",
        "status_tip": "runinfo",
        "readonly": True,
    },
    "stats_rate": {
        "object_name": "lcdNumber_2",
        "class": "QLCDNumber",
        "attr": "C语言脚本组件-46.读码正确率(%)",
        "status_tip": "runinfo",
        "readonly": True,
    },
    "stats_fps": {
        "object_name": "lcdNumber_4",
        "class": "QLCDNumber",
        "attr": "敏光mip相机-3.帧率fps",  # MS1000.ui 原始拼写
        "status_tip": "runinfo",
        "readonly": True,
    },
    "reset_stats": {
        "object_name": "pushButton_2",
        "class": "QPushButton",
        "attr": "C语言脚本组件-1.复位统计信息",
        "label": "复位统计信息",
        "px": 256, "py": 906,
    },
}

# InspectorView 右键菜单顺序（源自 InspectorView.cpp:192-254，避免浮动工具栏 Enter/Leave 隐藏闪烁）
IMAGE_CONTEXT_MENU_ORDER: dict[str, dict[str, Any]] = {
    "zoom_in": {"label": "放大", "index": 0},
    "zoom_out": {"label": "缩小", "index": 1},
    "zoom_actual": {"label": "实际大小(1:1)", "index": 2},
    # separator
    "last_frame": {"label": "最后一帧", "object_name": "f_GetImageBtn", "index": 3},
    "save_current_image": {"label": "保存当前图像", "index": 4},
    "auto_upload": {"label": "自动上传", "object_name": "f_AutoLoadCheck", "index": 5},
    "show_roi": {"label": "显示ROI", "object_name": "f_ShowROICheck", "index": 6},
    "history_images": {"label": "历史图像", "object_name": "f_ShowImageRecord", "index": 7},
    # separator
    "read_cfg": {"label": "读取配置", "object_name": "f_DownloadAttributes", "index": 8},
    "write_cfg": {"label": "写入配置", "object_name": "f_UploadAttributes", "index": 9},
    # separator
    "close_dev": {"label": "关闭本设备", "object_name": "f_CloseDevBtn", "index": 10},
}


def load_ui_controls(ui_file: str | Path) -> list[dict[str, str]]:
    """解析 Qt .ui XML 中带 objectName / whatsThis / text 的控件元数据。"""
    path = Path(ui_file)
    if not path.is_file():
        return []
    tree = ET.parse(path)
    root = tree.getroot()
    top = root.find("widget")
    if top is None:
        return []
    items: list[dict[str, str]] = []
    for w in top.iter("widget"):
        cls = w.attrib.get("class", "")
        name = w.attrib.get("name", "")
        if not name:
            continue
        info: dict[str, str] = {"class": cls, "object_name": name}
        for prop in w.findall("property"):
            pname = prop.attrib.get("name", "")
            if pname in ("text", "toolTip", "whatsThis", "statusTip", "windowTitle"):
                val = (prop.findtext("string") or "").strip()
                if val:
                    info[pname] = val
        if any(k in info for k in ("whatsThis", "text", "toolTip")):
            items.append(info)
    return items
