# -*- coding: utf-8 -*-
"""
性能与资源监控插件（perf）：
  - perf.host_monitor_start / stop   监控上位机或任意本机进程（CPU%、RSS、线程、句柄、GDI/USER对象、未响应检测、泄漏斜率）
  - perf.ssh_monitor_start / stop    SSH 后台采样嵌入式设备（PID 漂移/重启、CPU%、VmRSS、Threads、FD、load1、磁盘、错图数）
  - perf.decode_benchmark            固定频率 (rate_hz) 触发读码压测（端到端耗时、算法处理时间_us、吞吐 FPS、抖动、漏拍）
  - perf.compare_baseline            KPI 与基线 JSON 自动回归对比（生成对比柱状图并判退化）
  - perf.record_series               通用指标序列记录器（供任何 Flow 往报告图表注入自定义曲线）

说明：
  - 零新增第三方依赖（复用已安装的 psutil 与标准库）。
  - 删除整个 scptest/plugins/perf/ 目录即可完整卸载。
"""
PACK_META = {
    "id": "perf",
    "name": "性能测试",
    "description": "延迟分位统计、定频压测、吞吐采样、SSH 资源监控与趋势曲线报告",
    "order": 40,
}

from .steps import register

__all__ = ["register"]
