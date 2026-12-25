# -*- coding: utf-8 -*-
"""End-to-end integration tests for emb_firmware_sim + th_gateway + testhub_plugin_embedded."""
from __future__ import annotations

import json
import socket
import subprocess
import threading
import time
import unittest
from pathlib import Path

from scptest.core.context import CancelToken, RunContext
from scptest.core.registry import PluginRegistry

PKG_ROOT = Path(__file__).resolve().parents[1]
SIM_EXE = PKG_ROOT / "build" / "Release" / "emb_firmware_sim.exe"
GW_EXE = PKG_ROOT / "build" / "Release" / "th_gateway.exe"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_ready_line(proc: subprocess.Popen[str], prefix: str, timeout_s: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_s
    assert proc.stdout is not None
    while time.monotonic() < deadline:
        line = proc.stdout.readline()
        if line and line.strip().startswith(prefix):
            return
        if proc.poll() is not None:
            raise RuntimeError(f"process exited early with code {proc.returncode}")
    raise TimeoutError(f"timed out waiting for {prefix}")


class EmbeddedStackE2ETest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not SIM_EXE.exists() or not GW_EXE.exists():
            raise unittest.SkipTest("C++ binaries not built yet")
        cls.sim_port = _free_port()
        cls.gw_port = _free_port()
        cls.token = "e2e-test-token"

        cls.sim_proc = subprocess.Popen(
            [str(SIM_EXE), "--host", "127.0.0.1", "--port", str(cls.sim_port), "--evt-ms", "500"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        _wait_ready_line(cls.sim_proc, "EMB_SIM_READY")

        cls.gw_proc = subprocess.Popen(
            [str(GW_EXE), "--host", "127.0.0.1", "--port", str(cls.gw_port), "--token", cls.token],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        _wait_ready_line(cls.gw_proc, "TH_GATEWAY_READY")

        cls.registry = PluginRegistry()
        cls.registry.discover_entry_points("scptest.plugins")

    @classmethod
    def tearDownClass(cls) -> None:
        for proc in (getattr(cls, "gw_proc", None), getattr(cls, "sim_proc", None)):
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()

    def _connect_resource(self, *, close_on_disc: bool = False):
        res = self.registry.create_resource("embedded")
        res.connect({
            "gateway_host": "127.0.0.1",
            "gateway_port": self.gw_port,
            "auth_token": self.token,
            "session_id": "bench_a",
            "host": "127.0.0.1",
            "port": self.sim_port,
            "timeout_ms": 2000,
            "close_session_on_disconnect": close_on_disc,
        })
        return res

    def test_plugin_metadata_and_no_errors(self) -> None:
        desc = self.registry.describe_all()
        self.assertEqual(desc["load_errors"], [])
        self.assertTrue(any(p["id"] == "embedded" for p in desc["packs"]))
        actions = {s["action"] for s in desc["steps"]}
        for expected in (
            "embedded.ping",
            "embedded.info",
            "embedded.get_param",
            "embedded.set_param",
            "embedded.save_params",
            "embedded.io_read",
            "embedded.io_write",
            "embedded.drain_logs",
            "embedded.reboot",
            "embedded.raw_request",
        ):
            self.assertIn(expected, actions)

    def test_auth_token_rejected(self) -> None:
        from testhub_plugin_embedded.client import EmbeddedGatewayClient, GatewayError

        bad = EmbeddedGatewayClient("127.0.0.1", self.gw_port, auth_token="wrong")
        bad.connect()
        try:
            with self.assertRaises(GatewayError) as cm:
                bad.call("gateway.health")
            self.assertEqual(cm.exception.code, "UNAUTHORIZED")
        finally:
            bad.close()

    def test_full_device_lifecycle_and_fail_closed(self) -> None:
        res = self._connect_resource()
        ctx = RunContext(run_id="e2e_1", resources={"default": res})
        try:
            ident = res.identity()
            self.assertEqual(ident.get("model"), "SIM-F103-BIN")
            self.assertEqual(ident.get("serial"), "SIM-0002")
            self.assertEqual(ident.get("proto_version"), 2)

            health = res.client.call("gateway.health")
            self.assertEqual(health.get("wire_format"), "binary")

            before = res.snapshot()
            self.assertIn("sys.sample_ms", before)
            self.assertEqual(before["sys.sample_ms"], 500)
            self.assertAlmostEqual(float(before["ctrl.gain"]), 1.0, places=3)

            r_gain_w = self.registry.get_step("embedded.set_param").execute(ctx, {"name": "ctrl.gain", "value": 2.375})
            self.assertTrue(r_gain_w.passed)
            r_gain_r = self.registry.get_step("embedded.get_param").execute(
                ctx, {"name": "ctrl.gain", "expect_op": "eq", "expected": 2.375}
            )
            self.assertTrue(r_gain_r.passed)

            r_ping = self.registry.get_step("embedded.ping").execute(ctx, {})
            self.assertTrue(r_ping.passed)
            self.assertIn("rtt_ms", r_ping.metrics)

            # Positive param write + readback
            r_set = self.registry.get_step("embedded.set_param").execute(ctx, {"name": "sys.sample_ms", "value": 300})
            self.assertTrue(r_set.passed)
            r_get = self.registry.get_step("embedded.get_param").execute(
                ctx, {"name": "sys.sample_ms", "expect_op": "eq", "expected": 300}
            )
            self.assertTrue(r_get.passed)

            # Fail-closed: wrong expectation must fail
            r_get_bad = self.registry.get_step("embedded.get_param").execute(
                ctx, {"name": "sys.sample_ms", "expect_op": "eq", "expected": 999}
            )
            self.assertFalse(r_get_bad.passed)

            # Fail-closed: out-of-range write rejected by firmware
            r_oor = self.registry.get_step("embedded.set_param").execute(ctx, {"name": "sys.sample_ms", "value": 1})
            self.assertFalse(r_oor.passed)

            # Negative test with expect_reject passes when firmware rejects readonly write
            r_ro = self.registry.get_step("embedded.set_param").execute(
                ctx, {"name": "sys.build_tag", "value": "tamper", "expect_reject": True}
            )
            self.assertTrue(r_ro.passed)

            # IO write & read
            r_io_w = self.registry.get_step("embedded.io_write").execute(ctx, {"name": "PWM0", "value": 80})
            self.assertTrue(r_io_w.passed)
            r_io_r = self.registry.get_step("embedded.io_read").execute(
                ctx, {"name": "PWM0", "expect_op": "eq", "expected": 80}
            )
            self.assertTrue(r_io_r.passed)

            # Save + change without save + reboot -> should restore saved value 300
            r_save = self.registry.get_step("embedded.save_params").execute(ctx, {})
            self.assertTrue(r_save.passed)
            self.assertTrue(
                self.registry.get_step("embedded.set_param").execute(ctx, {"name": "sys.sample_ms", "value": 777}).passed
            )
            self.assertTrue(self.registry.get_step("embedded.reboot").execute(ctx, {}).passed)
            r_after_rb = self.registry.get_step("embedded.get_param").execute(
                ctx, {"name": "sys.sample_ms", "expect_op": "eq", "expected": 300}
            )
            self.assertTrue(r_after_rb.passed)

            # Wait briefly for async heartbeat event and verify ring buffer drain
            time.sleep(0.6)
            r_logs = self.registry.get_step("embedded.drain_logs").execute(ctx, {})
            self.assertTrue(r_logs.passed)
            self.assertGreater(len(r_logs.output_var["events"]), 0)

            # Restore snapshot
            restored = res.restore(before)
            self.assertGreaterEqual(restored["restored"], 5)
            self.assertEqual(restored["failed"], [])
            r_back = self.registry.get_step("embedded.get_param").execute(
                ctx, {"name": "sys.sample_ms", "expect_op": "eq", "expected": 500}
            )
            self.assertTrue(r_back.passed)

            # Raw echo command
            r_echo = self.registry.get_step("embedded.raw_request").execute(
                ctx, {"cmd": 0x0040, "payload": json.dumps({"hello": "gateway"})}
            )
            self.assertTrue(r_echo.passed)
            self.assertEqual(r_echo.output_var.get("hello"), "gateway")

            # Importer parses live firmware SYS_SCHEMA
            schema_resp = res.request("device.schema")["response"]
            raw_schema = json.dumps(schema_resp, ensure_ascii=False).encode("utf-8")
            imp = self.registry.detect_importer("device.emb.json", raw_schema)
            self.assertIsNotNone(imp)
            assert imp is not None
            items = imp.parse("device.emb.json", raw_schema)
            self.assertTrue(any(it["alias"] == "sys.sample_ms" for it in items))
            self.assertTrue(any(it["alias"] == "io.PWM0" for it in items))

            # Cancel token respected
            tok = CancelToken()
            tok.cancel("test cancel")
            ctx_cancel = RunContext(run_id="e2e_cancel", resources={"default": res}, cancel_token=tok)
            r_cancel = self.registry.get_step("embedded.ping").execute(ctx_cancel, {})
            self.assertFalse(r_cancel.passed)
        finally:
            res.disconnect()

    def test_multi_client_concurrent_multiplexing(self) -> None:
        r1 = self._connect_resource()
        r2 = self._connect_resource()
        errors: list[Exception] = []

        def _worker(res, tag: str) -> None:
            ctx = RunContext(run_id=tag, resources={"default": res})
            step = self.registry.get_step("embedded.ping")
            for _ in range(15):
                out = step.execute(ctx, {})
                if not out.passed:
                    errors.append(AssertionError(f"{tag} failed: {out.error}"))
                    return

        try:
            t1 = threading.Thread(target=_worker, args=(r1, "c1"))
            t2 = threading.Thread(target=_worker, args=(r2, "c2"))
            t1.start()
            t2.start()
            t1.join(timeout=5)
            t2.join(timeout=5)
            self.assertEqual(errors, [])
        finally:
            r1.disconnect()
            r2.disconnect()


if __name__ == "__main__":
    unittest.main()
