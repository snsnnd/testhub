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
            env_d = root / "projects" / "default" / "environments"
            env_d.mkdir(parents=True)
            (env_d / "staging.yaml").write_text(
                "vars:\n  prefix: STG\nresources:\n  default:\n    base_url: http://stg.local\n",
                encoding="utf-8",
            )
            csv_file = root / "cases.csv"
            csv_file.write_text("code,expect\nA1,STG-A1\nB2,STG-B2\n", encoding="utf-8")

            env_prof = load_env_profile(root, "staging", project_id="default")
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
        from scptest.plugins import control as builtin_control, reporters as builtin_listeners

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

            env_d = root / "projects" / "default" / "environments"
            env_d.mkdir(parents=True, exist_ok=True)
            with self.assertRaises(ValueError):
                load_env_profile(root, "../evil", project_id="default")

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

    def test_preflight_cycle_dup_and_bad_configs(self) -> None:
        spy_end = {"called": False}
        from scptest.core import ResultListener

        class _EndSpy(ResultListener):
            def on_run_end(self, run_id, summary, diff, extra=None):
                spy_end["called"] = True
                return {}

        # 有向环路：必须被预检拒绝，且触发 on_run_end
        res_cyc = self.engine.run(
            {
                "id": "reg_cycle",
                "nodes": [
                    {"id": "a", "action": "control.set_var", "params": {"name": "v", "value": "1"}},
                    {"id": "b", "action": "control.set_var", "params": {"name": "v", "value": "2"}},
                ],
                "edges": [{"from": "a", "to": "b"}, {"from": "b", "to": "a"}],
            },
            listeners=[_EndSpy()],
        )
        self.assertEqual(res_cyc["summary"]["status"], "error")
        self.assertFalse(res_cyc["summary"]["overall_passed"])
        self.assertTrue(spy_end["called"])

        # 重复 node_id / 非法 retry / 缺失 action / 非法 loop.count
        for bad_plan in (
            {
                "id": "bad_dup",
                "nodes": [
                    {"id": "n1", "action": "control.set_var", "params": {"name": "a", "value": "1"}},
                    {"id": "n1", "action": "control.set_var", "params": {"name": "a", "value": "2"}},
                ],
                "edges": [],
            },
            {"id": "bad_retry", "steps": [{"id": "s1", "action": "control.set_var", "params": {"name": "a", "value": "1"}, "retry": "two"}]},
            {"id": "bad_action", "steps": [{"id": "s1"}]},
            {"id": "bad_loop", "nodes": [{"id": "lp", "action": "control.loop", "params": {"count": "abc"}}], "edges": []},
        ):
            r = self.engine.run(bad_plan)
            self.assertEqual(r["summary"]["status"], "error", bad_plan["id"])
            self.assertFalse(r["summary"]["overall_passed"], bad_plan["id"])

    def test_loop_cap_and_converging_join_once(self) -> None:
        # 超上限不能静默通过
        res_cap = self.engine.run({
            "id": "reg_loop_cap",
            "nodes": [
                {"id": "lp", "action": "control.loop", "params": {"count": 250, "var": "i"}},
                {"id": "x", "action": "control.set_var", "params": {"name": "k", "value": "{{i}}"}},
            ],
            "edges": [{"from": "lp", "to": "x", "port": "body"}],
        })
        self.assertTrue(res_cap["extra"]["truncated"])
        self.assertFalse(res_cap["summary"]["overall_passed"])

        # 多分支汇合到 control.loop 只执行一次
        res_jlp = self.engine.run({
            "id": "reg_join_loop",
            "nodes": [
                {"id": "a", "action": "control.set_var", "params": {"name": "s", "value": "0"}},
                {"id": "b1", "action": "control.set_var", "params": {"name": "x", "value": "1"}},
                {"id": "b2", "action": "control.set_var", "params": {"name": "y", "value": "2"}},
                {"id": "lp", "action": "control.loop", "params": {"count": 2}},
                {"id": "body", "action": "control.set_var", "params": {"name": "z", "value": "3"}},
            ],
            "edges": [
                {"from": "a", "to": "b1", "port": "out"},
                {"from": "a", "to": "b2", "port": "out"},
                {"from": "b1", "to": "lp", "port": "out"},
                {"from": "b2", "to": "lp", "port": "out"},
                {"from": "lp", "to": "body", "port": "body"},
            ],
        })
        self.assertEqual(sum(1 for s in res_jlp["steps"] if s["node_id"] == "lp"), 1)

    def test_call_flow_stop_and_subplan_lifecycle(self) -> None:
        # on_error: stop 必须阻断下游
        res_stop = self.engine.run({
            "id": "reg_cf_stop",
            "steps": [
                {"id": "cf", "action": "control.call_flow", "params": {"flow_id": "missing"}, "on_error": "stop"},
                {"id": "after", "action": "control.set_var", "params": {"name": "ran", "value": "YES"}},
            ],
        })
        self.assertFalse(any(s["node_id"] == "after" for s in res_stop["steps"]))
        self.assertTrue(res_stop["extra"]["aborted"])

        # 子计划 setup/teardown/repeat 必须被执行
        res_sub = self.engine.run({
            "id": "reg_cf_mode",
            "subflows": {
                "sub": {
                    "mode": "repeat",
                    "repeat": {"count": 2},
                    "setup": [{"id": "su", "action": "control.set_var", "params": {"name": "s", "value": "1"}}],
                    "teardown": [{"id": "td", "action": "control.set_var", "params": {"name": "t", "value": "1"}}],
                    "steps": [{"id": "b", "action": "control.set_var", "params": {"name": "x", "value": "{{iteration}}"}}],
                }
            },
            "steps": [{"id": "cf", "action": "control.call_flow", "params": {"flow_id": "sub"}}],
        })
        self.assertTrue(res_sub["summary"]["overall_passed"])
        nids = [s["node_id"] for s in res_sub["steps"]]
        self.assertEqual(nids, ["su", "b", "b", "td", "cf"])

    def test_kernel_audit_mcp_project_isolation_and_http_root_list(self) -> None:
        import json as _json
        from scptest.core import RunContext
        from scptest.plugins.http import HttpRequestStep, HttpResource

        # 1) MCP run_plan 必须把复现包与 HTML 报告写到指定项目目录
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            srv = TestHubMCPServer(self.reg, root_dir=root)
            out = srv.call_tool("run_plan", {
                "project_id": "proj_x",
                "plan": {
                    "id": "mcp_proj_iso",
                    "steps": [
                        {"id": "s1", "action": "control.set_var", "params": {"name": "a", "value": "ok"}},
                        {"id": "s2", "action": "control.assert", "params": {"actual": "{{a}}", "op": "eq", "expected": "ok"}},
                    ],
                },
            })
            self.assertTrue(out["summary"]["overall_passed"])
            run_dir = root / "projects" / "proj_x" / "runs" / out["run_id"]
            self.assertTrue((run_dir / "manifest.json").is_file())
            self.assertTrue((run_dir / "report.html").is_file(), "HTML 报告必须落在项目自身目录")
            self.assertFalse((root / "projects" / "default" / "runs" / out["run_id"]).exists())
            self.assertIsNone(srv.handle_message({"jsonrpc": "2.0", "method": "notifications/cancelled"}))

        # 2) HTTP 断言/提取支持根数组与数组下标路径
        root_list = _json.dumps([{"id": "a1", "name": "first"}, {"id": "b2", "name": "second"}])

        class _ListHttp(HttpResource):
            def request(self, method, path, body=None, headers=None, *, multipart=None):
                return {"ok": True, "status": 200, "body": root_list, "raw_bytes": root_list.encode("utf-8"), "headers": {}, "duration_ms": 1.0}

        ctx = RunContext(run_id="t_root_list", resources={"default": _ListHttp()})
        r_flow = HttpRequestStep().execute(ctx, {
            "path": "/list",
            "expect_json": {"0.id": "a1", "[1].name": "second"},
            "extract": {"second_id": "[1].id"},
            "expect_json_where": [{"path": "", "min_len": 2, "any": {"id": "b2"}}],
        })
        self.assertTrue(r_flow.passed, r_flow.error)
        self.assertEqual(ctx.vars["second_id"], "b2")

    def test_desktop_input_lock_filter_decisions_and_job_start_phase(self) -> None:
        from scptest.plugins.desktop.input_lock import (
            LLKHF_INJECTED,
            LLMHF_INJECTED,
            VK_ESCAPE,
            WM_KEYDOWN,
            WM_KEYUP,
            WM_LBUTTONDOWN,
            WM_MOUSEMOVE,
            WM_MOUSEWHEEL,
            decide_keyboard_event,
            decide_mouse_event,
        )

        # 物理 ESC keydown 触发紧急解锁；物理其他键拦截；注入输入放行且注入 ESC 不触发解锁
        self.assertEqual(decide_keyboard_event(WM_KEYDOWN, VK_ESCAPE, 0), "emergency")
        self.assertEqual(decide_keyboard_event(WM_KEYUP, VK_ESCAPE, 0), "block")
        self.assertEqual(decide_keyboard_event(WM_KEYDOWN, 0x41, 0), "block")
        self.assertEqual(decide_keyboard_event(WM_KEYDOWN, 0x41, LLKHF_INJECTED), "allow")
        self.assertEqual(decide_keyboard_event(WM_KEYDOWN, VK_ESCAPE, LLKHF_INJECTED), "allow")
        self.assertEqual(decide_keyboard_event(WM_KEYDOWN, 0x41, LLKHF_INJECTED, allow_injected=False), "block")
        # 鼠标物理移动/按键/滚轮拦截，注入放行
        self.assertEqual(decide_mouse_event(WM_MOUSEMOVE, 0), "block")
        self.assertEqual(decide_mouse_event(WM_LBUTTONDOWN, 0), "block")
        self.assertEqual(decide_mouse_event(WM_MOUSEWHEEL, 0), "block")
        self.assertEqual(decide_mouse_event(WM_MOUSEMOVE, LLMHF_INJECTED), "allow")
        self.assertEqual(decide_mouse_event(WM_LBUTTONDOWN, 0, block_mouse_buttons=False), "allow")

        # JobManager 事件流包含 phase=start/end，且前端可据 node_id 高亮当前执行节点
        from scptest.core import JobManager

        jm = JobManager()
        job = jm.start(self.engine, {
            "id": "reg_job_phase",
            "steps": [{"id": "s1", "action": "control.set_var", "params": {"name": "a", "value": 1}}],
        })
        events = list(jm.iter_events(job["job_id"], heartbeat_s=1.0))
        step_evs = [ev for name, ev in events if name == "step"]
        self.assertTrue(any(ev.get("phase") == "start" and ev.get("node_id") == "s1" for ev in step_evs))
        self.assertTrue(any(ev.get("phase") == "end" and ev.get("node_id") == "s1" for ev in step_evs))
        self.assertEqual(events[-1][0], "done")

    def test_timeout_blocks_orphan_mutation_and_retry_overlap(self) -> None:
        import threading

        events = []
        lock = threading.Lock()

        class _SlowMutate(StepPlugin):
            action = "reg.slow_mutate"

            def execute(self, ctx, params):
                with lock:
                    events.append("start")
                time.sleep(0.18)
                ctx.vars["leaked"] = "BAD"
                with lock:
                    events.append("end")
                return StepResult(ok=True, passed=True, actual="late")

        self.reg.register_step(_SlowMutate())
        res = self.engine.run({
            "id": "reg_timeout_guard",
            "steps": [
                {"id": "s1", "action": "reg.slow_mutate", "timeout_s": 0.04, "retry": 2},
                {"id": "s2", "action": "control.sleep", "params": {"ms": 220}},
                {"id": "s3", "action": "control.set_var", "params": {"name": "seen", "value": "{{leaked}}"}},
            ],
        })
        self.assertEqual(events.count("start"), 1)
        self.assertEqual(res["steps"][-1]["actual"], "{{leaked}}")

    def test_cancel_interrupts_retry_repeat_and_sleep(self) -> None:
        tok = CancelToken()
        calls = {"n": 0}

        class _FailCancel(StepPlugin):
            action = "reg.fail_cancel"

            def execute(self, ctx, params):
                calls["n"] += 1
                tok.cancel("stop")
                return StepResult(ok=False, passed=False, error="fail")

        self.reg.register_step(_FailCancel())
        t0 = time.perf_counter()
        self.engine.run(
            {"id": "reg_cancel_retry", "steps": [{"id": "s1", "action": "reg.fail_cancel", "retry": 3, "retry_delay_ms": 400}]},
            cancel_token=tok,
        )
        self.assertEqual(calls["n"], 1)
        self.assertLess(time.perf_counter() - t0, 0.25)

        tok2 = CancelToken()
        import threading
        threading.Timer(0.04, lambda: tok2.cancel("stop")).start()
        t1 = time.perf_counter()
        self.engine.run(
            {"id": "reg_cancel_sleep", "steps": [{"id": "s1", "action": "control.sleep", "params": {"ms": 500}}]},
            cancel_token=tok2,
        )
        self.assertLess(time.perf_counter() - t1, 0.25)

    def test_port_no_fallback_assert_strict_and_dataset_full_iso(self) -> None:
        # assert fail 不得回退执行 out 边
        res_port = self.engine.run({
            "id": "reg_no_fb",
            "nodes": [
                {"id": "a", "action": "control.assert", "params": {"actual": "1", "op": "eq", "expected": "2"}},
                {"id": "o", "action": "control.set_var", "params": {"name": "out", "value": "BAD"}},
            ],
            "edges": [{"from": "a", "to": "o", "port": "out"}],
        })
        self.assertEqual([s["node_id"] for s in res_port["steps"]], ["a"])

        # 默认严格 eq，op=fail 可识别假值
        res_eq = self.engine.run({
            "id": "reg_eq_strict",
            "steps": [
                {"id": "s1", "action": "control.assert", "params": {"actual": "ABC \r\n", "op": "eq", "expected": "ABC"}},
                {"id": "s2", "action": "control.assert", "params": {"actual": "ABC \r\n", "op": "eq_trim", "expected": "ABC"}},
                {"id": "s3", "action": "control.assert", "params": {"actual": "false", "op": "fail"}},
            ],
        })
        self.assertFalse(res_eq["steps"][0]["passed"])
        self.assertTrue(res_eq["steps"][1]["passed"])
        self.assertTrue(res_eq["steps"][2]["passed"])

        # dataset 行间步骤产生的变量完全隔离
        res_ds = self.engine.run({
            "id": "reg_ds_full_iso",
            "mode": "dataset",
            "dataset": [{"set": "yes"}, {"set": "no"}],
            "nodes": [
                {"id": "br", "action": "control.branch", "params": {"actual": "{{set}}", "op": "eq", "expected": "yes"}},
                {"id": "sv", "action": "control.set_var", "params": {"name": "leaked_tmp", "value": "FROM_ROW1"}},
                {"id": "ck", "action": "control.set_var", "params": {"name": "seen", "value": "{{leaked_tmp}}"}},
            ],
            "edges": [
                {"from": "br", "to": "sv", "port": "true"},
                {"from": "br", "to": "ck", "port": "false"},
            ],
        })
        row2_seen = [s["actual"] for s in res_ds["steps"] if s["node_id"] == "ck"][0]
        self.assertEqual(row2_seen, "{{leaked_tmp}}")

    def test_listener_isolation_attachment_dedup_and_traversal(self) -> None:
        from scptest.core import Attachment, ResultListener
        from scptest.plugins.reporters import ReproBundleListener

        ended = {"called": False}

        class _BadLis(ResultListener):
            def on_step_end(self, run_id, record):
                raise RuntimeError("disk full")

        class _GoodLis(ResultListener):
            def on_run_end(self, run_id, summary, diff, extra=None):
                ended["called"] = True
                return {}

        res = self.engine.run(
            {"id": "reg_lis_iso", "steps": [{"action": "control.set_var", "params": {"name": "a", "value": "1"}}]},
            listeners=[_BadLis(), _GoodLis()],
        )
        self.assertTrue(ended["called"])
        self.assertTrue(res["extra"].get("listener_errors"))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            outside = root / "secret.csv"
            outside.write_text("k,v\n1,2\n", encoding="utf-8")
            proj = root / "proj"
            proj.mkdir()
            with self.assertRaises(ValueError):
                load_dataset_file("../secret.csv", base_dir=proj)

            st = LocalFileStorage(proj)
            with self.assertRaises(ValueError):
                st.save_entity("profiles", "nested/p1", {"name": "Nested"})

            lis = ReproBundleListener(storage=st)
            lis.on_run_start("r1", {"run_id": "r1"}, {})
            f1 = lis.on_attachment("r1", 1, Attachment("dup.txt", "text/plain", "FIRST"))
            f2 = lis.on_attachment("r1", 1, Attachment("dup.txt", "text/plain", "SECOND"))
            self.assertNotEqual(f1, f2)

    def test_nested_vars_strict_vars_redaction_and_empty_plan(self) -> None:
        # 嵌套取值 + 单占位符保留类型 + 脱敏
        res = self.engine.run(
            {
                "id": "reg_vars",
                "steps": [
                    {"id": "s1", "action": "control.set_var", "params": {"name": "uname", "value": "{{user.roles[0].name}}"}},
                    {"id": "s2", "action": "control.set_var", "params": {"name": "num", "value": "{{raw_num}}"}},
                    {"id": "s3", "action": "control.set_var", "params": {"name": "cfg", "value": "ok", "api_token": "supersecret"}},
                ],
            },
            initial_vars={"user": {"roles": [{"name": "admin"}]}, "raw_num": 42},
        )
        self.assertEqual(res["steps"][0]["actual"], "admin")
        self.assertEqual(res["steps"][1]["actual"], 42)
        self.assertEqual(res["steps"][2]["params"]["api_token"], "***")

        # strict_vars 拒绝未定义变量
        res_strict = self.engine.run(
            {"id": "reg_strict", "steps": [{"id": "s1", "action": "control.set_var", "params": {"name": "x", "value": "{{nope}}"}}]},
            strict_vars=True,
        )
        self.assertFalse(res_strict["summary"]["overall_passed"])
        self.assertIn("未定义变量", res_strict["steps"][0]["error"])

        # 空计划状态为 empty 且 overall_passed=False
        res_empty = self.engine.run({"id": "reg_empty", "steps": []})
        self.assertEqual(res_empty["summary"]["status"], "empty")
        self.assertFalse(res_empty["summary"]["overall_passed"])

        # missing dataset_file 仍触发 on_run_end 并返回 error 状态
        res_dsm = self.engine.run({
            "id": "reg_ds_miss",
            "mode": "dataset",
            "dataset_file": "definitely_missing_xyz.csv",
            "steps": [{"id": "s1", "action": "control.set_var", "params": {"name": "a", "value": "1"}}],
        })
        self.assertEqual(res_dsm["summary"]["status"], "error")

    def test_schema_types_and_no_mock_in_registry(self) -> None:
        from scptest.plugins import http as http_api
        from scptest.core import PluginRegistry

        reg = PluginRegistry()
        http_api.register(reg)
        self.assertIsNone(reg.detect_importer("test.xml", b"<root>openapi paths</root>"))
        self.assertEqual(reg.detect_importer("api.yaml", b"openapi: 3.0.0\npaths:\n  /a: {}").importer_id, "openapi")
        desc = reg.describe_all()
        self.assertTrue(all("has_mock" not in r for r in desc["resources"]))

        eng = GenericEngine(reg)
        res = eng.run({
            "id": "reg_schema",
            "resources": {"default": {"type": "http", "base_url": "http://127.0.0.1:9"}},
            "steps": [{"id": "h1", "action": "http.request", "params": {"method": "BOGUS", "path": "/ok"}}],
        })
        self.assertIn("取值非法", res["steps"][0]["error"])

    def test_safe_expr_evaluator_and_security(self) -> None:
        from scptest.core import check_expr_syntax, safe_eval_expr

        ctx_vars = {"count": 2, "items": [10, 20, 30], "user": {"name": "Alice"}}
        self.assertEqual(safe_eval_expr("count + len(items) * 2", ctx_vars), 8)
        self.assertTrue(safe_eval_expr("len(items) == 3 and lower(user.name) == 'alice'", ctx_vars))
        self.assertEqual(safe_eval_expr("'big' if count > 5 else 'small'", ctx_vars), "small")

        for bad in ("__import__('os').system('id')", "eval('1+1')", "user.__class__", "[x for x in items]"):
            self.assertTrue(bool(check_expr_syntax(bad)), bad)
            with self.assertRaises(ValueError):
                safe_eval_expr(bad, ctx_vars)

        # 内联 {{= expr }} 在步骤参数中保留类型
        res = self.engine.run(
            {
                "id": "reg_expr_inline",
                "steps": [
                    {"id": "s1", "action": "control.set_var", "params": {"name": "sumv", "value": "{{= sum(items) + 1 }}"}},
                    {"id": "s2", "action": "control.assert", "params": {"actual": "{{sumv}}", "op": "eq", "expected": 61}},
                ],
            },
            initial_vars={"items": [10, 20, 30]},
        )
        self.assertTrue(res["summary"]["overall_passed"])
        self.assertEqual(res["steps"][0]["actual"], 61)

    def test_for_each_and_while(self) -> None:
        # for_each（列表变量 + JSON 字符串 + 超上限截断 + 非法类型）
        res_fe = self.engine.run(
            {
                "id": "reg_fe",
                "nodes": [
                    {"id": "a", "action": "control.set_var", "params": {"name": "total", "value": 0}},
                    {"id": "fe", "action": "control.for_each", "params": {"items": "{{nums}}", "var": "x", "index_var": "idx"}},
                    {"id": "add", "action": "control.set_var", "params": {"name": "total", "value": "{{= total + x }}"}},
                    {"id": "ck", "action": "control.assert", "params": {"actual": "{{total}}", "op": "eq", "expected": 60}},
                ],
                "edges": [
                    {"from": "a", "to": "fe"},
                    {"from": "fe", "to": "add", "port": "body"},
                    {"from": "fe", "to": "ck", "port": "done"},
                ],
            },
            initial_vars={"nums": [10, 20, 30]},
        )
        self.assertTrue(res_fe["summary"]["overall_passed"])

        res_fe_json = self.engine.run({
            "id": "reg_fe_json",
            "nodes": [
                {"id": "fe", "action": "control.for_each", "params": {"items": "[1, 2, 3]", "var": "x"}},
                {"id": "b", "action": "control.set_var", "params": {"name": "lastx", "value": "{{x}}"}},
            ],
            "edges": [{"from": "fe", "to": "b", "port": "body"}],
        })
        self.assertTrue(res_fe_json["summary"]["overall_passed"])
        self.assertEqual(res_fe_json["steps"][-1]["actual"], 3)

        res_fe_cap = self.engine.run({
            "id": "reg_fe_cap",
            "nodes": [
                {"id": "fe", "action": "control.for_each", "params": {"items": [1, 2, 3, 4], "max_items": 2}},
                {"id": "b", "action": "control.set_var", "params": {"name": "v", "value": "{{item}}"}},
            ],
            "edges": [{"from": "fe", "to": "b", "port": "body"}],
        })
        self.assertTrue(res_fe_cap["extra"]["truncated"])
        self.assertFalse(res_fe_cap["summary"]["overall_passed"])

        res_fe_bad = self.engine.run({
            "id": "reg_fe_bad",
            "nodes": [{"id": "fe", "action": "control.for_each", "params": {"items": "not-json"}}],
            "edges": [],
        })
        self.assertFalse(res_fe_bad["summary"]["overall_passed"])

        # while（动态表达式轮询 + max_iters 截断 + 语法预检）
        res_w = self.engine.run({
            "id": "reg_while",
            "nodes": [
                {"id": "init", "action": "control.set_var", "params": {"name": "c", "value": 0}},
                {"id": "w", "action": "control.while", "params": {"condition": "c < 3", "max_iters": 10}},
                {"id": "inc", "action": "control.set_var", "params": {"name": "c", "value": "{{= c + 1 }}"}},
                {"id": "ck", "action": "control.assert", "params": {"actual": "{{c}}", "op": "eq", "expected": 3}},
            ],
            "edges": [
                {"from": "init", "to": "w"},
                {"from": "w", "to": "inc", "port": "body"},
                {"from": "w", "to": "ck", "port": "done"},
            ],
        })
        self.assertTrue(res_w["summary"]["overall_passed"])
        self.assertEqual(sum(1 for s in res_w["steps"] if s["node_id"] == "inc"), 3)

        res_w_cap = self.engine.run({
            "id": "reg_while_cap",
            "nodes": [
                {"id": "w", "action": "control.while", "params": {"condition": "true", "max_iters": 3}},
                {"id": "b", "action": "control.set_var", "params": {"name": "x", "value": 1}},
            ],
            "edges": [{"from": "w", "to": "b", "port": "body"}],
        })
        self.assertTrue(res_w_cap["extra"]["truncated"])
        self.assertFalse(res_w_cap["summary"]["overall_passed"])

        chk_bad_w = self.engine.validate_plan({
            "id": "reg_while_syntax",
            "nodes": [{"id": "w", "action": "control.while", "params": {"condition": "eval('1')"}}],
            "edges": [],
        })
        self.assertFalse(chk_bad_w["ok"])

    def test_parallel_fanout_overlap_merge_and_conflict(self) -> None:
        from scptest.core import ResultListener

        logs = []

        class _LogSpy(ResultListener):
            def on_log(self, run_id, channel, message):
                logs.append((channel, message))

        class _SleepTag(StepPlugin):
            action = "reg.sleep_tag"

            def execute(self, ctx, params):
                time.sleep(0.12)
                ctx.vars[params["key"]] = params["val"]
                return StepResult(ok=True, passed=True, actual=params["val"])

        self.reg.register_step(_SleepTag())

        t0 = time.perf_counter()
        res = self.engine.run(
            {
                "id": "reg_parallel",
                "nodes": [
                    {"id": "s", "action": "control.set_var", "params": {"name": "base", "value": "1"}, "parallel": True},
                    {"id": "p1", "action": "reg.sleep_tag", "params": {"key": "a", "val": "A"}},
                    {"id": "p2", "action": "reg.sleep_tag", "params": {"key": "b", "val": "B"}},
                    {"id": "p3", "action": "reg.sleep_tag", "params": {"key": "shared", "val": "FROM_3"}},
                    {"id": "j", "action": "control.assert", "params": {"actual": "{{a}}{{b}}{{shared}}", "op": "eq", "expected": "ABFROM_3"}, "join": True, "join_mode": "all"},
                ],
                "edges": [
                    {"from": "s", "to": "p1"},
                    {"from": "s", "to": "p2"},
                    {"from": "s", "to": "p3"},
                    {"from": "p1", "to": "j"},
                    {"from": "p2", "to": "j"},
                    {"from": "p3", "to": "j"},
                ],
            },
            listeners=[_LogSpy()],
        )
        dt = time.perf_counter() - t0
        self.assertTrue(res["summary"]["overall_passed"])
        self.assertEqual(sum(1 for st in res["steps"] if st["node_id"] == "j"), 1)
        # 3 个 120ms 分支并行耗时应显著低于串行的 360ms
        self.assertLess(dt, 0.28)

        # 验证冲突告警记录
        res_c = self.engine.run(
            {
                "id": "reg_parallel_conflict",
                "nodes": [
                    {"id": "s", "action": "control.set_var", "params": {"name": "base", "value": "1"}, "parallel": True},
                    {"id": "p1", "action": "control.set_var", "params": {"name": "same", "value": "V1"}},
                    {"id": "p2", "action": "control.set_var", "params": {"name": "same", "value": "V2"}},
                    {"id": "j", "action": "control.assert", "params": {"actual": "{{same}}", "op": "eq", "expected": "V2"}, "join": True},
                ],
                "edges": [
                    {"from": "s", "to": "p1"},
                    {"from": "s", "to": "p2"},
                    {"from": "p1", "to": "j"},
                    {"from": "p2", "to": "j"},
                ],
            },
            listeners=[_LogSpy()],
        )
        self.assertTrue(res_c["summary"]["overall_passed"])
        self.assertTrue(any("并行分支变量冲突" in msg for _, msg in logs))

    def test_regressions_openapi_expr_dos_and_branch_deepcopy(self) -> None:
        from scptest.core import safe_eval_expr
        from scptest.plugins.http import OpenApiImporter

        # 1) OpenApiImporter 识别 > 1024B 描述头后的 paths
        big_desc = "x" * 2500
        raw_oas = f'{{"openapi":"3.0.3","info":{{"title":"T","description":"{big_desc}"}},"paths":{{"/ping":{{"get":{{"summary":"p"}}}}}}}}'.encode("utf-8")
        imp = OpenApiImporter()
        self.assertTrue(imp.can_import("openapi.json", raw_oas))
        self.assertEqual(len(imp.parse("openapi.json", raw_oas)), 1)

        # 2) expr 拒绝超大序列乘法
        with self.assertRaises(ValueError):
            safe_eval_expr("'a' * 10000000", {})
        self.assertEqual(safe_eval_expr("'ab' * 3", {}), "ababab")

        # 3) spawn_branch 深拷贝隔离嵌套可变容器
        class _MutBag(StepPlugin):
            action = "reg.mut_bag"

            def execute(self, ctx, params):
                ctx.vars["bag"].append(params["val"])
                return StepResult(ok=True, passed=True, actual=list(ctx.vars["bag"]))

        self.reg.register_step(_MutBag())
        res = self.engine.run(
            {
                "id": "reg_deepcopy",
                "nodes": [
                    {"id": "s", "action": "control.set_var", "params": {"name": "k", "value": "1"}, "parallel": True},
                    {"id": "b1", "action": "reg.mut_bag", "params": {"val": 1}},
                    {"id": "b2", "action": "reg.mut_bag", "params": {"val": 2}},
                ],
                "edges": [{"from": "s", "to": "b1"}, {"from": "s", "to": "b2"}],
            },
            initial_vars={"bag": []},
        )
        lens = [len(s["actual"]) for s in res["steps"] if s["action"] == "reg.mut_bag"]
        self.assertEqual(lens, [1, 1])

    def test_redaction_actual_and_no_over_redaction(self) -> None:
        from scptest.core import redact_sensitive

        class _FakeLogin(StepPlugin):
            action = "reg.fake_login"

            def execute(self, ctx, params):
                return StepResult(
                    ok=True,
                    passed=True,
                    actual='200 {"access_token":"abc123SECRET","user":"test"}',
                    meta={"note": "Authorization: Bearer super_long_secret_token_value"},
                )

        self.reg.register_step(_FakeLogin())
        res = self.engine.run({
            "id": "reg_redact",
            "steps": [{
                "id": "s1",
                "action": "reg.fake_login",
                "params": {
                    "password": "my-real-password",
                    "headers": {"Authorization": "Bearer header-token-123"},
                    "expect_json": {"token_type": "Bearer"},
                    "extract": {"hub_token": "access_token"},
                },
            }],
        })
        st = res["steps"][0]
        self.assertEqual(st["params"]["password"], "***")
        self.assertEqual(st["params"]["headers"]["Authorization"], "***")
        # 不得过度脱敏 expect_json / extract
        self.assertEqual(st["params"]["expect_json"]["token_type"], "Bearer")
        self.assertEqual(st["params"]["extract"]["hub_token"], "access_token")
        # actual / meta 必须脱敏
        self.assertNotIn("abc123SECRET", st["actual"])
        self.assertIn('"access_token":"***"', st["actual"])
        self.assertNotIn("super_long_secret_token_value", st["meta"]["note"])
        self.assertIn("Bearer ***", st["meta"]["note"])

        # 直接单测函数
        cleaned = redact_sensitive({"Set-Cookie": "sid=xyz"})
        self.assertEqual(cleaned["Set-Cookie"], "***")

    def test_teardown_failed_flag_and_html_banner(self) -> None:
        from scptest.plugins.reporters import HtmlReportListener

        with tempfile.TemporaryDirectory() as td:
            st = LocalFileStorage(Path(td))
            lis = HtmlReportListener(storage=st)
            res = self.engine.run(
                {
                    "id": "reg_td_fail",
                    "teardown": [{"id": "td1", "action": "control.assert", "params": {"actual": "a", "op": "eq", "expected": "b"}}],
                    "steps": [{"id": "s1", "action": "control.set_var", "params": {"name": "ok", "value": "1"}}],
                },
                listeners=[lis],
            )
            self.assertTrue(res["summary"].get("teardown_failed"))
            self.assertTrue(res["extra"].get("teardown_failed"))
            html_txt = Path(res["report_html"]).read_text(encoding="utf-8")
            self.assertIn("清理阶段 (teardown) 存在失败", html_txt)

    def test_http_extract_fail_fast(self) -> None:
        from scptest.plugins.http import HttpRequestStep, HttpResource
        from scptest.core import RunContext

        class _FakeHttp(HttpResource):
            def request(self, method, path, body=None, headers=None):
                return {"ok": True, "status": 201, "body": '{"upload_id":"u1"}', "headers": {"ETag": '"v1"'}, "duration_ms": 1.0}

        ctx = RunContext(run_id="t_ext", resources={"default": _FakeHttp()})
        step = HttpRequestStep()
        # 缺失 JSON 字段应失败而非静默跳过
        r_bad = step.execute(ctx, {"method": "POST", "path": "/x", "expect_status": 201, "extract": {"uid": "id"}})
        self.assertFalse(r_bad.passed)
        self.assertIn("提取 JSON 字段失败", r_bad.error)
        # 正常提取 JSON + 响应头
        r_ok = step.execute(ctx, {"method": "POST", "path": "/x", "expect_status": 201, "extract": {"uid": "upload_id"}, "extract_headers": {"etag": "etag"}})
        self.assertTrue(r_ok.passed)
        self.assertEqual(ctx.vars["uid"], "u1")
        self.assertEqual(ctx.vars["etag"], '"v1"')

    def test_when_and_skip_if_undefined(self) -> None:
        res = self.engine.run({
            "id": "reg_skip_td",
            "steps": [
                {"id": "s1", "action": "control.set_var", "params": {"name": "flag", "value": False}},
                {"id": "s2", "action": "control.set_var", "params": {"name": "only_when_true", "value": "NO"}, "when": "flag"},
                {"id": "s3", "action": "control.set_var", "params": {"name": "after_skip", "value": "YES"}},
            ],
            "teardown": [
                {"id": "td1", "action": "control.assert", "params": {"actual": "{{never_created_id}}", "op": "eq", "expected": "x"}, "skip_if_undefined": True},
                {"id": "td2", "action": "control.assert", "params": {"actual": "{{after_skip}}", "op": "eq", "expected": "YES"}, "skip_if_undefined": ["after_skip"]},
            ],
        })
        self.assertTrue(res["summary"]["overall_passed"])
        self.assertEqual(res["summary"]["skipped"], 2)
        self.assertFalse(res["summary"].get("teardown_failed", False))

    def test_multipart_sha256_openapi_draft_and_browser_reg(self) -> None:
        import base64
        import hashlib
        from scptest.plugins.http import HttpRequestStep, HttpResource, _encode_multipart
        from scptest.plugins.http.openapi_gen import generate_plan_draft
        from scptest.core import RunContext

        payload_bytes = base64.b64decode("iVBORw0KGgoAAQID//4=")
        raw_mp, ctype = _encode_multipart({
            "fields": {"kind": "attachment"},
            "files": {"file": {"filename": "a.bin", "content_type": "application/octet-stream", "content_base64": "iVBORw0KGgoAAQID//4="}},
        })
        self.assertIn("multipart/form-data; boundary=", ctype)
        self.assertIn(payload_bytes, raw_mp)

        # SHA-256 校验
        class _BinHttp(HttpResource):
            def request(self, method, path, body=None, headers=None, *, multipart=None):
                return {"ok": True, "status": 200, "body": "", "raw_bytes": payload_bytes, "headers": {}, "duration_ms": 1.0}

        ctx = RunContext(run_id="t_sha", resources={"default": _BinHttp()})
        sha = hashlib.sha256(payload_bytes).hexdigest()
        r_ok = HttpRequestStep().execute(ctx, {"path": "/bin", "binary": True, "expect_sha256": sha, "extract_sha256": "got_sha"})
        self.assertTrue(r_ok.passed)
        self.assertEqual(ctx.vars["got_sha"], sha)
        r_bad = HttpRequestStep().execute(ctx, {"path": "/bin", "binary": True, "expect_sha256": "0" * 64})
        self.assertFalse(r_bad.passed)

        # OpenAPI 草稿生成（含 Bearer / If-Match / ETag 提取）
        spec = b'{"openapi":"3.0.3","info":{"title":"Demo"},"security":[{"BearerAuth":[]}],"components":{"securitySchemes":{"BearerAuth":{"type":"http","scheme":"bearer"}}},"paths":{"/items/{id}":{"patch":{"parameters":[{"name":"If-Match","in":"header","required":true,"schema":{"type":"string"}}],"requestBody":{"content":{"application/json":{"schema":{"type":"object","required":["name"],"properties":{"name":{"type":"string"}}}}}},"responses":{"200":{"headers":{"ETag":{"schema":{"type":"string"}}}}}}}}}'
        draft = generate_plan_draft("api.json", spec, base_url="http://127.0.0.1:8080")
        self.assertEqual(len(draft["nodes"]), 1)
        p = draft["nodes"][0]["params"]
        self.assertEqual(p["headers"]["Authorization"], "Bearer {{token}}")
        self.assertEqual(p["headers"]["If-Match"], "{{etag}}")
        self.assertEqual(p["extract_headers"]["etag"], "ETag")
        self.assertEqual(p["json"], {"name": "example"})

        # browser 插件延迟注册且不破坏启动
        reg = get_default_registry()
        self.assertTrue(reg.has_resource("browser"))
        self.assertTrue(reg.has_step("browser.goto"))

    def test_job_manager_async_events_and_cancel(self) -> None:
        from scptest.core import JobManager

        jm = JobManager()
        job = jm.start(self.engine, {
            "id": "reg_job_ok",
            "steps": [
                {"id": "s1", "action": "control.set_var", "params": {"name": "x", "value": 1}},
                {"id": "s2", "action": "control.assert", "params": {"actual": "{{x}}", "op": "eq", "expected": 1}},
            ],
        })
        events = list(jm.iter_events(job["job_id"], heartbeat_s=1.0))
        self.assertTrue(any(ev == "step" for ev, _ in events))
        self.assertEqual(events[-1][0], "done")
        self.assertEqual(events[-1][1]["status"], "passed")

        # 异步取消
        job2 = jm.start(self.engine, {
            "id": "reg_job_cancel",
            "mode": "repeat",
            "repeat": {"count": 20, "interval_ms": 200},
            "steps": [{"id": "s1", "action": "control.set_var", "params": {"name": "x", "value": "{{iteration}}"}}],
        })
        time.sleep(0.05)
        self.assertTrue(jm.cancel(job2["job_id"], reason="unit_stop"))
        done2 = jm.wait(job2["job_id"], timeout_s=2.0)
        self.assertIsNotNone(done2)
        self.assertEqual(done2["status"], "cancelled")

    def test_job_events_reconnect_cursor_and_done_once(self) -> None:
        import threading as _threading
        from scptest.core import JobManager

        gate = _threading.Event()
        started = _threading.Event()

        class _GateStep(StepPlugin):
            action = "reg.gate_wait"

            def execute(self, ctx, params):
                started.set()
                gate.wait(3.0)
                return StepResult(ok=True, passed=True, actual="gate-open")

        self.reg.register_step(_GateStep())
        jm = JobManager()
        job = jm.start(self.engine, {
            "id": "reg_job_reconnect",
            "project_id": "proj_alpha",
            "nodes": [
                {"id": "s1", "action": "control.set_var", "params": {"name": "a", "value": 1}},
                {"id": "g", "action": "reg.gate_wait", "params": {}},
                {"id": "s2", "action": "control.set_var", "params": {"name": "b", "value": 2}},
            ],
            "edges": [
                {"from": "s1", "to": "g"},
                {"from": "g", "to": "s2"},
            ],
        })
        self.assertEqual(job["project_id"], "proj_alpha")

        gen = jm.iter_events(job["job_id"], from_index=0, include_id=True, heartbeat_s=0.2)
        first_name, first_payload, first_id = next(gen)
        self.assertEqual(first_name, "step")
        self.assertEqual(first_id, 1)
        cursor = first_id
        gen.close()  # 模拟客户端中途断开

        self.assertTrue(started.wait(2.0))
        gate.set()
        snap = jm.wait(job["job_id"], timeout_s=5.0)
        self.assertIsNotNone(snap)
        self.assertTrue(snap["done"])
        self.assertEqual(snap["status"], "passed")

        # 从断点续传：不重复已消费事件，done 恰好一次且位于末尾
        resumed = list(jm.iter_events(job["job_id"], from_index=cursor, include_id=True, heartbeat_s=0.2))
        ids = [row[2] for row in resumed]
        self.assertTrue(ids)
        self.assertTrue(all(i is not None for i in ids))
        self.assertEqual(ids, sorted(ids))
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(i > cursor for i in ids))
        done_events = [ev for name, ev, _ in resumed if name == "done"]
        self.assertEqual(len(done_events), 1)
        self.assertEqual(resumed[-1][0], "done")
        self.assertEqual(done_events[0]["status"], "passed")
        self.assertEqual(done_events[0]["project_id"], "proj_alpha")
        self.assertIn("/api/runs/", done_events[0]["report_html_url"])
        self.assertIn("project_id=proj_alpha", done_events[0]["report_html_url"])

    def test_job_completed_replay_and_cursor_validation(self) -> None:
        from scptest.core import JobManager

        jm = JobManager()
        job = jm.start(self.engine, {
            "id": "reg_job_replay",
            "project_id": "proj_alpha",
            "steps": [
                {"id": "s1", "action": "control.set_var", "params": {"name": "x", "value": 1}},
                {"id": "s2", "action": "control.assert", "params": {"actual": "{{x}}", "op": "eq", "expected": 1}},
            ],
        })
        snap = jm.wait(job["job_id"], timeout_s=5.0)
        self.assertTrue(snap["done"])
        total = snap["event_count"]
        self.assertGreaterEqual(total, 3)  # 至少 2 个 step + 1 个持久化 done

        all_events = list(jm.iter_events(job["job_id"], from_index=0, include_id=True, heartbeat_s=0.2))
        self.assertEqual([eid for _, _, eid in all_events], list(range(1, total + 1)))
        self.assertEqual(sum(1 for name, _, _ in all_events if name == "done"), 1)
        self.assertEqual(all_events[-1][0], "done")
        self.assertEqual([name for name, _, _ in all_events[:-1]], ["step"] * (total - 1))

        tail = list(jm.iter_events(job["job_id"], from_index=total - 1, include_id=True, heartbeat_s=0.2))
        self.assertEqual(len(tail), 1)
        self.assertEqual(tail[0][0], "done")
        self.assertEqual(tail[0][2], total)

        neg = list(jm.iter_events(job["job_id"], from_index=-5, include_id=True, heartbeat_s=0.2))
        self.assertEqual([eid for _, _, eid in neg], list(range(1, total + 1)))

        # 未来游标不得吞掉/重复事件，也不得阻塞
        future = list(jm.iter_events(job["job_id"], from_index=total + 100, include_id=True, heartbeat_s=0.2))
        self.assertEqual(future, [])

        bad = list(jm.iter_events(job["job_id"], from_index="not-an-int", include_id=True, heartbeat_s=0.2))  # type: ignore[arg-type]
        self.assertEqual(len(bad), total)

        # 同一断点重复连接必须得到完全一致的事件序列
        replay_a = list(jm.iter_events(job["job_id"], from_index=1, include_id=True, heartbeat_s=0.2))
        replay_b = list(jm.iter_events(job["job_id"], from_index=1, include_id=True, heartbeat_s=0.2))
        self.assertEqual(replay_a, replay_b)

        # 已完成任务再取消不得追加事件或改变状态
        before = jm.get(job["job_id"], include_result=False)["event_count"]
        self.assertTrue(jm.cancel(job["job_id"], reason="late"))
        after = jm.get(job["job_id"], include_result=False)
        self.assertEqual(after["event_count"], before)
        self.assertEqual(after["status"], "passed")

    def test_job_sse_endpoint_ids_and_last_event_id(self) -> None:
        import json as _json
        try:
            from fastapi.testclient import TestClient
        except Exception as exc:  # pragma: no cover
            self.skipTest(f"fastapi TestClient 不可用: {exc}")
        from scptest import ui_server
        from scptest.core import JobManager

        def _parse_sse(text):
            events = []
            cur = {"id": None, "event": "", "data": ""}
            for line in text.splitlines():
                if line == "":
                    if cur["event"] or cur["data"]:
                        events.append(dict(cur))
                    cur = {"id": None, "event": "", "data": ""}
                    continue
                if line.startswith("id:"):
                    cur["id"] = int(line[3:].strip())
                elif line.startswith("event:"):
                    cur["event"] = line[6:].strip()
                elif line.startswith("data:"):
                    cur["data"] += line[5:].strip()
            if cur["event"] or cur["data"]:
                events.append(dict(cur))
            return events

        old_jm = ui_server.JOB_MANAGER
        ui_server.JOB_MANAGER = JobManager()
        try:
            job = ui_server.JOB_MANAGER.start(self.engine, {
                "id": "reg_sse_api",
                "project_id": "proj_alpha",
                "steps": [
                    {"id": "s1", "action": "control.set_var", "params": {"name": "x", "value": 1}},
                    {"id": "s2", "action": "control.assert", "params": {"actual": "{{x}}", "op": "eq", "expected": 1}},
                ],
            })
            snap = ui_server.JOB_MANAGER.wait(job["job_id"], timeout_s=5.0)
            self.assertTrue(snap["done"])
            total = snap["event_count"]

            client = TestClient(ui_server.app)
            url = f"/api/jobs/{job['job_id']}/events"

            r_all = client.get(url)
            self.assertEqual(r_all.status_code, 200)
            self.assertIn("text/event-stream", r_all.headers.get("content-type", ""))
            ev_all = _parse_sse(r_all.text)
            self.assertEqual([e["id"] for e in ev_all], list(range(1, total + 1)))
            self.assertEqual(ev_all[-1]["event"], "done")
            self.assertEqual(_json.loads(ev_all[-1]["data"])["project_id"], "proj_alpha")

            # 浏览器 Last-Event-ID 续传：只返回游标之后的事件
            r_hdr = client.get(url, headers={"Last-Event-ID": "2"})
            ev_hdr = _parse_sse(r_hdr.text)
            self.assertTrue(ev_hdr)
            self.assertTrue(all(e["id"] is not None and e["id"] > 2 for e in ev_hdr))
            self.assertEqual(ev_hdr[-1]["event"], "done")
            self.assertEqual(len({e["id"] for e in ev_hdr}), len(ev_hdr))

            r_q = client.get(url, params={"from_index": 1})
            self.assertEqual(_parse_sse(r_q.text)[0]["id"], 2)

            # Last-Event-ID 优先于查询参数
            r_pref = client.get(url, params={"from_index": 0}, headers={"Last-Event-ID": "2"})
            self.assertEqual(_parse_sse(r_pref.text)[0]["id"], 3)

            # 非法 header 回退到 from_index
            r_bad = client.get(url, params={"from_index": 1}, headers={"Last-Event-ID": "abc"})
            self.assertEqual(_parse_sse(r_bad.text)[0]["id"], 2)

            r_neg = client.get(url, headers={"Last-Event-ID": "-9"})
            self.assertEqual(_parse_sse(r_neg.text)[0]["id"], 1)

            self.assertEqual(client.get("/api/jobs/does-not-exist/events").status_code, 404)
        finally:
            ui_server.JOB_MANAGER = old_jm

    def test_parallel_conflicts_exposed_and_nested_branch_isolation(self) -> None:
        res = self.engine.run(
            {
                "id": "reg_parallel_conflict_extra",
                "nodes": [
                    {"id": "s", "action": "control.set_var", "params": {"name": "base", "value": "1"}, "parallel": True},
                    {"id": "p1", "action": "control.set_var", "params": {"name": "same", "value": "V1"}},
                    {"id": "p2", "action": "control.set_var", "params": {"name": "same", "value": "V2"}},
                    {"id": "j", "action": "control.assert", "params": {"actual": "{{same}}", "op": "eq", "expected": "V2"}, "join": True},
                ],
                "edges": [
                    {"from": "s", "to": "p1"},
                    {"from": "s", "to": "p2"},
                    {"from": "p1", "to": "j"},
                    {"from": "p2", "to": "j"},
                ],
            }
        )
        conflicts = res["extra"]["parallel_conflicts"]
        self.assertEqual(len(conflicts), 1)
        self.assertIn("并行分支变量冲突", conflicts[0])
        self.assertIn("'same'", conflicts[0])
        self.assertIn("V1", conflicts[0])
        self.assertIn("V2", conflicts[0])
        self.assertEqual(res["summary"]["parallel_conflicts"], 1)

        ok = self.engine.run({
            "id": "reg_parallel_no_conflict",
            "steps": [{"id": "s1", "action": "control.set_var", "params": {"name": "a", "value": "1"}}],
        })
        self.assertEqual(ok["extra"]["parallel_conflicts"], [])
        self.assertNotIn("parallel_conflicts", ok["summary"])

        class _NestedMut(StepPlugin):
            action = "reg.nested_mut"

            def execute(self, ctx, params):
                ctx.vars["bag"]["items"].append(params["val"])
                if params.get("fail"):
                    return StepResult(ok=False, passed=False, error="branch-failed", actual="failed-but-reported")
                return StepResult(ok=True, passed=True, actual="ok")

        self.reg.register_step(_NestedMut())
        nested = self.engine.run(
            {
                "id": "reg_nested_conflict",
                "nodes": [
                    {"id": "s", "action": "control.set_var", "params": {"name": "k", "value": "1"}, "parallel": True},
                    {"id": "p1", "action": "reg.nested_mut", "params": {"val": "A"}},
                    {"id": "p2", "action": "reg.nested_mut", "params": {"val": "B", "fail": True}},
                    {"id": "j", "action": "control.assert", "params": {"actual": "{{bag.items}}", "op": "eq", "expected": ["B"]}, "join": True, "join_mode": "all"},
                ],
                "edges": [
                    {"from": "s", "to": "p1"},
                    {"from": "s", "to": "p2"},
                    {"from": "p1", "to": "j"},
                    {"from": "p2", "to": "j"},
                ],
            },
            initial_vars={"bag": {"items": []}},
        )
        # 失败分支仍参与确定性合并，嵌套修改被隔离在各自分支上下文
        self.assertFalse(nested["summary"]["overall_passed"])
        self.assertEqual(len(nested["extra"]["parallel_conflicts"]), 1)
        self.assertTrue(any("bag" in msg for msg in nested["extra"]["parallel_conflicts"]))
        join_steps = [st for st in nested["steps"] if st["node_id"] == "j"]
        self.assertEqual(len(join_steps), 1)
        self.assertTrue(join_steps[0]["passed"])
        self.assertEqual(join_steps[0]["actual"], "['B']")

    def test_resource_disconnect_on_pass_fail_cancel_timeout_and_errors(self) -> None:
        import threading as _threading
        from scptest.core import CancelToken, ResourcePlugin

        log: list[tuple[str, str]] = []

        class _SpyRes(ResourcePlugin):
            resource_type = "spy_res"

            def connect(self, config):
                self.tag = str(config.get("tag", ""))
                self.fail_disconnect = bool(config.get("fail_disconnect", False))
                log.append((self.tag, "connect"))
                if config.get("fail_connect"):
                    raise RuntimeError("connect boom")

            def disconnect(self):
                log.append((self.tag, "disconnect"))
                if self.fail_disconnect:
                    raise RuntimeError("disconnect boom")

            def identity(self):
                return {"type": "spy_res", "tag": getattr(self, "tag", "")}

        self.reg.register_resource(_SpyRes)

        def _plan(rid: str, tag: str, **extra):
            return {
                "id": rid,
                "resources": {"default": {"type": "spy_res", "tag": tag}},
                "steps": [{"id": "s1", "action": "control.set_var", "params": {"name": "x", "value": 1}}],
                **extra,
            }

        log.clear()
        res = self.engine.run(_plan("r_pass", "pass"))
        self.assertTrue(res["summary"]["overall_passed"])
        self.assertEqual(log, [("pass", "connect"), ("pass", "disconnect")])

        log.clear()
        res = self.engine.run({
            "id": "r_fail",
            "resources": {"default": {"type": "spy_res", "tag": "fail"}},
            "steps": [{"id": "s1", "action": "control.assert", "params": {"actual": "1", "op": "eq", "expected": "2"}}],
        })
        self.assertFalse(res["summary"]["overall_passed"])
        self.assertEqual(log, [("fail", "connect"), ("fail", "disconnect")])

        log.clear()
        tok = CancelToken()
        _threading.Timer(0.03, lambda: tok.cancel("stop")).start()
        res = self.engine.run(_plan("r_cancel", "cancel", steps=[
            {"id": "s1", "action": "control.sleep", "params": {"ms": 500}},
        ]), cancel_token=tok)
        self.assertEqual(res["summary"]["status"], "cancelled")
        self.assertEqual(log, [("cancel", "connect"), ("cancel", "disconnect")])

        log.clear()
        res = self.engine.run({
            "id": "r_timeout",
            "resources": {"default": {"type": "spy_res", "tag": "timeout"}},
            "steps": [{"id": "s1", "action": "unit.slow", "timeout_s": 0.03}],
        })
        self.assertFalse(res["summary"]["overall_passed"])
        self.assertEqual(log, [("timeout", "connect"), ("timeout", "disconnect")])

        log.clear()
        res = self.engine.run({
            "id": "r_connect_fail",
            "resources": {
                "r1": {"type": "spy_res", "tag": "first"},
                "r2": {"type": "spy_res", "tag": "second", "fail_connect": True},
            },
            "steps": [{"id": "s1", "action": "control.set_var", "params": {"name": "x", "value": 1}}],
        })
        self.assertEqual(res["summary"]["status"], "error")
        self.assertEqual(log, [("first", "connect"), ("second", "connect"), ("first", "disconnect")])

        log.clear()
        res = self.engine.run({
            "id": "r_disconnect_fail",
            "resources": {
                "r1": {"type": "spy_res", "tag": "bad_disc", "fail_disconnect": True},
                "r2": {"type": "spy_res", "tag": "good_disc"},
            },
            "steps": [{"id": "s1", "action": "control.set_var", "params": {"name": "x", "value": 1}}],
        })
        self.assertTrue(res["summary"]["overall_passed"])
        self.assertIn(("bad_disc", "disconnect"), log)
        self.assertIn(("good_disc", "disconnect"), log)

    def test_timeout_guard_blocks_all_dict_mutations(self) -> None:
        import threading as _threading
        from scptest.core.engine import _GuardedVars

        live_backing = {"a": 1}
        live = _GuardedVars(live_backing, _threading.Event())
        live["a"] = 2
        live.update({"b": 3})
        self.assertEqual(live.setdefault("c", 4), 4)
        self.assertEqual(live_backing, {"a": 2, "b": 3, "c": 4})
        self.assertEqual(live.pop("b"), 3)
        del live["a"]
        self.assertEqual(live.popitem()[0], "c")
        self.assertEqual(live_backing, {})

        backing = {"a": 1, "b": 2}
        expired = _threading.Event()
        gv = _GuardedVars(backing, expired)
        expired.set()
        gv["a"] = 99
        del gv["a"]
        self.assertIsNone(gv.pop("b"))
        self.assertEqual(gv.pop("missing", "default"), "default")
        gv.clear()
        self.assertEqual(gv.setdefault("c", 3), 3)
        gv.update({"d": 4})
        gv.update(e=5)
        with self.assertRaises(KeyError):
            gv.popitem()
        self.assertEqual(backing, {"a": 1, "b": 2})

    def test_repeat_p95_nearest_rank(self) -> None:
        from scptest.core.engine import _nearest_rank_percentile

        self.assertEqual(_nearest_rank_percentile([], 95), 0.0)
        self.assertEqual(_nearest_rank_percentile([42.0], 95), 42.0)
        values = [float(i) for i in range(1, 21)]
        self.assertEqual(_nearest_rank_percentile(values, 50), 10.0)
        self.assertEqual(_nearest_rank_percentile(values, 95), 19.0)
        self.assertEqual(_nearest_rank_percentile(values, 99), 20.0)
        self.assertEqual(_nearest_rank_percentile([5.0, 1.0, 3.0, 2.0, 4.0], 95), 5.0)

        res = self.engine.run({
            "id": "reg_repeat_p95",
            "mode": "repeat",
            "repeat": {"count": 3, "interval_ms": 0},
            "steps": [{"id": "s1", "action": "control.set_var", "params": {"name": "x", "value": "{{iteration}}"}}],
        })
        stats = res["summary"]["repeat_stats"]
        self.assertEqual(stats["count"], 3)
        self.assertGreaterEqual(stats["p95_ms"], stats["p50_ms"])
        self.assertLessEqual(stats["p95_ms"], stats["max_ms"])

    def test_exclusive_resource_locking(self) -> None:
        import threading
        from scptest.core import ResourcePlugin, PluginRegistry

        state = {"active": 0, "max_active": 0}
        guard = threading.Lock()

        class _ExclusiveRes(ResourcePlugin):
            resource_type = "ex_dummy"
            exclusive = True

            def connect(self, config):
                pass

            def disconnect(self):
                pass

            def identity(self):
                return {"type": "ex_dummy"}

        class _SharedRes(ResourcePlugin):
            resource_type = "sh_dummy"
            exclusive = False

            def connect(self, config):
                pass

            def disconnect(self):
                pass

            def identity(self):
                return {"type": "sh_dummy"}

        class _OverlapStep(StepPlugin):
            action = "reg.overlap_check"
            required_resource = "ex_dummy"

            def execute(self, ctx, params):
                with guard:
                    state["active"] += 1
                    state["max_active"] = max(state["max_active"], state["active"])
                time.sleep(0.08)
                with guard:
                    state["active"] -= 1
                return StepResult(ok=True, passed=True, actual="ok")

        reg = PluginRegistry()
        from scptest.plugins import control
        control.register(reg)
        reg.register_resource(_ExclusiveRes)
        reg.register_resource(_SharedRes)
        reg.register_step(_OverlapStep())
        eng = GenericEngine(reg)

        plan_ex = {
            "id": "reg_ex_lock",
            "resources": {"default": {"type": "ex_dummy"}},
            "nodes": [
                {"id": "s", "action": "control.set_var", "params": {"name": "x", "value": "1"}, "parallel": True},
                {"id": "p1", "action": "reg.overlap_check", "params": {}},
                {"id": "p2", "action": "reg.overlap_check", "params": {}},
                {"id": "p3", "action": "reg.overlap_check", "params": {}},
            ],
            "edges": [
                {"from": "s", "to": "p1"},
                {"from": "s", "to": "p2"},
                {"from": "s", "to": "p3"},
            ],
        }
        r_ex = eng.run(plan_ex)
        self.assertTrue(r_ex["summary"]["overall_passed"])
        self.assertEqual(state["max_active"], 1)

        # 非 exclusive 资源允许真并发重叠
        state["active"] = 0
        state["max_active"] = 0
        plan_sh = {**plan_ex, "id": "reg_sh_unlock", "resources": {"default": {"type": "sh_dummy"}}}
        r_sh = eng.run(plan_sh)
        self.assertTrue(r_sh["summary"]["overall_passed"])
        self.assertGreaterEqual(state["max_active"], 2)

    def test_retry_exponential_backoff_and_status_filter(self) -> None:
        calls = {"n": 0}

        class _FlakyStatusStep(StepPlugin):
            action = "reg.flaky_status"

            def execute(self, ctx, params):
                calls["n"] += 1
                seq = params["seq"]
                st = seq[min(calls["n"] - 1, len(seq) - 1)]
                passed = (st == 200)
                return StepResult(ok=True, passed=passed, actual=str(st), error="" if passed else f"http {st}", meta={"status_code": st})

        self.reg.register_step(_FlakyStatusStep())

        # 503 -> 503 -> 200，退避 20 -> 40 -> cap 30
        calls["n"] = 0
        r_ok = self.engine.run({
            "id": "reg_backoff_ok",
            "steps": [{
                "id": "s1",
                "action": "reg.flaky_status",
                "retry": 3,
                "retry_delay_ms": 20,
                "retry_backoff": 2.0,
                "retry_max_delay_ms": 30,
                "retry_on_status": [502, 503],
                "params": {"seq": [503, 503, 200]},
            }],
        })
        self.assertTrue(r_ok["summary"]["overall_passed"])
        self.assertEqual(calls["n"], 3)
        self.assertEqual(r_ok["steps"][0]["meta"]["retry_delays_ms"], [20, 30])

        # 400 不在 retry_on_status 中，应立即中止重试
        calls["n"] = 0
        r_skip = self.engine.run({
            "id": "reg_backoff_skip",
            "steps": [{
                "id": "s1",
                "action": "reg.flaky_status",
                "retry": 3,
                "retry_delay_ms": 10,
                "retry_backoff": 2.0,
                "retry_on_status": [502, 503],
                "params": {"seq": [400, 200]},
            }],
        })
        self.assertFalse(r_skip["summary"]["overall_passed"])
        self.assertEqual(calls["n"], 1)

        # validate_plan 拒绝非法 retry_backoff / retry_max_delay_ms
        chk = self.engine.validate_plan({
            "id": "reg_backoff_bad",
            "steps": [{"id": "s1", "action": "control.set_var", "retry_backoff": 0.5, "retry_max_delay_ms": -1, "params": {"name": "a", "value": 1}}],
        })
        self.assertFalse(chk["ok"])
        self.assertTrue(any("retry_backoff" in e for e in chk["errors"]))
        self.assertTrue(any("retry_max_delay_ms" in e for e in chk["errors"]))

    def test_http_sandbox_schema_where_and_extract_status(self) -> None:
        import json as _json
        import tempfile
        from pathlib import Path
        from scptest.plugins.http import HttpRequestStep, HttpResource
        from scptest.core import RunContext

        sample_json = _json.dumps({
            "items": [
                {"id": "1", "sequence": 1, "action": "AdminInitialized", "outcome": "success"},
                {"id": "2", "sequence": 3, "action": "ProjectCreated", "outcome": "success"},
            ]
        })

        class _JsonHttp(HttpResource):
            def request(self, method, path, body=None, headers=None, *, multipart=None):
                return {"ok": True, "status": 200, "body": sample_json, "raw_bytes": sample_json.encode("utf-8"), "headers": {}, "duration_ms": 1.0}

        with tempfile.TemporaryDirectory() as td:
            res_obj = _JsonHttp()
            res_obj.connect({"base_url": "http://127.0.0.1:9", "artifact_dir": td})
            ctx = RunContext(run_id="t_adv", resources={"default": res_obj})

            # 沙箱拒绝越界路径
            r_esc = HttpRequestStep().execute(ctx, {"path": "/audit", "save_body_to": "../escape.bin"})
            self.assertFalse(r_esc.passed)
            self.assertIn("沙箱", r_esc.error)

            # 沙箱允许目录内落盘 + schema + where + extract_status
            schema = {
                "type": "object",
                "required": ["items"],
                "properties": {
                    "items": {
                        "type": "array",
                        "minItems": 1,
                        "items": {
                            "type": "object",
                            "required": ["id", "sequence", "action", "outcome"],
                            "properties": {
                                "id": {"type": "string"},
                                "sequence": {"type": "integer", "minimum": 1},
                                "action": {"type": "string", "minLength": 1},
                                "outcome": {"type": "string"},
                            },
                        },
                    }
                },
            }
            r_ok = HttpRequestStep().execute(ctx, {
                "path": "/audit",
                "save_body_to": "sub/audit.json",
                "extract_status": "audit_st",
                "expect_json_schema": schema,
                "expect_json_where": [
                    {
                        "path": "items",
                        "min_len": 2,
                        "any": {"action": "AdminInitialized"},
                        "all": {"action": "__not_empty__"},
                        "strictly_increasing": "sequence",
                    }
                ],
            })
            self.assertTrue(r_ok.passed, r_ok.error)
            self.assertEqual(ctx.vars["audit_st"], 200)
            self.assertTrue((Path(td) / "sub" / "audit.json").exists())

            # schema 失败
            bad_schema = {**schema, "properties": {"items": {"type": "array", "items": {"type": "object", "required": ["missing_field"]}}}}
            r_sbad = HttpRequestStep().execute(ctx, {"path": "/audit", "expect_json_schema": bad_schema})
            self.assertFalse(r_sbad.passed)
            self.assertIn("missing_field", r_sbad.error)

            # where 失败（any 不匹配）
            r_wbad = HttpRequestStep().execute(ctx, {"path": "/audit", "expect_json_where": [{"path": "items", "any": {"action": "NoSuchAction"}}]})
            self.assertFalse(r_wbad.passed)
            self.assertIn("未找到满足", r_wbad.error)

            # strictly_increasing 失败
            bad_inc = _json.dumps({"items": [{"sequence": 5}, {"sequence": 2}]})

            class _BadIncHttp(HttpResource):
                def request(self, method, path, body=None, headers=None, *, multipart=None):
                    return {"ok": True, "status": 200, "body": bad_inc, "raw_bytes": bad_inc.encode("utf-8"), "headers": {}, "duration_ms": 1.0}

            ctx2 = RunContext(run_id="t_inc", resources={"default": _BadIncHttp()})
            r_ibad = HttpRequestStep().execute(ctx2, {"path": "/audit", "expect_json_where": [{"path": "items", "strictly_increasing": "sequence"}]})
            self.assertFalse(r_ibad.passed)
            self.assertIn("非严格递增", r_ibad.error)

    def test_projects_envs_plugin_packs_and_interfaces(self) -> None:
        import tempfile
        from pathlib import Path
        from scptest.core import (
            annotate_plugins_meta,
            find_plan_template_vars,
            list_envs,
            list_projects,
            load_env,
            load_project,
            plan_used_packs,
            save_env,
            save_project,
        )

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            p = save_project(root, {
                "id": "web_app",
                "name": "Web App",
                "default_env": "staging.local",
                "enabled_plugins": ["http"],
            })
            self.assertIn("control", p["enabled_plugins"])
            self.assertIn("reporters", p["enabled_plugins"])
            self.assertIn("http", p["enabled_plugins"])
            self.assertNotIn("scp", p["enabled_plugins"])
            self.assertEqual(len(list_projects(root)), 1)

            # 环境保存 + 敏感字段保留 + 掩码读取
            save_env(root, "web_app", "staging.local", {
                "description": "预发环境",
                "resources": {"default": {"type": "http", "base_url": "http://127.0.0.1:8080"}},
                "vars": {"username": "qa", "password": "SuperSecretPassword!"},
            })
            masked = load_env(root, "web_app", "staging.local", reveal_secrets=False)
            self.assertEqual(masked["vars"]["password"], "__KEEP_SECRET__")
            # 提交 __KEEP_SECRET__ 不覆盖旧密码
            save_env(root, "web_app", "staging.local", {
                "resources": {"default": {"type": "http", "base_url": "http://127.0.0.1:9090"}},
                "vars": {"username": "qa2", "password": "__KEEP_SECRET__"},
            })
            revealed = load_env(root, "web_app", "staging.local", reveal_secrets=True)
            self.assertEqual(revealed["vars"]["username"], "qa2")
            self.assertEqual(revealed["vars"]["password"], "SuperSecretPassword!")
            self.assertEqual(len(list_envs(root, "web_app")), 1)

            # 插件启用注释 & plan_used_packs & 缺失变量扫描
            meta = annotate_plugins_meta(
                {"steps": [{"action": "http.request"}, {"action": "desktop.screenshot"}]},
                enabled_plugins=load_project(root, "web_app")["enabled_plugins"],
            )
            http_pack = next(x for x in meta["packs"] if x["id"] == "http")
            self.assertTrue(http_pack["enabled"])
            self.assertNotIn("scp", [x["id"] for x in meta["packs"]])
            plan = {
                "resources": {"default": {"type": "http"}},
                "steps": [
                    {"id": "s1", "action": "http.request", "params": {"path": "/login", "json": {"u": "{{username}}", "p": "{{missing_pw}}"}, "extract": {"tok": "token"}}},
                    {"id": "s2", "action": "http.request", "params": {"path": "/me", "headers": {"Authorization": "Bearer {{tok}}"}}},
                ],
            }
            self.assertEqual(plan_used_packs(plan), ["http"])
            self.assertEqual(find_plan_template_vars(plan), ["missing_pw", "username"])

            desktop_plan = {
                "resources": {"default": {"type": "desktop"}},
                "steps": [{"id": "ui", "action": "desktop.screenshot", "params": {"name": "ui"}}],
            }
            self.assertEqual(plan_used_packs(desktop_plan), ["desktop"])
            desktop_pack = next(x for x in meta["packs"] if x["id"] == "desktop")
            self.assertFalse(desktop_pack["enabled"])

    def test_diff_check_track_and_ignore_keys(self) -> None:
        from types import SimpleNamespace
        from scptest.plugins.control import DiffCheckStep

        class _FakeRes:
            def __init__(self, data):
                self._data = data

            def snapshot(self):
                return dict(self._data)

        step = DiffCheckStep()
        ctx = SimpleNamespace(
            snapshots={"base": {"cfg": "A", "s4.处理时间_us": "100", "s6.解码结果长度": "50", "tmp": "1"}},
            get_resource=lambda _: _FakeRes({"cfg": "A", "s4.处理时间_us": "120", "s6.解码结果长度": "53", "tmp": "2"}),
        )
        r = step.execute(ctx, {
            "name": "base",
            "expect_changes": 0,
            "ignore_keys": ["tmp"],
            "track_keys": ["s4.处理时间_us", "s6.*"],
        })
        self.assertTrue(r.passed)
        self.assertEqual(r.actual, 0)
        self.assertEqual(r.metrics["tracked_diff_count"], 2)
        self.assertEqual(r.metrics["ignored_diff_count"], 1)
        self.assertEqual(r.meta["tracked_changes"][0]["key"], "s4.处理时间_us")
        # 真实配置变化仍应判失败
        ctx_dirty = SimpleNamespace(
            snapshots={"base": {"cfg": "A", "s4.处理时间_us": "100"}},
            get_resource=lambda _: _FakeRes({"cfg": "B", "s4.处理时间_us": "120"}),
        )
        r2 = step.execute(ctx_dirty, {"name": "base", "expect_changes": 0, "track_keys": ["s4.处理时间_us"]})
        self.assertFalse(r2.passed)
        self.assertEqual(r2.actual, 1)

    def test_shell_result_contract_and_builtin_vars(self) -> None:
        import json, sys, tempfile
        from pathlib import Path
        from scptest.core import GenericEngine, get_default_registry

        eng = GenericEngine(get_default_registry())
        with tempfile.TemporaryDirectory() as td:
            # 1) exit_code=0 但 cases[] 有失败项 -> Flow 必须判红，且展开子步骤！
            sc_fail = Path(td) / "sub_fail.py"
            sc_fail.write_text(
                "import json, os\n"
                "rf = os.environ['SCPTEST_RESULT_FILE']\n"
                "json.dump({'passed': True, 'summary': '1/2 ok', 'cases': ["
                "{'id': 'c1', 'label': '正常项', 'passed': True, 'actual': 'OK'},"
                "{'id': 'c2', 'label': '失败项', 'passed': False, 'actual': 'NR', 'expected': '01,'}"
                "], 'metrics': {'ok_rate': 50.0}}, open(rf, 'w', encoding='utf-8'), ensure_ascii=False)\n"
                "print('中文输出OK')\n",
                encoding="utf-8",
            )
            res = eng.run(
                {
                    "id": "p0_shell_fail",
                    "project_id": "demo",
                    "steps": [{
                        "id": "s1",
                        "action": "shell.exec",
                        "params": {
                            "command": '"{{python_exe}}" "' + str(sc_fail) + '"',
                            "result_file": "auto",
                            "require_cases": True,
                        },
                    }],
                },
                root_dir=Path(td),
            )
            self.assertFalse(res["summary"]["overall_passed"])
            node_ids = [s["node_id"] for s in res["steps"]]
            self.assertEqual(node_ids, ["s1", "s1.c1", "s1.c2"])
            self.assertTrue(res["steps"][1]["passed"])
            self.assertFalse(res["steps"][2]["passed"])
            self.assertIn("期望", res["steps"][2]["error"])

            # 2) require_cases=True 时 cases=[] 必须判失败（防空跑误判）
            sc_empty = Path(td) / "sub_empty.py"
            sc_empty.write_text(
                "import json, os\n"
                "json.dump({'passed': True, 'cases': []}, open(os.environ['SCPTEST_RESULT_FILE'], 'w'))\n",
                encoding="utf-8",
            )
            res_empty = eng.run(
                {
                    "id": "p0_shell_empty",
                    "steps": [{
                        "id": "s1",
                        "action": "shell.exec",
                        "params": {"command": f'"{sys.executable}" "{sc_empty}"', "result_file": "auto"},
                    }],
                },
                root_dir=Path(td),
            )
            self.assertFalse(res_empty["summary"]["overall_passed"])
            self.assertIn("为空", res_empty["steps"][0]["error"])

            # 3) Built-in runtime vars + missing result_file fails
            res_miss = eng.run(
                {
                    "id": "p0_shell_miss",
                    "project_id": "proj_x",
                    "steps": [
                        {"id": "v1", "action": "control.set_var", "params": {"name": "pd", "value": "{{project_dir}}"}},
                        {"id": "s1", "action": "shell.exec", "params": {"command": f'"{sys.executable}" -c "pass"', "result_file": "auto"}},
                    ],
                },
                root_dir=Path(td),
            )
            self.assertTrue(str(res_miss["steps"][0]["actual"]).endswith("proj_x"))
            self.assertFalse(res_miss["summary"]["overall_passed"])
            self.assertIn("未生成", res_miss["steps"][1]["error"])

    def test_control_restore_snapshot_and_desktop_registry(self) -> None:
        from scptest.core import ResourcePlugin, get_default_registry
        from scptest.plugins.desktop import DesktopResource

        # DesktopResource 必须以类注册且可实例化
        inst = get_default_registry().create_resource("desktop")
        self.assertIsInstance(inst, DesktopResource)

        # restore_snapshot 钩子验证
        state = {"a": "1", "b": "2"}

        class _RestorableRes(ResourcePlugin):
            resource_type = "mock_restorable"

            def connect(self, config):
                pass

            def disconnect(self):
                pass

            def snapshot(self):
                return dict(state)

            def restore(self, snap):
                changed = 0
                for k, v in snap.items():
                    if state.get(k) != v:
                        state[k] = v
                        changed += 1
                return {"restored": changed, "failed": [], "skipped": []}

        class _MutateStep(StepPlugin):
            action = "mock.mutate_state"
            required_resource = "mock_restorable"

            def execute(self, ctx, params):
                state["a"] = "999"
                return StepResult(ok=True, passed=True, actual="mutated")

        self.reg.register_resource(_RestorableRes)
        self.reg.register_step(_MutateStep())
        res = self.engine.run(
            {
                "id": "p0_restore_snap",
                "resources": {"default": {"type": "mock_restorable"}},
                "steps": [
                    {"id": "s1", "action": "control.snapshot", "params": {"name": "base"}},
                    {"id": "s2", "action": "mock.mutate_state"},
                ],
                "teardown": [
                    {"id": "td", "action": "control.restore_snapshot", "params": {"name": "base"}},
                ],
            }
        )
        self.assertTrue(res["summary"]["overall_passed"])
        self.assertEqual(state["a"], "1")
        self.assertIn("已回滚 1 项", res["steps"][-1]["actual"])

    def test_max_loops_override_supported(self) -> None:
        res = self.engine.run(
            {
                "id": "p0_max_loops",
                "max_steps": 600,
                "max_loops": 250,
                "nodes": [
                    {"id": "lp", "action": "control.loop", "params": {"count": 210, "var": "i"}},
                    {"id": "noop", "action": "control.set_var", "params": {"name": "last_i", "value": "{{i}}"}},
                ],
                "edges": [{"from": "lp", "to": "noop", "port": "body"}],
            }
        )
        self.assertTrue(res["summary"]["overall_passed"])
        self.assertEqual(sum(1 for s in res["steps"] if s["node_id"] == "noop"), 210)

    def test_desktop_visual_helpers_and_steps(self) -> None:
        from scptest.core import get_default_registry
        from scptest.plugins.desktop import _color_match_ratio, _draw_rect_rgb, _region_diff_ratio

        reg = get_default_registry()
        for act in (
            "desktop.snapshot_region",
            "desktop.assert_region_changed",
            "desktop.assert_region_color",
            "desktop.wait_region_stable",
        ):
            self.assertTrue(reg.has_step(act), f"missing {act}")

        # 10x10 图片：前 20 像素纯红，其余纯灰
        gray = bytes([120, 120, 120]) * 80
        red = bytes([220, 30, 30]) * 20
        img_a = red + gray
        img_b = bytes([120, 120, 120]) * 100
        self.assertAlmostEqual(_color_match_ratio(img_a, "red"), 0.2, places=3)
        self.assertAlmostEqual(_color_match_ratio(img_a, "green"), 0.0, places=3)
        self.assertAlmostEqual(_color_match_ratio(img_a, "#DC1E1E", tol=5), 0.2, places=3)
        self.assertAlmostEqual(_region_diff_ratio(img_a, img_b, pixel_tol=18), 0.2, places=3)
        self.assertAlmostEqual(_region_diff_ratio(img_b, img_b, pixel_tol=18), 0.0, places=3)
        # ROI 矩形标记框绘制验证
        boxed = _draw_rect_rgb(img_b, 10, 10, 1, 1, 6, 6, (239, 68, 68), thickness=1)
        self.assertEqual(tuple(boxed[(1 * 10 + 1) * 3 : (1 * 10 + 1) * 3 + 3]), (239, 68, 68))
        self.assertEqual(tuple(boxed[(3 * 10 + 3) * 3 : (3 * 10 + 3) * 3 + 3]), (120, 120, 120))

    def test_desktop_diff_stats_png_utf16_and_wait_stable(self) -> None:
        import struct as _struct
        import zlib as _zlib
        from unittest.mock import patch
        from scptest.core import RunContext
        from scptest.plugins import desktop as dmod
        from scptest.plugins.desktop import (
            DesktopAssertRegionChangedStep,
            DesktopWaitRegionStableStep,
            _encode_rgb_png,
            _region_diff_stats,
            _utf16_units,
        )

        w, h = 8, 4
        base = bytes([10, 20, 30]) * (w * h)
        ratio, bbox = _region_diff_stats(base, bytes(base), w, h)
        self.assertEqual(ratio, 0.0)
        self.assertIsNone(bbox)

        changed = bytearray(base)
        for x in (2, 3, 4):
            idx = (1 * w + x) * 3
            changed[idx] = 200
        changed_b = bytes(changed)
        ratio, bbox = _region_diff_stats(base, changed_b, w, h, pixel_tol=18)
        self.assertAlmostEqual(ratio, 3 / (w * h), places=6)
        self.assertEqual(bbox, (2, 1, 3, 1))

        tiny = bytearray(base)
        tiny[0] = 10 + 5
        ratio_tiny, bbox_tiny = _region_diff_stats(base, bytes(tiny), w, h, pixel_tol=18)
        self.assertEqual(ratio_tiny, 0.0)
        self.assertIsNone(bbox_tiny)
        with self.assertRaises(ValueError):
            _region_diff_stats(base, base[: w * 3], w, h)

        # PNG 编码可被标准 zlib 解码且像素一致
        png = _encode_rgb_png(w, h, changed_b)
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(png[12:16], b"IHDR")
        pos = 8
        idat = b""
        while pos < len(png):
            length = _struct.unpack(">I", png[pos : pos + 4])[0]
            tag = png[pos + 4 : pos + 8]
            data = png[pos + 8 : pos + 8 + length]
            if tag == b"IDAT":
                idat += data
            pos += 12 + length
        raw = _zlib.decompress(idat)
        self.assertEqual(len(raw), h * (w * 3 + 1))
        for y in range(h):
            row = raw[y * (w * 3 + 1) : (y + 1) * (w * 3 + 1)]
            self.assertEqual(row[0], 0)
            self.assertEqual(row[1:], changed_b[y * w * 3 : (y + 1) * w * 3])

        self.assertEqual(_utf16_units("A中😀"), [0x41, 0x4E2D, 0xD83D, 0xDE00])

        # assert_region_changed：变化边界框进入 meta；尺寸变化明确失败而非异常
        ctx = RunContext(run_id="t_desktop_diff")
        ctx.snapshots["base"] = {"width": w, "height": h, "rgb": base, "rect": (0, 0, w, h)}
        with patch.object(dmod, "capture_region_rgb", return_value=(w, h, changed_b)):
            res_ok = DesktopAssertRegionChangedStep().execute(
                ctx, {"name": "base", "expect_changed": True, "min_diff_ratio": 0.01, "annotate_window": False}
            )
        self.assertTrue(res_ok.passed)
        self.assertEqual(res_ok.meta["changed_bbox"], [2, 1, 3, 1])
        with patch.object(dmod, "capture_region_rgb", return_value=(w + 1, h, bytes((w + 1) * h * 3))):
            res_sz = DesktopAssertRegionChangedStep().execute(ctx, {"name": "base", "annotate_window": False})
        self.assertFalse(res_sz.passed)
        self.assertIn("尺寸变化", res_sz.error)

        # wait_region_stable：初始帧 + 1 次变化帧 + 1 次稳定帧
        frames = iter([base, changed_b, changed_b, changed_b])

        def _fake_capture(*_a, **_k):
            try:
                return (w, h, next(frames))
            except StopIteration:
                return (w, h, changed_b)

        with patch.object(dmod, "capture_region_rgb", side_effect=_fake_capture):
            res_wait = DesktopWaitRegionStableStep().execute(RunContext(run_id="t_wait1"), {
                "x": 0, "y": 0, "width": w, "height": h,
                "max_diff_ratio": 0.01, "interval_ms": 50, "timeout_s": 1.0,
            })
        self.assertTrue(res_wait.passed)
        self.assertEqual(res_wait.metrics["polls"], 2)

        # stable_frames=3：连续 3 次稳定才通过
        seq = iter([base, base, changed_b, base, base, base, base])

        def _fake_capture2(*_a, **_k):
            try:
                return (w, h, next(seq))
            except StopIteration:
                return (w, h, base)

        with patch.object(dmod, "capture_region_rgb", side_effect=_fake_capture2):
            res_wait2 = DesktopWaitRegionStableStep().execute(RunContext(run_id="t_wait2"), {
                "x": 0, "y": 0, "width": w, "height": h,
                "max_diff_ratio": 0.01, "interval_ms": 50, "timeout_s": 1.5,
                "stable_frames": 3,
            })
        self.assertTrue(res_wait2.passed)
        self.assertEqual(res_wait2.metrics["polls"], 6)

    def test_modbus_standard_fc04_fc06_fc16_codec(self) -> None:
        from scptest.plugins.net import decode_modbus_response, encode_modbus_request

        self.assertEqual(encode_modbus_request(4, address=0x10, quantity=2), bytes.fromhex("0400100002"))
        self.assertEqual(encode_modbus_request(6, address=0x20, value=0x1234), bytes.fromhex("0600201234"))
        self.assertEqual(
            encode_modbus_request(16, address=0x30, registers=[0x1234, 0xABCD]),
            bytes.fromhex("1000300002041234abcd"),
        )
        with self.assertRaises(ValueError):
            encode_modbus_request(16, address=0x30, quantity=2, registers=[1])

        fc04 = bytes.fromhex("0007000000070104041234abcd")
        parsed = decode_modbus_response(fc04, transaction_id=7, unit_id=1, request_fc=4)
        self.assertTrue(parsed["valid"], parsed)
        self.assertEqual(parsed["registers"], [0x1234, 0xABCD])

        fc06 = bytes.fromhex("000800000006010600201234")
        parsed = decode_modbus_response(fc06, transaction_id=8, unit_id=1, request_fc=6)
        self.assertTrue(parsed["valid"], parsed)
        self.assertEqual(parsed["registers"], [0x1234])

        fc16 = bytes.fromhex("000900000006011000300002")
        parsed = decode_modbus_response(fc16, transaction_id=9, unit_id=1, request_fc=16)
        self.assertTrue(parsed["valid"], parsed)
        self.assertEqual(parsed["registers"], [0x30, 2])

        wrong_tid = decode_modbus_response(fc04, transaction_id=99, unit_id=1, request_fc=4)
        self.assertFalse(wrong_tid["valid"])
        self.assertTrue(any("transaction_id" in err for err in wrong_tid["errors"]))
        exception = bytes.fromhex("000a00000003018402")
        parsed = decode_modbus_response(exception, transaction_id=10, unit_id=1, request_fc=4)
        self.assertTrue(parsed["valid"], parsed)
        self.assertEqual(parsed["exception"], 2)

    def test_modbus_step_handles_fragmented_standard_fc16_response(self) -> None:
        import socket, threading
        from scptest.core import GenericEngine, get_default_registry

        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        port = srv.getsockname()[1]
        srv.listen(1)
        observed: list[bytes] = []

        def _server() -> None:
            conn, _ = srv.accept()
            try:
                data = conn.recv(1024)
                observed.append(data)
                response = bytes.fromhex("000100000006011000000001")
                conn.sendall(response[:4])
                time.sleep(0.01)
                conn.sendall(response[4:])
            finally:
                conn.close()
                srv.close()

        th = threading.Thread(target=_server, daemon=True)
        th.start()
        res = GenericEngine(get_default_registry()).run({
            "id": "modbus_fc16_fragmented",
            "steps": [{
                "id": "m1",
                "action": "net.modbus_exchange",
                "params": {
                    "host": "127.0.0.1",
                    "port": port,
                    "unit_id": 1,
                    "fc": 16,
                    "address": 0,
                    "quantity": 1,
                    "registers": [0],
                    "expect_fc": 16,
                    "wait_s": 1.0,
                },
            }],
        })
        th.join(timeout=2)
        self.assertTrue(res["summary"]["overall_passed"], res)
        self.assertEqual(observed[0], bytes.fromhex("000100000009011000000001020000"))

    def test_net_plugin_and_control_aggregation_and_html_tree(self) -> None:
        import socket, tempfile, threading
        from pathlib import Path
        from scptest.core import GenericEngine, LocalFileStorage, get_default_registry
        from scptest.plugins.reporters import HtmlReportListener

        reg = get_default_registry()
        for act in (
            "net.tcp_exchange",
            "net.udp_exchange",
            "net.modbus_exchange",
            "control.all_equal",
            "control.collect",
            "control.aggregate",
            "control.compare_ledgers",
        ):
            self.assertTrue(reg.has_step(act), f"missing {act}")

        # 启动本机回显 TCP 服务验证 net.tcp_exchange
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        port = srv.getsockname()[1]
        srv.listen(1)

        def _echo():
            conn, _ = srv.accept()
            data = conn.recv(1024)
            conn.sendall(b"OK:" + data + b"\r")
            conn.close()
            srv.close()

        th = threading.Thread(target=_echo, daemon=True)
        th.start()

        with tempfile.TemporaryDirectory() as td:
            st = LocalFileStorage(Path(td))
            lis = HtmlReportListener(storage=st, project_id="demo")
            eng = GenericEngine(reg)
            res = eng.run(
                {
                    "id": "step123_smoke",
                    "project_id": "demo",
                    "steps": [
                        {
                            "id": "t1",
                            "action": "net.tcp_exchange",
                            "params": {
                                "host": "127.0.0.1",
                                "port": port,
                                "payload": "4849",
                                "format": "hex",
                                "expect_op": "eq",
                                "expected": "OK:HI",
                                "control_role": "positive",
                            },
                            "save_as": "rx",
                        },
                        {"id": "eq1", "action": "control.all_equal", "params": {"values": ["{{rx}}", "OK:HI"]}},
                        {"id": "c1", "action": "control.collect", "params": {"name": "lats", "value": 100}},
                        {"id": "c2", "action": "control.collect", "params": {"name": "lats", "value": 200}},
                        {"id": "ag1", "action": "control.aggregate", "params": {"name": "lats", "max_p95": 250, "min_count": 2}},
                        {
                            "id": "lg1",
                            "action": "control.compare_ledgers",
                            "params": {"ledgers": {"sent": {"actual": 1, "expected": 1}, "recv": {"actual": 1, "expected": 1}}},
                        },
                    ],
                },
                listeners=[lis],
                root_dir=Path(td),
            )
            th.join(timeout=2)
            self.assertTrue(res["summary"]["overall_passed"])
            self.assertEqual(res["summary"]["skipped"], 0)
            rep_html = Path(res["report_html"]).read_text(encoding="utf-8")
            self.assertIn("child-row", rep_html)
            self.assertIn("正对照 1", rep_html)
            self.assertIn("期望", rep_html)

    def test_flow_store_normalizes_steps_on_load_and_strips_on_save(self) -> None:
        from unittest.mock import patch
        import yaml
        from scptest import flow_store

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fdir = root / "projects" / "demo" / "flows"
            fdir.mkdir(parents=True, exist_ok=True)
            raw_yaml = {
                "id": "lin_demo",
                "name": "线性测试流程",
                "steps": [
                    {"id": "s1", "action": "control.set_var", "label": "设变量", "params": {"name": "a", "value": "1"}, "save_as": "v1", "timeout_s": 5},
                    {"id": "s2", "action": "control.assert", "label": "校验", "params": {"actual": "{{a}}", "op": "eq", "expected": "1"}, "when": "True", "on_error": "continue"},
                ],
            }
            fpath = fdir / "lin_demo.yaml"
            fpath.write_text(yaml.safe_dump(raw_yaml, allow_unicode=True, sort_keys=False), encoding="utf-8")

            with patch.object(flow_store, "ROOT_DIR", root):
                loaded = flow_store.load_flow("lin_demo", project_id="demo")
                self.assertNotIn("steps", loaded)
                self.assertEqual(len(loaded["nodes"]), 2)
                self.assertEqual(len(loaded["edges"]), 1)
                self.assertEqual(loaded["edges"][0], {"from": "s1", "to": "s2", "port": "always"})
                self.assertEqual(loaded["nodes"][0]["save_as"], "v1")
                self.assertEqual(loaded["nodes"][0]["timeout_s"], 5)
                self.assertEqual(loaded["nodes"][1]["when"], "True")
                self.assertEqual(loaded["nodes"][1]["on_error"], "continue")

                # 磁盘原文件在仅读取时不被修改
                on_disk_before = yaml.safe_load(fpath.read_text(encoding="utf-8"))
                self.assertIn("steps", on_disk_before)

                # 编辑保存后写回标准 nodes + edges 并清理旧 steps
                loaded["nodes"][0]["label"] = "设变量(已改)"
                loaded["steps"] = [{"id": "stale", "action": "control.noop"}]
                flow_store.save_flow(loaded, project_id="demo")
                on_disk_after = yaml.safe_load(fpath.read_text(encoding="utf-8"))
                self.assertNotIn("steps", on_disk_after)
                self.assertEqual(on_disk_after["nodes"][0]["label"], "设变量(已改)")
                self.assertEqual(len(on_disk_after["edges"]), 1)

                # 直接保存无 nodes 的纯 steps 流程时仍保留 steps
                flow_store.save_flow({"id": "raw_steps", "steps": [{"id": "x1", "action": "control.noop"}]}, project_id="demo")
                raw_saved = yaml.safe_load((fdir / "raw_steps.yaml").read_text(encoding="utf-8"))
                self.assertIn("steps", raw_saved)

    def test_flow_store_list_ordering_by_category_order_and_flow_order(self) -> None:
        from unittest.mock import patch
        import yaml
        from scptest import flow_store
        from scptest.core import load_project, save_project

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pdir = root / "projects" / "ord"
            fdir = pdir / "flows"
            fdir.mkdir(parents=True, exist_ok=True)
            save_project(root, {"id": "ord", "name": "排序测试", "category_order": ["二类", "一类"]})
            # 确认 save_project 不传 category_order 时不会丢失既有排序
            save_project(root, {"id": "ord", "name": "排序测试2"})
            self.assertEqual(load_project(root, "ord")["category_order"], ["二类", "一类"])

            flows = [
                ("z_first.yaml", {"id": "z_first", "name": "Z流程", "category": "一类", "order": 1, "nodes": []}),
                ("a_second.yaml", {"id": "a_second", "name": "A流程", "category": "一类", "order": 2, "nodes": []}),
                ("scp_10.yaml", {"id": "scp_10", "name": "SCP-10", "category": "二类", "nodes": []}),
                ("scp_2.yaml", {"id": "scp_2", "name": "SCP-2", "category": "二类", "nodes": []}),
                ("f_custom.yaml", {"id": "f_custom", "name": "F自定义", "category": "未配置分类", "nodes": []}),
            ]
            for fname, data in flows:
                (fdir / fname).write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")

            with patch.object(flow_store, "ROOT_DIR", root):
                listed = flow_store.list_flows(project_id="ord")
                self.assertEqual(
                    [f["id"] for f in listed],
                    ["scp_2", "scp_10", "z_first", "a_second", "f_custom"],
                )
                self.assertEqual(listed[2]["order"], 1)

    def test_consistency_plugin_packs_category_word_boundary_and_status_cls(self) -> None:
        from scptest.core import PluginRegistry, classify_run_status, get_plugin_packs
        from scptest.flow_store import infer_category

        pack_map = {p["id"]: p for p in get_plugin_packs()}
        for pid in ("control", "reporters", "http", "scp", "shell", "net", "probe", "perf", "human", "manual", "desktop", "browser"):
            self.assertIn(pid, pack_map)
        self.assertIn("scp_ui.", pack_map["scp"]["step_prefixes"])
        self.assertIn("scp.", pack_map["scp"]["step_prefixes"])
        self.assertTrue(pack_map["control"]["locked"])
        self.assertTrue(pack_map["reporters"]["locked"])

        # 无 PACK_META 的第三方插件也应自动推导包元数据
        class _DummyStep(StepPlugin):
            action = "custom_xyz.ping"
            group = "自定义拓展"
            def execute(self, ctx, params):
                return StepResult(ok=True, passed=True, actual="ok")

        dyn_reg = PluginRegistry()
        dyn_reg._invoke_register("custom_xyz", lambda r: r.register_step(_DummyStep()), None)
        dyn_packs = {p["id"]: p for p in dyn_reg.list_packs()}
        self.assertIn("custom_xyz", dyn_packs)
        self.assertEqual(dyn_packs["custom_xyz"]["name"], "自定义拓展")
        self.assertEqual(dyn_packs["custom_xyz"]["step_prefixes"], ["custom_xyz."])

        # 未配置规则时核心不硬编码任何业务词，默认归入“其他”
        self.assertEqual(
            infer_category({}, fid="scp_08_full_param_fuzz", name="SCP-08 全量参数脏值扫射（Suite A）"),
            "其他",
        )
        rules = [
            {"category": "上位机 UI", "regex": r"(?<![a-z0-9])ui(?![a-z0-9])", "keywords": ["上位机"]},
            {"category": "边界与异常", "keywords": ["fuzz", "脏"]},
        ]
        # 配置规则后 "Suite A" 不应误命中 "ui"
        self.assertEqual(
            infer_category({}, fid="scp_08_full_param_fuzz", name="SCP-08 全量参数脏值扫射（Suite A）", rules=rules),
            "边界与异常",
        )
        self.assertEqual(
            infer_category({}, fid="scp_31_ui_plugin_e2e", name="上位机 UI 测试", rules=rules),
            "上位机 UI",
        )

        # 统一状态分类
        self.assertEqual(classify_run_status({"overall_passed": True, "teardown_failed": False}), "pass")
        self.assertEqual(classify_run_status({"overall_passed": True, "teardown_failed": True}), "fail")
        self.assertEqual(classify_run_status({"overall_passed": False, "status": "cancelled"}), "warn")
        self.assertEqual(classify_run_status({"overall_passed": False, "status": "aborted"}), "warn")
        self.assertEqual(classify_run_status({"overall_passed": False, "status": "failed"}), "fail")

    def test_cli_exit_code_uses_unified_status(self) -> None:
        from scptest.cli import _exit_code

        self.assertEqual(_exit_code({"summary": {"overall_passed": True, "teardown_failed": False}}), 0)
        self.assertEqual(_exit_code({"summary": {"overall_passed": True, "teardown_failed": True}}), 1)
        self.assertEqual(_exit_code({"summary": {"overall_passed": False, "status": "cancelled"}}), 1)
        self.assertEqual(_exit_code({"summary": {"failed": 0}}), 0)
        self.assertEqual(_exit_code({"summary": {"failed": 2}}), 1)

    def test_flow_store_auto_order_increment_and_decrement(self) -> None:
        from unittest.mock import patch
        from scptest import flow_store

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with patch.object(flow_store, "ROOT_DIR", root):
                f1 = flow_store.save_flow({"id": "fa", "name": "A", "category": "测试"}, project_id="p1")
                f2 = flow_store.save_flow({"id": "fb", "name": "B", "category": "测试"}, project_id="p1")
                f3 = flow_store.save_flow({"id": "fc", "name": "C", "category": "测试"}, project_id="p1")
                self.assertEqual([f1["order"], f2["order"], f3["order"]], [1, 2, 3])

                # 编辑已有流程时不改变原 order
                f2_upd = flow_store.save_flow({"id": "fb", "name": "B2", "category": "测试"}, project_id="p1")
                self.assertEqual(f2_upd["order"], 2)

                # 删除第 2 个，后续第 3 个自动减 1 变成 2
                self.assertTrue(flow_store.delete_flow("fb", project_id="p1"))
                listed = flow_store.list_flows(project_id="p1")
                self.assertEqual([(x["id"], x["order"]) for x in listed], [("fa", 1), ("fc", 2)])

                # 再新建时自动加 1 变成 3
                f4 = flow_store.save_flow({"id": "fd", "name": "D", "category": "测试"}, project_id="p1")
                self.assertEqual(f4["order"], 3)

    def test_project_interface_crud_and_kind_detection(self) -> None:
        from scptest.core import (
            delete_project_interface,
            list_project_interfaces,
            load_project_interface,
            save_project_interface,
        )

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            saved = save_project_interface(
                root,
                "demo",
                "probe_demo",
                {
                    "title": "多协议探测集",
                    "kind": "probe",
                    "protocol": "http",
                    "env": "env_a",
                    "items": [
                        {"alias": "health", "category": "系统", "component": "GET", "attr": "/health", "type": "http", "default": "200"}
                    ],
                },
            )
            self.assertEqual(saved["kind"], "probe")
            self.assertEqual(saved["protocol"], "http")
            self.assertEqual(saved["env"], "env_a")
            self.assertEqual(len(saved["items"]), 1)

            listed = list_project_interfaces(root, "demo")
            self.assertEqual(len(listed), 1)
            self.assertEqual(listed[0]["kind"], "probe")
            self.assertEqual(listed[0]["env"], "env_a")

            updated = save_project_interface(
                root,
                "demo",
                "probe_demo",
                {"env": "", "items": [{"alias": "health", "category": "健康检查", "component": "GET", "attr": "/health", "type": "http", "default": "200"}]},
            )
            self.assertEqual(updated["env"], "")
            self.assertEqual(updated["items"][0]["category"], "健康检查")
            self.assertEqual(load_project_interface(root, "demo", "probe_demo")["kind"], "probe")
            self.assertTrue(delete_project_interface(root, "demo", "probe_demo"))
            self.assertEqual(list_project_interfaces(root, "demo"), [])


if __name__ == "__main__":
    unittest.main()
