# -*- coding: utf-8 -*-
"""SCP 上位机专用插件 (scp_ui) 单元测试。"""
from __future__ import annotations

import datetime
import tempfile
import unittest
from pathlib import Path

from scptest.core.context import CancelToken, RunContext
from scptest.core.engine import GenericEngine
from scptest.core.registry import PluginRegistry
from scptest.plugins.scp_ui.layout_map import MS1000_CONTROLS, load_ui_controls
from scptest.plugins.scp_ui.log_watcher import MgLogWatcher
from scptest.plugins.scp_ui.steps import (
    ScpUiAssertLogStep,
    ScpUiCheckAnomaliesStep,
    ScpUiResource,
)


class TestScpUiPlugin(unittest.TestCase):
    def test_registry_discovers_scp_ui_without_errors(self) -> None:
        reg = PluginRegistry()
        reg.discover_package("scptest.plugins")
        self.assertEqual(reg.list_load_errors(), [])
        self.assertTrue(reg.has_resource("scp_ui"))
        expected_steps = {
            "scp_ui.launch",
            "scp_ui.close",
            "scp_ui.switch_tab",
            "scp_ui.refresh_devices",
            "scp_ui.connect_device",
            "scp_ui.disconnect_device",
            "scp_ui.click_control",
            "scp_ui.set_field",
            "scp_ui.toolbar_action",
            "scp_ui.assert_log",
            "scp_ui.check_anomalies",
            "scp_ui.get_ui_snapshot",
        }
        registered = {s["action"] for s in reg.list_steps()}
        self.assertTrue(expected_steps.issubset(registered))

    def test_load_real_ui_controls_if_present(self) -> None:
        ui_dir = Path(r"D:\vision_work\测试\MGManger\MGManger\bin\x64\UI\default")
        ms1000 = ui_dir / "MS1000.ui"
        if not ms1000.is_file():
            self.skipTest("MGManger 源码目录不存在")
        items = load_ui_controls(ms1000)
        by_name = {i["object_name"]: i for i in items}
        self.assertEqual(by_name["pushButton"]["whatsThis"], MS1000_CONTROLS["trigger"]["attr"])
        self.assertEqual(by_name["pushButton_4"]["whatsThis"], MS1000_CONTROLS["save"]["attr"])
        self.assertEqual(by_name["lineEdit"]["whatsThis"], MS1000_CONTROLS["exposure"]["attr"])
        self.assertIn("popup", by_name["pushButton_5"]["statusTip"])

    def test_log_watcher_gbk_bookmark_geom_and_anomalies(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            today = datetime.datetime.now().strftime("%Y%m%d")
            main_log = log_dir / f"{today}.log"
            link_log = log_dir / "qt5_link_button_debug.log"

            main_log.write_bytes("2026-12-25 09:00:00.001 初始化完成！\r\n".encode("gbk"))
            link_log.write_bytes(
                "2026-12-25 09:00:01.000 slot_RefreshDevItemStatus afterShow visible=0 hidden=1 geom=1,2,3,4 text=连接设备\r\n".encode("gbk")
            )

            watcher = MgLogWatcher(log_dir)
            bm = watcher.mark()

            with main_log.open("ab") as f:
                f.write(
                    (
                        "2026-12-25 09:00:02.000 [SCP-CONNECT] 控制通道请求/响应验证通过\r\n"
                        "2026-12-25 09:00:03.000 不能识别的上送消息号(4)\r\n"
                        "2026-12-25 09:00:03.005 [SCP-DIAG] unexpected non-ACK code=0x0001\r\n"
                    ).encode("gbk")
                )
            with link_log.open("ab") as f:
                f.write(
                    "2026-12-25 09:00:02.100 slot_RefreshDevItemStatus afterShow visible=1 hidden=0 geom=281,275,108,36 text=连接设备\r\n".encode("gbk")
                )

            geom = watcher.parse_last_link_button(bm["link_button"])
            self.assertIsNotNone(geom)
            self.assertEqual((geom["cx"], geom["cy"], geom["text"]), (335, 293, "连接设备"))

            anomalies = watcher.scan_anomalies(bm)
            codes = {a["code"] for a in anomalies}
            self.assertIn("unexpected_msg_code", codes)
            self.assertIn("scp_diag_non_ack", codes)
            # ignore_codes 生效
            filtered = watcher.scan_anomalies(bm, ignore_codes=["unexpected_msg_code", "scp_diag_non_ack"])
            self.assertEqual(filtered, [])

            # Steps 测试
            res = ScpUiResource()
            res.log_watcher = watcher
            res.base_bookmarks = bm
            ctx = RunContext(run_id="t1", resources={"default": res}, cancel_token=CancelToken())

            ok_step = ScpUiAssertLogStep().execute(
                ctx, {"channel": "main", "contains": r"控制通道请求/响应验证通过", "timeout_s": 0.2}
            )
            self.assertTrue(ok_step.passed)

            bad_step = ScpUiCheckAnomaliesStep().execute(ctx, {})
            self.assertFalse(bad_step.passed)
            self.assertEqual(len(bad_step.attachments), 1)

    def test_scp_31_flow_validates_cleanly(self) -> None:
        import yaml

        reg = PluginRegistry()
        reg.discover_package("scptest.plugins")
        flow_path = Path(r"D:\vision_work\测试\scptest\projects\scp_reader\flows\scp_31_ui_plugin_e2e.yaml")
        plan = yaml.safe_load(flow_path.read_text(encoding="utf-8"))
        engine = GenericEngine(reg)
        res = engine.validate_plan(plan)
        errors = res.get("errors", []) if isinstance(res, dict) else list(res)
        self.assertEqual(errors, [], f"Flow 校验存在错误: {errors}")


if __name__ == "__main__":
    unittest.main()
