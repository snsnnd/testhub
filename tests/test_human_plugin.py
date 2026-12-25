# -*- coding: utf-8 -*-
"""拟人操作插件 (human) 单元测试。"""
from __future__ import annotations

import random
import unittest

from scptest.core.context import CancelToken, RunContext
from scptest.core.registry import PluginRegistry
from scptest.plugins.human.motion import (
    cubic_bezier_path,
    estimate_move_duration_ms,
    get_profile,
    sample_think_ms,
    sample_typing_delays_ms,
    step_sleep_schedule,
)
from scptest.plugins.human.steps import HumanResource, HumanThinkStep


class TestHumanPlugin(unittest.TestCase):
    def test_registry_discovers_human_without_errors(self) -> None:
        reg = PluginRegistry()
        reg.discover_package("scptest.plugins")
        self.assertEqual(reg.list_load_errors(), [])
        self.assertTrue(reg.has_resource("human"))
        expected = {
            "human.move",
            "human.hover",
            "human.click",
            "human.drag",
            "human.type",
            "human.hotkey",
            "human.scroll",
            "human.think",
        }
        registered = {s["action"] for s in reg.list_steps()}
        self.assertTrue(expected.issubset(registered))

    def test_bezier_path_reproducible_and_hits_endpoints(self) -> None:
        prof = get_profile("normal")
        p1 = cubic_bezier_path(100, 120, 620, 480, random.Random(42), profile=prof, overshoot=True)
        p2 = cubic_bezier_path(100, 120, 620, 480, random.Random(42), profile=prof, overshoot=True)
        self.assertEqual(p1, p2)
        self.assertEqual(p1[-1], (620, 480))
        self.assertGreater(len(p1), 15)
        # 路径应该有弧度（不是死板直线）
        xs = [p[0] for p in p1]
        ys = [p[1] for p in p1]
        self.assertTrue(any(abs((y - 120) * (620 - 100) - (x - 100) * (480 - 120)) > 5000 for x, y in zip(xs, ys)))

    def test_timing_models_and_clamping(self) -> None:
        rng = random.Random(7)
        prof = get_profile("normal")
        for _ in range(50):
            t = sample_think_ms(rng, prof, min_ms=100, max_ms=300)
            self.assertGreaterEqual(t, 100.0)
            self.assertLessEqual(t, 300.0)
        fast_d = estimate_move_duration_ms(400, get_profile("fast"), random.Random(1))
        slow_d = estimate_move_duration_ms(400, get_profile("slow"), random.Random(1))
        self.assertLess(fast_d, slow_d)

        sched = step_sleep_schedule(20, 500.0, random.Random(2))
        self.assertEqual(len(sched), 20)
        self.assertAlmostEqual(sum(sched), 500.0, delta=1.0)

        delays = sample_typing_delays_ms("a,b\n中", random.Random(3), prof)
        self.assertEqual(len(delays), 5)
        # 换行与中文比普通字母慢
        self.assertGreater(delays[3], delays[0])
        self.assertGreater(delays[4], delays[0])

    def test_human_think_step_executes(self) -> None:
        res = HumanResource()
        res.connect({"profile": "fast", "seed": 123})
        ctx = RunContext(run_id="h1", resources={"default": res}, cancel_token=CancelToken())
        sr = HumanThinkStep().execute(ctx, {"min_ms": 20, "max_ms": 40, "reason": "单元测试"})
        self.assertTrue(sr.passed)
        self.assertGreaterEqual(sr.meta["wait_ms"], 20.0)
        self.assertLessEqual(sr.meta["wait_ms"], 40.0)


if __name__ == "__main__":
    unittest.main()
