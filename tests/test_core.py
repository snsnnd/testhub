# -*- coding: utf-8 -*-
"""TestHub 通用微内核核心单元测试（纯标准库 unittest，零额外依赖）。"""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from scptest.core import (
    CancelToken,
    GenericEngine,
    LocalFileStorage,
    StepPlugin,
    StepResult,
    get_default_registry,
)
from scptest.core.env_data import load_dataset_file, load_env_profile, merge_env_into_plan
from scptest.core.mcp_server import TestHubMCPServer


class _FlakyStep(StepPlugin):
    action = "unit.flaky"

    def __init__(self) -> None:
        self.calls = 0

    def execute(self, ctx, params):
        self.calls += 1
        if self.calls < 2:
            return StepResult(ok=False, passed=False, error="transient")
        return StepResult(ok=True, passed=True, actual="recovered")


class _SlowStep(StepPlugin):
    action = "unit.slow"

    def execute(self, ctx, params):
        time.sleep(0.25)
        return StepResult(ok=True, passed=True, actual="done")


class CoreEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.reg = get_default_registry()
        self.flaky = _FlakyStep()
        self.reg.register_step(self.flaky)
        self.reg.register_step(_SlowStep())
        self.engine = GenericEngine(self.reg)

    def test_retry_and_loop(self) -> None:
        plan = {
            "id": "t_retry_loop",
            "nodes": [
                {"id": "n1", "action": "unit.flaky", "retry": 2, "retry_delay_ms": 1},
                {"id": "n2", "action": "control.loop", "params": {"count": 2, "var": "i"}},
                {"id": "n3", "action": "control.set_var", "params": {"name": "v", "value": "k_{{i}}"}},
                {"id": "n4", "action": "control.assert", "params": {"actual": "{{v}}", "op": "contains", "expected": "k_"}},
            ],
            "edges": [
                {"from": "n1", "to": "n2", "port": "out"},
                {"from": "n2", "to": "n3", "port": "body"},
                {"from": "n2", "to": "n4", "port": "done"},
            ],
        }
        res = self.engine.run(plan)
        self.assertTrue(res["summary"]["overall_passed"])
        self.assertEqual(res["steps"][0]["meta"]["attempts"], 2)

    def test_timeout_and_on_error_stop(self) -> None:
        plan = {
            "id": "t_timeout",
            "on_error": "stop",
            "steps": [
                {"id": "s1", "action": "unit.slow", "timeout_s": 0.04},
                {"id": "s2", "action": "control.set_var", "params": {"name": "x", "value": "1"}},
            ],
        }
        res = self.engine.run(plan)
        self.assertFalse(res["summary"]["overall_passed"])
        self.assertTrue(res["extra"]["aborted"])
        self.assertEqual(len(res["steps"]), 1)

    def test_schema_required_validation(self) -> None:
        plan = {
            "id": "t_schema",
            "steps": [{"id": "s1", "action": "control.set_var", "params": {"value": "no_name"}}],
        }
        res = self.engine.run(plan)
        self.assertFalse(res["summary"]["overall_passed"])
        self.assertIn("缺少必填参数", res["steps"][0]["error"])

    def test_setup_teardown_and_subflow(self) -> None:
        plan = {
            "id": "t_hooks",
            "setup": [{"id": "p", "action": "control.set_var", "params": {"name": "tok", "value": "xyz"}}],
            "teardown": [{"id": "q", "action": "control.set_var", "params": {"name": "clean", "value": "1"}}],
            "subflows": {
                "sub1": {"steps": [{"id": "c1", "action": "control.assert", "params": {"actual": "{{tok}}", "op": "eq", "expected": "xyz"}}]}
            },
            "steps": [
                {"id": "s1", "action": "control.call_flow", "params": {"flow_id": "sub1"}},
                {"id": "s2", "action": "control.assert", "params": {"actual": "a", "op": "eq", "expected": "b"}, "on_error": "stop"},
                {"id": "s3", "action": "control.set_var", "params": {"name": "skip", "value": "1"}},
            ],
        }
        events = []
        res = self.engine.run(plan, on_progress=events.append)
        branches = [s["branch"] for s in res["steps"]]
        self.assertIn("setup", branches)
        self.assertIn("teardown", branches)
        self.assertFalse(any(s["node_id"] == "s3" for s in res["steps"]))
        self.assertEqual(len(events), len(res["steps"]))

    def test_cancel_token(self) -> None:
        tok = CancelToken()
        plan = {
            "id": "t_cancel",
            "mode": "repeat",
            "repeat": {"count": 10},
            "teardown": [{"id": "td", "action": "control.set_var", "params": {"name": "end", "value": "ok"}}],
            "steps": [{"id": "k1", "action": "control.set_var", "params": {"name": "x", "value": "{{iteration}}"}}],
        }
        res = self.engine.run(
            plan,
            cancel_token=tok,
            on_progress=lambda e: tok.cancel("stop") if e["step_no"] >= 2 else None,
        )
        self.assertTrue(res["summary"].get("cancelled"))
        self.assertTrue(any(s["branch"] == "teardown" for s in res["steps"]))

    def test_diamond_join_runs_once(self) -> None:
        plan = {
            "id": "t_join",
            "nodes": [
                {"id": "a", "action": "control.set_var", "params": {"name": "v", "value": "1"}},
                {"id": "b1", "action": "control.set_var", "params": {"name": "x1", "value": "1"}},
                {"id": "b2", "action": "control.set_var", "params": {"name": "x2", "value": "2"}},
                {"id": "j", "action": "control.set_var", "params": {"name": "done", "value": "1"}, "join": True},
            ],
            "edges": [
                {"from": "a", "to": "b1", "port": "out"},
                {"from": "a", "to": "b2", "port": "out"},
                {"from": "b1", "to": "j", "port": "out"},
                {"from": "b2", "to": "j", "port": "out"},
            ],
        }
        res = self.engine.run(plan)
        self.assertEqual(sum(1 for s in res["steps"] if s["node_id"] == "j"), 1)

    def test_env_profile_and_csv_dataset(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "environments").mkdir()
            (root / "environments" / "staging.yaml").write_text(
                "vars:\n  prefix: STG\nresources:\n  default:\n    base_url: http://stg.local\n",
                encoding="utf-8",
            )
            csv_file = root / "cases.csv"
            csv_file.write_text("code,expect\nA1,STG-A1\nB2,STG-B2\n", encoding="utf-8")

            env_prof = load_env_profile(root, "staging")
            merged_vars, merged_res = merge_env_into_plan(env_prof, {"vars": {"prefix": "DEF"}})
            self.assertEqual(merged_vars["prefix"], "STG")
            self.assertEqual(merged_res["default"]["base_url"], "http://stg.local")

            rows = load_dataset_file(str(csv_file))
            self.assertEqual(len(rows), 2)

            plan = {
                "id": "t_env_csv",
                "mode": "dataset",
                "dataset_file": str(csv_file),
                "steps": [
                    {"id": "s1", "action": "control.assert", "params": {"actual": "{{prefix}}-{{code}}", "op": "eq", "expected": "{{expect}}"}},
                ],
            }
            res = self.engine.run(plan, initial_vars=merged_vars)
            self.assertTrue(res["summary"]["overall_passed"])
            self.assertEqual(res["summary"]["total"], 2)

    def test_storage_and_mcp(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            st = LocalFileStorage(root)
            meta = st.save_entity("profiles", "p1", {"name": "Profile 1"}, project_id="proj_a")
            self.assertEqual(meta.project_id, "proj_a")
            loaded = st.load_entity("profiles", "p1", project_id="proj_a")
            self.assertEqual(loaded["name"], "Profile 1")

            srv = TestHubMCPServer(self.reg, root_dir=root)
            tools = srv.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
            self.assertIn("list_plugins", [t["name"] for t in tools])


class KernelRegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        from scptest.core import PluginRegistry
        from scptest.plugins import builtin_control, builtin_listeners

        self.reg = PluginRegistry()
        builtin_control.register(self.reg)
        builtin_listeners.register(self.reg)
        self.reg.register_step(_SlowStep())
        self.engine = GenericEngine(self.reg)

    def test_timeout_does_not_block(self) -> None:
        t0 = time.perf_counter()
        res = self.engine.run({
            "id": "reg_timeout_nonblock",
            "steps": [{"id": "s1", "action": "unit.slow", "timeout_s": 0.05}],
        })
        self.assertFalse(res["summary"]["overall_passed"])
        self.assertLess(time.perf_counter() - t0, 0.18)

    def test_diamond_order_and_loop_join(self) -> None:
        # 菱形汇合须等所有兄弟分支完成后执行
        res = self.engine.run({
            "id": "reg_diamond",
            "nodes": [
                {"id": "a", "action": "control.set_var", "params": {"name": "x", "value": "1"}},
                {"id": "b1", "action": "control.set_var", "params": {"name": "x1", "value": "A"}},
                {"id": "b2", "action": "control.set_var", "params": {"name": "x2", "value": "B"}},
                {"id": "j", "action": "control.assert", "params": {"actual": "{{x1}}{{x2}}", "op": "eq", "expected": "AB"}, "join": True},
            ],
            "edges": [
                {"from": "a", "to": "b1", "port": "out"},
                {"from": "a", "to": "b2", "port": "out"},
                {"from": "b1", "to": "j", "port": "out"},
                {"from": "b2", "to": "j", "port": "out"},
            ],
        })
        self.assertTrue(res["summary"]["overall_passed"])
        self.assertEqual(sum(1 for s in res["steps"] if s["node_id"] == "j"), 1)

        # 循环体内的 join 节点每一轮都应执行一次
        res_lp = self.engine.run({
            "id": "reg_loop_join",
            "nodes": [
                {"id": "lp", "action": "control.loop", "params": {"count": 3, "var": "i"}},
                {"id": "b1", "action": "control.set_var", "params": {"name": "a", "value": "{{i}}"}},
                {"id": "b2", "action": "control.set_var", "params": {"name": "b", "value": "{{i}}"}},
                {"id": "j", "action": "control.assert", "params": {"actual": "{{a}}{{b}}", "op": "eq", "expected": "{{i}}{{i}}"}, "join": True},
            ],
            "edges": [
                {"from": "lp", "to": "b1", "port": "body"},
                {"from": "lp", "to": "b2", "port": "body"},
                {"from": "b1", "to": "j", "port": "out"},
                {"from": "b2", "to": "j", "port": "out"},
            ],
        })
        self.assertTrue(res_lp["summary"]["overall_passed"])
        self.assertEqual(sum(1 for s in res_lp["steps"] if s["node_id"] == "j"), 3)

    def test_empty_string_and_dataset_isolation(self) -> None:
        res = self.engine.run({
            "id": "reg_empty_str",
            "steps": [
                {"id": "s1", "action": "control.set_var", "params": {"name": "emp", "value": ""}},
                {"id": "s2", "action": "control.assert", "params": {"actual": "{{emp}}", "op": "eq", "expected": ""}},
            ],
        })
        self.assertTrue(res["summary"]["overall_passed"])

        res_ds = self.engine.run({
            "id": "reg_ds_iso",
            "mode": "dataset",
            "dataset": [{"code": "A", "prefix": "P1"}, {"code": "B"}],
            "steps": [{"id": "s1", "action": "control.set_var", "params": {"name": "out", "value": "{{prefix}}:{{code}}"}}],
        })
        self.assertEqual(res_ds["steps"][1]["actual"], "{{prefix}}:B")

    def test_unique_run_id_and_snapshot_resilience(self) -> None:
        from scptest.core import ResourcePlugin, ResultListener

        r1 = self.engine.run({"id": "same", "steps": [{"action": "control.set_var", "params": {"name": "a", "value": "1"}}]})
        r2 = self.engine.run({"id": "same", "steps": [{"action": "control.set_var", "params": {"name": "a", "value": "2"}}]})
        self.assertNotEqual(r1["run_id"], r2["run_id"])

        class _DropRes(ResourcePlugin):
            resource_type = "reg_drop"
            def __init__(self):
                self.n = 0
            def connect(self, config):
                pass
            def disconnect(self):
                pass
            def snapshot(self):
                self.n += 1
                if self.n >= 2:
                    raise ConnectionError("dropped")
                return {"k": 1}

        class _EndSpy(ResultListener):
            def __init__(self):
                self.ended = False
            def on_run_end(self, run_id, summary, diff, extra=None):
                self.ended = True
                return {}

        self.reg.register_resource(_DropRes)
        spy = _EndSpy()
        res = self.engine.run(
            {"id": "reg_drop", "resources": {"d": {"type": "reg_drop"}}, "steps": [{"action": "control.set_var", "params": {"name": "a", "value": "1"}}]},
            listeners=[spy],
        )
        self.assertTrue(spy.ended)
        self.assertTrue(res["summary"]["overall_passed"])

    def test_storage_hash_and_path_guards(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            st = LocalFileStorage(root)
            saved = st.save_entity("profiles", "p1", {"name": "P1"})
            loaded = st.load_entity("profiles", "p1")
            self.assertEqual(saved.content_hash, loaded["content_hash"])
            with self.assertRaises(ValueError):
                st.load_entity("profiles", "../secret")

            (root / "environments").mkdir()
            with self.assertRaises(ValueError):
                load_env_profile(root, "../evil")

            srv = TestHubMCPServer(self.reg, root_dir=root)
            with self.assertRaises(ValueError):
                srv.call_tool("inspect_run", {"run_id": "../secret"})

    def test_call_flow_loader_exception_handled(self) -> None:
        def _boom(fid):
            raise RuntimeError("loader boom")

        eng = GenericEngine(self.reg, flow_loader=_boom)
        res = eng.run({"id": "reg_cf_err", "steps": [{"action": "control.call_flow", "params": {"flow_id": "x"}}]})
        self.assertFalse(res["summary"]["overall_passed"])
        self.assertIn("loader boom", res["steps"][0]["error"])


if __name__ == "__main__":
    unittest.main()
