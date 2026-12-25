# -*- coding: utf-8 -*-
"""
纯数学拟人运动与时序模型（无平台依赖，可跨平台单元测试）：
  - 三次贝塞尔曲线路径 + 缓入缓出（Fitts 定律近似）+ 轻微手部抖动 + 可选过冲回正
  - 截断对数正态分布的“人思考/反应停顿”
  - 鼠标按下保持时长、双击间隔、逐字打字节拍（含中英文/标点/换行停顿差异）
"""
from __future__ import annotations

import math
import random
from typing import Any

# 4 档常用人工操作画像（所有时长单位：ms）
PROFILES: dict[str, dict[str, Any]] = {
    "fast": {
        "label": "熟练操作员（较快）",
        "speed_scale": 0.65,
        "think_median_ms": 220.0,
        "think_sigma": 0.42,
        "click_hold_range": (45.0, 95.0),
        "dblclick_gap_range": (55.0, 105.0),
        "pre_click_dwell": (40.0, 110.0),
        "move_base_ms": 180.0,
        "move_per_px_ms": 0.35,
        "overshoot_prob": 0.20,
        "jitter_px": 1.2,
        "char_base_ms": 55.0,
    },
    "normal": {
        "label": "普通操作员（推荐默认）",
        "speed_scale": 1.0,
        "think_median_ms": 480.0,
        "think_sigma": 0.48,
        "click_hold_range": (65.0, 135.0),
        "dblclick_gap_range": (75.0, 145.0),
        "pre_click_dwell": (80.0, 210.0),
        "move_base_ms": 260.0,
        "move_per_px_ms": 0.55,
        "overshoot_prob": 0.32,
        "jitter_px": 1.8,
        "char_base_ms": 105.0,
    },
    "cautious": {
        "label": "谨慎/新员工（偏慢）",
        "speed_scale": 1.45,
        "think_median_ms": 950.0,
        "think_sigma": 0.45,
        "click_hold_range": (85.0, 175.0),
        "dblclick_gap_range": (95.0, 185.0),
        "pre_click_dwell": (160.0, 380.0),
        "move_base_ms": 360.0,
        "move_per_px_ms": 0.78,
        "overshoot_prob": 0.42,
        "jitter_px": 2.2,
        "char_base_ms": 165.0,
    },
    "slow": {
        "label": "极慢/老化防抖测试",
        "speed_scale": 2.1,
        "think_median_ms": 1600.0,
        "think_sigma": 0.40,
        "click_hold_range": (110.0, 240.0),
        "dblclick_gap_range": (120.0, 220.0),
        "pre_click_dwell": (260.0, 620.0),
        "move_base_ms": 500.0,
        "move_per_px_ms": 1.05,
        "overshoot_prob": 0.50,
        "jitter_px": 2.6,
        "char_base_ms": 240.0,
    },
}


def get_profile(name: str = "normal", speed_scale: float | None = None) -> dict[str, Any]:
    base = dict(PROFILES.get((name or "normal").strip().lower(), PROFILES["normal"]))
    if speed_scale is not None and speed_scale > 0:
        base["speed_scale"] = float(speed_scale)
    return base


def _ease_in_out_cubic(t: float) -> float:
    if t < 0.5:
        return 4.0 * t * t * t
    return 1.0 - ((-2.0 * t + 2.0) ** 3) / 2.0


def _sample_clipped_lognormal(rng: random.Random, median: float, sigma: float, lo: float, hi: float) -> float:
    mu = math.log(max(1.0, median))
    for _ in range(8):
        val = rng.lognormvariate(mu, sigma)
        if lo <= val <= hi:
            return val
    return max(lo, min(hi, rng.lognormvariate(mu, sigma)))


def sample_think_ms(
    rng: random.Random,
    profile: dict[str, Any],
    min_ms: float | None = None,
    max_ms: float | None = None,
) -> float:
    scale = float(profile.get("speed_scale", 1.0))
    median = float(profile.get("think_median_ms", 480.0)) * (scale if min_ms is None and max_ms is None else 1.0)
    sigma = float(profile.get("think_sigma", 0.48))
    lo = float(min_ms) if min_ms is not None else max(60.0, median * 0.40)
    hi = float(max_ms) if max_ms is not None else max(lo + 50.0, median * 2.8)
    if min_ms is not None and max_ms is not None and hi > lo:
        median = math.sqrt(max(1.0, lo) * hi)
    return round(_sample_clipped_lognormal(rng, median, sigma, lo, hi), 1)


def sample_click_hold_ms(rng: random.Random, profile: dict[str, Any]) -> float:
    lo, hi = profile.get("click_hold_range", (65.0, 135.0))
    return round(rng.uniform(float(lo), float(hi)), 1)


def sample_dwell_ms(rng: random.Random, profile: dict[str, Any]) -> float:
    lo, hi = profile.get("pre_click_dwell", (80.0, 210.0))
    return round(rng.uniform(float(lo), float(hi)), 1)


def sample_dblclick_gap_ms(rng: random.Random, profile: dict[str, Any]) -> float:
    lo, hi = profile.get("dblclick_gap_range", (75.0, 145.0))
    return round(rng.uniform(float(lo), float(hi)), 1)


def estimate_move_duration_ms(dist_px: float, profile: dict[str, Any], rng: random.Random) -> float:
    base = float(profile.get("move_base_ms", 260.0))
    per_px = float(profile.get("move_per_px_ms", 0.55))
    # Fitts's-Law 近似：近距离不会过快、远距离呈对数增长而不是线性拖沓
    fitts_bonus = math.log2(1.0 + max(0.0, dist_px) / 32.0) * 95.0
    linear_part = min(dist_px * per_px, 420.0)
    raw = (base + 0.55 * linear_part + 0.45 * fitts_bonus) * rng.uniform(0.85, 1.18)
    return round(max(90.0, min(raw, 2200.0)), 1)


def cubic_bezier_path(
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    rng: random.Random,
    *,
    profile: dict[str, Any] | None = None,
    overshoot: bool | None = None,
    steps: int | None = None,
) -> list[tuple[int, int]]:
    """生成带弯曲弧度、缓入缓出、手部微抖与可选过冲回正的拟人鼠标路径。"""
    prof = profile or PROFILES["normal"]
    dx = x1 - x0
    dy = y1 - y0
    dist = math.hypot(dx, dy)
    if dist < 2.0:
        return [(int(x1), int(y1))]

    do_overshoot = (
        bool(overshoot)
        if overshoot is not None
        else (dist >= 120.0 and rng.random() < float(prof.get("overshoot_prob", 0.30)))
    )
    if do_overshoot:
        ux, uy = dx / dist, dy / dist
        over_len = rng.uniform(6.0, min(22.0, dist * 0.08))
        tx = x1 + ux * over_len + rng.uniform(-3.0, 3.0)
        ty = y1 + uy * over_len + rng.uniform(-3.0, 3.0)
    else:
        tx, ty = float(x1), float(y1)

    n_steps = steps if (steps is not None and steps >= 2) else int(max(12, min(64, round(dist / 14.0))))
    # 垂直方向的弧度偏移模拟手腕自然摆动
    nx, ny = -dy / dist, dx / dist
    arc_mag = min(85.0, max(12.0, dist * rng.uniform(0.08, 0.24)))
    arc_sign = rng.choice((-1.0, 1.0))
    c1x = x0 + (tx - x0) * rng.uniform(0.22, 0.38) + nx * arc_mag * arc_sign * rng.uniform(0.5, 1.1)
    c1y = y0 + (ty - y0) * rng.uniform(0.22, 0.38) + ny * arc_mag * arc_sign * rng.uniform(0.5, 1.1)
    c2x = x0 + (tx - x0) * rng.uniform(0.62, 0.80) + nx * arc_mag * arc_sign * rng.uniform(0.15, 0.85)
    c2y = y0 + (ty - y0) * rng.uniform(0.62, 0.80) + ny * arc_mag * arc_sign * rng.uniform(0.15, 0.85)

    jitter_px = float(prof.get("jitter_px", 1.8))
    points: list[tuple[int, int]] = []
    for i in range(1, n_steps + 1):
        u = _ease_in_out_cubic(i / n_steps)
        inv = 1.0 - u
        px = (inv ** 3) * x0 + 3 * (inv ** 2) * u * c1x + 3 * inv * (u ** 2) * c2x + (u ** 3) * tx
        py = (inv ** 3) * y0 + 3 * (inv ** 2) * u * c1y + 3 * inv * (u ** 2) * c2y + (u ** 3) * ty
        # 中段微抖，起止收敛到目标
        envelope = math.sin(math.pi * (i / n_steps))
        if i < n_steps:
            px += rng.gauss(0.0, jitter_px * 0.45 * envelope)
            py += rng.gauss(0.0, jitter_px * 0.45 * envelope)
        points.append((int(round(px)), int(round(py))))

    # 过冲后的小段回正轨迹
    if do_overshoot:
        corr_steps = rng.randint(4, 7)
        sx, sy = points[-1]
        for j in range(1, corr_steps + 1):
            u = _ease_in_out_cubic(j / corr_steps)
            points.append((int(round(sx + (x1 - sx) * u)), int(round(sy + (y1 - sy) * u))))

    points[-1] = (int(x1), int(y1))
    return points


def step_sleep_schedule(n_points: int, total_ms: float, rng: random.Random) -> list[float]:
    """将总时长分配到每个轨迹点（两头慢、中间略快，模拟真实加速与瞄准减速）。"""
    if n_points <= 0:
        return []
    weights: list[float] = []
    for i in range(n_points):
        pos = (i + 0.5) / n_points
        # U 形权重：起止停留更长
        w = 1.35 - 0.55 * math.sin(math.pi * pos)
        weights.append(max(0.4, w * rng.uniform(0.85, 1.15)))
    s = sum(weights)
    return [round(total_ms * w / s, 2) for w in weights]


def sample_typing_delays_ms(text: str, rng: random.Random, profile: dict[str, Any]) -> list[float]:
    """为每个字符生成符合人手节奏的击键间隔（标点/换行/中文/大写略慢）。"""
    base = float(profile.get("char_base_ms", 105.0))
    delays: list[float] = []
    prev_ch = ""
    for ch in text:
        d = _sample_clipped_lognormal(rng, base, 0.36, base * 0.42, base * 2.8)
        if ch in "\n\r":
            d += rng.uniform(180.0, 420.0)
        elif ch in ",.;:!?，。；：！？":
            d += rng.uniform(90.0, 260.0)
        elif ch == " ":
            d += rng.uniform(35.0, 120.0)
        elif ord(ch) > 127:
            # 中文/非 ASCII（通常含选词思考）
            d += rng.uniform(60.0, 190.0)
        elif ch.isupper() or ch in "~!@#$%^&*()_+{}|:\"<>?":
            # 组合 Shift 按键更慢
            d += rng.uniform(25.0, 85.0)
        elif ch == prev_ch:
            # 同键连击略快
            d *= 0.80
        delays.append(round(d, 1))
        prev_ch = ch
    return delays
