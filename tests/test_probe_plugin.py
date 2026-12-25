# -*- coding: utf-8 -*-
"""通用多协议接口探测插件单元测试（HTTP / TCP / UDP / Modbus TCP / 端口扫描 / 接口库导出）。"""
from __future__ import annotations

import http.server
import json
import socket
import struct
import tempfile
import threading
import unittest
from pathlib import Path

from scptest.core import CancelToken, RunContext, get_default_registry
from scptest.plugins.probe import (
    ProbeEndpointStep,
    ProbePortScanStep,
    ProbeScanExportStep,
    ProbeUpdateInterfaceStep,
)


def _free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _MiniHttpHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/health":
            body = b'{"status":"ok"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return


class TestProbePlugin(unittest.TestCase):
    def _ctx(self) -> RunContext:
        return RunContext(run_id="r_probe")

    def test_registry_discovers_probe_steps(self) -> None:
        reg = get_default_registry()
        for act in ("probe.endpoint", "probe.port_scan", "probe.scan_export", "probe.update_interface"):
            self.assertTrue(reg.has_step(act), f"missing {act}")

    def test_http_probe_endpoint_pass_and_status_mismatch(self) -> None:
        srv = http.server.HTTPServer(("127.0.0.1", 0), _MiniHttpHandler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            step = ProbeEndpointStep()
            ok_res = step.execute(self._ctx(), {
                "protocol": "http",
                "host": "127.0.0.1",
                "port": port,
                "path": "/health",
                "expect_status": 200,
                "expect_op": "contains",
                "expected": "ok",
            })
            self.assertTrue(ok_res.ok)
            self.assertTrue(ok_res.passed)

            bad_res = step.execute(self._ctx(), {
                "protocol": "http",
                "host": "127.0.0.1",
                "port": port,
                "path": "/missing",
                "expect_status": 200,
            })
            self.assertTrue(bad_res.ok)
            self.assertFalse(bad_res.passed)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_tcp_udp_and_modbus_probes(self) -> None:
        # TCP echo server
        tcp_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        tcp_srv.bind(("127.0.0.1", 0))
        tcp_port = tcp_srv.getsockname()[1]
        tcp_srv.listen(2)

        def _serve_tcp() -> None:
            for _ in range(2):
                try:
                    conn, _ = tcp_srv.accept()
                except OSError:
                    return
                with conn:
                    data = conn.recv(1024)
                    conn.sendall(b"ECHO:" + data)

        # UDP echo server
        udp_srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        udp_srv.bind(("127.0.0.1", 0))
        udp_port = udp_srv.getsockname()[1]

        def _serve_udp() -> None:
            data, addr = udp_srv.recvfrom(1024)
            udp_srv.sendto(b"UDP:" + data, addr)

        # Mock Modbus TCP server (FC03)
        mb_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        mb_srv.bind(("127.0.0.1", 0))
        mb_port = mb_srv.getsockname()[1]
        mb_srv.listen(1)

        def _serve_mb() -> None:
            conn, _ = mb_srv.accept()
            with conn:
                req = conn.recv(256)
                tx_id, proto_id, _ln, uid, fc = struct.unpack(">HHHBB", req[:8])
                pdu = struct.pack(">BBH", fc, 2, 0x1234)
                conn.sendall(struct.pack(">HHHB", tx_id, proto_id, len(pdu) + 1, uid) + pdu)

        threads = [
            threading.Thread(target=_serve_tcp, daemon=True),
            threading.Thread(target=_serve_udp, daemon=True),
            threading.Thread(target=_serve_mb, daemon=True),
        ]
        for t in threads:
            t.start()
        try:
            step = ProbeEndpointStep()
            r_tcp = step.execute(self._ctx(), {
                "protocol": "tcp", "host": "127.0.0.1", "port": tcp_port,
                "payload": "HI", "expect_op": "eq", "expected": "ECHO:HI",
            })
            self.assertTrue(r_tcp.passed)

            r_udp = step.execute(self._ctx(), {
                "protocol": "udp", "host": "127.0.0.1", "port": udp_port,
                "payload": "PING", "expect_op": "eq", "expected": "UDP:PING",
            })
            self.assertTrue(r_udp.passed)

            r_mb = step.execute(self._ctx(), {
                "protocol": "modbus_tcp", "host": "127.0.0.1", "port": mb_port,
                "unit_id": 1, "function_code": 3, "address": 0, "quantity": 1,
                "expect_op": "contains", "expected": "1234",
            })
            self.assertTrue(r_mb.passed)

            # Port scan detects open tcp_port and rejects missing closed port
            closed_port = _free_tcp_port()
            scan = ProbePortScanStep()
            sr = scan.execute(self._ctx(), {
                "host": "127.0.0.1", "ports": f"{tcp_port},{closed_port}",
                "protocol": "tcp", "payload": "X", "timeout_s": 0.4,
                "expect_open_ports": [tcp_port],
            })
            self.assertTrue(sr.passed)
            self.assertIn(tcp_port, sr.output_var["open_ports"])
            self.assertNotIn(closed_port, sr.output_var["open_ports"])
        finally:
            tcp_srv.close()
            udp_srv.close()
            mb_srv.close()

    def test_scan_export_writes_interfaces_json_and_honors_cancel(self) -> None:
        srv = http.server.HTTPServer(("127.0.0.1", 0), _MiniHttpHandler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                out_file = Path(td) / "probe_out.json"
                step = ProbeScanExportStep()
                res = step.execute(self._ctx(), {
                    "base_url": f"http://127.0.0.1:{port}",
                    "paths": ["/health", "/missing"],
                    "output_path": str(out_file),
                    "save_name": "demo_probe",
                })
                self.assertTrue(res.ok)
                self.assertTrue(res.passed)
                self.assertTrue(out_file.is_file())
                data = json.loads(out_file.read_text(encoding="utf-8"))
                self.assertEqual(data["count"], 2)
                self.assertEqual(data["passed_count"], 1)
                self.assertEqual(data["items"][0]["type"], "http")

                # Cancel token immediately stops batch export
                ctx = self._ctx()
                ctx.cancel_token = CancelToken()
                ctx.cancel_token.cancel("stop")
                res_c = step.execute(ctx, {
                    "base_url": f"http://127.0.0.1:{port}",
                    "paths": ["/health"],
                })
                self.assertEqual(res_c.output_var["count"], 0)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_update_interface_batch_and_type_inference(self) -> None:
        from unittest.mock import patch
        from scptest.core import load_project_interface, save_project_interface

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            save_project_interface(
                root,
                "demo",
                "svc_ifs",
                {
                    "env": "staging",
                    "items": [
                        {"alias": "comp.timeout", "component": "comp", "attr": "timeout", "type": "", "default": ""},
                        {"alias": "comp.enabled", "component": "comp", "attr": "enabled", "type": "", "default": ""},
                    ],
                },
            )
            step = ProbeUpdateInterfaceStep()
            with patch("scptest.plugins.probe.default_root_dir", return_value=root):
                r = step.execute(self._ctx(), {
                    "project_id": "demo",
                    "interface_name": "svc_ifs",
                    "infer_type": True,
                    "updates": [
                        {"alias": "comp.timeout", "value": "1500", "category": "超时参数", "default": "1500"},
                        {"component": "comp", "attr": "enabled", "value": "true", "note": "开关"},
                        {"alias": "comp.extra", "component": "comp", "attr": "extra", "value": '{"a":1}', "category": "扩展"},
                    ],
                })
            self.assertTrue(r.ok)
            self.assertTrue(r.passed)
            self.assertEqual(r.output_var["updated"], 2)
            self.assertEqual(r.output_var["added"], 1)

            loaded = load_project_interface(root, "demo", "svc_ifs")
            by_alias = {x["alias"]: x for x in loaded["items"]}
            self.assertEqual(by_alias["comp.timeout"]["type"], "integer")
            self.assertEqual(by_alias["comp.timeout"]["category"], "超时参数")
            self.assertEqual(by_alias["comp.enabled"]["type"], "boolean")
            self.assertEqual(by_alias["comp.enabled"]["note"], "开关")
            self.assertEqual(by_alias["comp.extra"]["type"], "json")
            self.assertEqual(loaded["env"], "staging")


if __name__ == "__main__":
    unittest.main()
