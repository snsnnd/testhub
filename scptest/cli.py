# -*- coding: utf-8 -*-
"""
scptest 标准 CLI — 面向测试人员、CI 与 AI Agent 的统一确定性入口

统一退出码：
  0 = 全部通过 (PASS)
  1 = 存在测试失败或 KPI 回归 (FAIL / REGRESSION)
  2 = 环境错误 / 设备离线 / 参数错误 (ERROR)

所有执行命令均支持：
  --json               输出稳定 JSON（含 repro_dir / report_html / summary）
  --mock               使用内置模拟 MS1000 设备（无需真机即可跑通）
  --mock-bug <name>    模拟故障：qr_reset | led_stuck | mem_leak | zm_regress（可重复）
"""
from __future__ import annotations

import argparse
import json
import shlex
import sys
import webbrowser
from pathlib import Path
from typing import Any

from . import flow_engine, flow_store, if_config, if_runner, interfaces, profiles
from .mock_device import temporary_mock
from .protocol import ROOT_DIR, SCPClient
from .repro import RUNS_DIR
from .runners import (
    flow_runner,
    fuzz_runner,
    kpi_runner,
    matrix_runner,
    params_check,
    persist_runner,
    profile_exec,
    stress_runner,
)


def _emit(payload: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        st = "PASS" if payload.get("exit_code") == 0 else ("FAIL" if payload.get("exit_code") == 1 else "ERROR")
        print(f"[{st}] {payload.get('command_name', '')}")
        if "summary" in payload:
            print("  summary:", json.dumps(payload["summary"], ensure_ascii=False))
        if payload.get("repro_dir"):
            print(f"  repro_dir:   {payload['repro_dir']}")
        if payload.get("report_html"):
            print(f"  report_html: {payload['report_html']}")
        if payload.get("error"):
            print(f"  error:       {payload['error']}")


def _add_conn_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--ip", default="192.168.124.88", help="设备 IP（真机默认 192.168.124.88）")
    p.add_argument("--port", type=int, default=18066, help="TCP 控制端口")
    p.add_argument("--source-ip", default="", help="可选：绑定本机网卡 IP（双网卡同网段时指定有线口）")
    p.add_argument("--mock", action="store_true", help="使用内置模拟 MS1000 设备")
    p.add_argument("--mock-bug", action="append", default=[], help="注入模拟故障: qr_reset/led_stuck/mem_leak/zm_regress")
    p.add_argument("--tag", default="", help="本次运行标签")
    p.add_argument("--json", action="store_true", dest="as_json", help="输出标准 JSON（供 Agent/CI 解析）")


def _with_client(args: argparse.Namespace, fn):
    if args.mock:
        with temporary_mock(bugs=set(args.mock_bug)) as (host, port, _st):
            with SCPClient(host, port, timeout=4.0) as client:
                return fn(client, True)
    else:
        with SCPClient(args.ip, args.port, timeout=4.0, source_ip=args.source_ip) as client:
            return fn(client, False)


def _cmdline() -> str:
    return "scptest " + " ".join(shlex.quote(a) for a in sys.argv[1:])


def _exit_code_from_result(res: dict[str, Any]) -> int:
    s = res.get("summary", {})
    if "overall_passed" in s:
        return 0 if s["overall_passed"] else 1
    return 0 if s.get("failed", 0) == 0 else 1


def main() -> None:
    # 保证 Windows 控制台 UTF-8 输出稳定
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(prog="scptest", description="MS1000/SCP 确定性测试 CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    # probe
    p_probe = sub.add_parser("probe", help="探测设备在线状态与版本/设备号")
    _add_conn_args(p_probe)

    # image (grab live frame from real device via 0x000E sub_cmd=0x0130)
    p_img = sub.add_parser("image", help="从真机抓取当前帧 PNG 图像（0x000E sub_cmd=0x0130）")
    p_img.add_argument("--inspector", default="图像检测器-4", help="检测器组件名")
    p_img.add_argument("--out", default="frame.png", help="输出 PNG 路径")
    _add_conn_args(p_img)

    # 01 params
    p_params = sub.add_parser("params", help="01 接口与功能完整性（168项参数遍历）")
    p_params.add_argument("action", choices=["check"])
    _add_conn_args(p_params)

    # flow (unified YAML flow runner)
    p_flow = sub.add_parser("flow", help="流程测试（组合接口与动作的 YAML 编排）")
    p_flow.add_argument("action", choices=["run", "list"])
    p_flow.add_argument("file", nargs="?", default="", help="流程 ID 或 YAML 文件路径")
    _add_conn_args(p_flow)

    # 03 stress
    p_stress = sub.add_parser("stress", help="03 压力与极端工况（含 4 张时序数据图）")
    p_stress.add_argument("action", choices=["run"])
    p_stress.add_argument("--count", type=int, default=40, help="触发次数")
    p_stress.add_argument("--interval", type=int, default=20, help="触发间隔(ms)")
    p_stress.add_argument("--sample", default="CODE128:STRESS_FRAME", help="样本内容")
    _add_conn_args(p_stress)

    # 04 fuzz
    p_fuzz = sub.add_parser("fuzz", help="04 异常与脏数据测试")
    p_fuzz.add_argument("action", choices=["run"])
    p_fuzz.add_argument("file", nargs="?", default="suites/dirty_params.yaml", help="Fuzz YAML 文件")
    _add_conn_args(p_fuzz)

    # 05 persist
    p_persist = sub.add_parser("persist", help="05 持久化与掉电恢复（含 QR 训练重启保留）")
    p_persist.add_argument("action", choices=["run"])
    _add_conn_args(p_persist)

    # 06 kpi
    p_kpi = sub.add_parser("kpi", help="06 算法指标回归对比（含分组对比数据图）")
    p_kpi.add_argument("action", choices=["run"])
    p_kpi.add_argument("--baseline", default="", help="对比基线名，如 v2.8.24-t")
    p_kpi.add_argument("--save-baseline", default="", help="将本次结果保存为新基线 JSON")
    _add_conn_args(p_kpi)

    # 07 matrix
    p_mat = sub.add_parser("matrix", help="07 边界值与参数耦合矩阵")
    p_mat.add_argument("action", choices=["run"])
    p_mat.add_argument("file", nargs="?", default="suites/coupling_matrix.yaml", help="矩阵 YAML 文件")
    _add_conn_args(p_mat)

    # replay
    p_rep = sub.add_parser("replay", help="1:1 复现历史运行")
    p_rep.add_argument("run_id", help="运行 ID")
    p_rep.add_argument("--json", action="store_true", dest="as_json")

    # report
    p_rpt = sub.add_parser("report", help="查看或列出历史报告")
    p_rpt.add_argument("action", choices=["open", "list"])
    p_rpt.add_argument("run_id", nargs="?", default="")
    p_rpt.add_argument("--json", action="store_true", dest="as_json")

    # editor / ui
    p_ed = sub.add_parser("editor", help="启动轻量链路积木编辑器（仅编辑 flows/*.yaml）")
    p_ed.add_argument("--host", default="127.0.0.1")
    p_ed.add_argument("--port", type=int, default=8777)

    p_ui = sub.add_parser("ui", help="启动 scptest 前端工作台（接口配置 / 测试与报告 / 流程）")
    p_ui.add_argument("--host", default="127.0.0.1")
    p_ui.add_argument("--port", type=int, default=8766)

    # 01 if (config-set driven interface testing)
    p_ifs = sub.add_parser("if", help="01 接口测试（导入配置集 / 搜索 / 按分类测试报告）")
    ifs_sub = p_ifs.add_subparsers(dest="ifs_action", required=True)
    p_ifs_imp = ifs_sub.add_parser("import")
    p_ifs_imp.add_argument("file", help=".zip / .xml / .json / .xlsx 文件")
    p_ifs_imp.add_argument("--name", default="", help="保存的配置集名称")
    p_ifs_imp.add_argument("--json", action="store_true", dest="as_json")
    p_ifs_list = ifs_sub.add_parser("list")
    p_ifs_list.add_argument("config", nargs="?", default="", help="配置集名称（留空列出所有配置集）")
    p_ifs_list.add_argument("--category", default="")
    p_ifs_list.add_argument("--q", default="")
    p_ifs_list.add_argument("--json", action="store_true", dest="as_json")
    p_ifs_test = ifs_sub.add_parser("test")
    p_ifs_test.add_argument("config", help="接口配置集名称")
    p_ifs_test.add_argument("--category", action="append", default=[], help="仅跑指定分类（可重复）")
    _add_conn_args(p_ifs_test)

    # interface library (import / list / diff)
    p_if = sub.add_parser("interface", help="管理可导入接口定义库 (.zip/.xml/.json/.xlsx)")
    if_sub = p_if.add_subparsers(dest="if_action", required=True)
    p_if_list = if_sub.add_parser("list")
    p_if_list.add_argument("--json", action="store_true", dest="as_json")
    p_if_imp = if_sub.add_parser("import")
    p_if_imp.add_argument("file", help=".zip / .xml / .json / .xlsx 文件路径")
    p_if_imp.add_argument("--name", default="", help="保存的接口版本名称")
    p_if_imp.add_argument("--json", action="store_true", dest="as_json")
    p_if_diff = if_sub.add_parser("diff")
    p_if_diff.add_argument("base")
    p_if_diff.add_argument("target")
    p_if_diff.add_argument("--json", action="store_true", dest="as_json")

    # profiles (01~07 unified configurable test profiles)
    p_pf = sub.add_parser("profile", help="列出或执行 01-07 测试方案 (profiles/*.yaml)")
    pf_sub = p_pf.add_subparsers(dest="pf_action", required=True)
    p_pf_list = pf_sub.add_parser("list")
    p_pf_list.add_argument("--type", default="", dest="ptype")
    p_pf_list.add_argument("--json", action="store_true", dest="as_json")
    p_pf_run = pf_sub.add_parser("run")
    p_pf_run.add_argument("profile_id", help="方案 ID（如 p03_stress_led_mem）")
    _add_conn_args(p_pf_run)

    # plugins (generic microkernel: list / run)
    p_plg = sub.add_parser("plugin", help="列出已发现插件或运行通用插件测试计划 (YAML)")
    plg_sub = p_plg.add_subparsers(dest="plg_action", required=True)
    p_plg_list = plg_sub.add_parser("list", help="列出所有自动发现的插件与 Schema")
    p_plg_list.add_argument("--json", action="store_true", dest="as_json")
    p_plg_run = plg_sub.add_parser("run", help="使用 GenericEngine 运行通用 YAML 测试计划")
    p_plg_run.add_argument("plan_file", help="YAML/JSON 测试计划文件路径")
    p_plg_run.add_argument("--env", default="", help="环境配置名 (environments/<env>.yaml)")
    p_plg_run.add_argument("--mock", action="store_true", help="强制使用资源 Mock 模式")
    p_plg_run.add_argument("--mock-bug", action="append", default=[], help="传给 Mock 资源的故障选项")
    p_plg_run.add_argument("--json", action="store_true", dest="as_json")

    # mcp server (stdio JSON-RPC 2.0 for AI agents)
    sub.add_parser("mcp", help="启动轻量 MCP Server (stdio) 供 AI Agent 调用")

    args = parser.parse_args()
    as_json = bool(getattr(args, "as_json", False))

    try:
        if args.cmd == "probe":
            res = _with_client(args, lambda c, is_mock: {"online": True, "is_mock": is_mock, **c.read_identity()})
            out = {"command_name": "probe", "exit_code": 0, **res}
            _emit(out, as_json)
            sys.exit(0)
        if args.cmd == "image":
            out_p = Path(args.out)
            res = _with_client(args, lambda c, is_mock: c.capture_image(args.inspector, save_path=out_p))
            code = 0 if res.get("ok") else 1
            _emit({"command_name": "image", "exit_code": code, **res}, as_json)
            sys.exit(code)

        if args.cmd == "params":
            res = _with_client(args, lambda c, m: params_check.run(c, m, _cmdline(), args.tag))
        elif args.cmd == "flow":
            if args.action == "list":
                _emit({"command_name": "flow list", "exit_code": 0, "flows": flow_store.list_flows()}, as_json)
                sys.exit(0)
            target_id = Path(args.file).stem if args.file.endswith(".yaml") else args.file
            res_fl = flow_engine.run_flow(
                target_id,
                mode="mock" if args.mock else "real",
                ip=args.ip,
                port=args.port,
                source_ip=args.source_ip,
                mock_bugs=args.mock_bug,
                cmdline=_cmdline(),
            )
            code = 0 if res_fl["summary"]["overall_passed"] else 1
            _emit({
                "command_name": "flow run",
                "exit_code": code,
                "run_id": res_fl["run_id"],
                "repro_dir": str(flow_engine.RUNS_DIR / res_fl["run_id"]),
                "report_html": str(flow_engine.RUNS_DIR / res_fl["run_id"] / "report.html"),
                "summary": res_fl["summary"],
            }, as_json)
            sys.exit(code)
        elif args.cmd == "stress":
            res = _with_client(args, lambda c, m: stress_runner.run(c, args.count, args.interval, args.sample, m, _cmdline(), args.tag))
        elif args.cmd == "fuzz":
            fp = Path(args.file)
            if not fp.is_file():
                fp = ROOT_DIR / args.file
            res = _with_client(args, lambda c, m: fuzz_runner.run(c, fp, m, _cmdline(), args.tag))
        elif args.cmd == "persist":
            res = _with_client(args, lambda c, m: persist_runner.run(c, m, _cmdline(), args.tag))
        elif args.cmd == "kpi":
            res = _with_client(args, lambda c, m: kpi_runner.run(c, args.baseline, args.save_baseline, m, _cmdline(), args.tag))
        elif args.cmd == "matrix":
            fp = Path(args.file)
            if not fp.is_file():
                fp = ROOT_DIR / args.file
            res = _with_client(args, lambda c, m: matrix_runner.run(c, fp, m, _cmdline(), args.tag))
        elif args.cmd == "report":
            if args.action == "list":
                runs = sorted([p.name for p in RUNS_DIR.iterdir() if p.is_dir()], reverse=True) if RUNS_DIR.is_dir() else []
                _emit({"command_name": "report list", "exit_code": 0, "runs": runs}, as_json)
                sys.exit(0)
            hp = RUNS_DIR / args.run_id / "report.html"
            if not hp.is_file():
                raise FileNotFoundError(f"找不到报告: {hp}")
            webbrowser.open(hp.as_uri())
            _emit({"command_name": "report open", "exit_code": 0, "report_html": str(hp)}, as_json)
            sys.exit(0)
        elif args.cmd == "replay":
            mp = RUNS_DIR / args.run_id / "manifest.json"
            if not mp.is_file():
                raise FileNotFoundError(f"找不到运行记录: {mp}")
            m = json.loads(mp.read_text(encoding="utf-8"))
            _emit({"command_name": "replay", "exit_code": 0, "replay_cmd": m.get("command", ""), "repro_dir": str(mp.parent)}, as_json)
            sys.exit(0)
        elif args.cmd == "editor":
            import uvicorn
            print(f"启动链路积木编辑器: http://{args.host}:{args.port}")
            uvicorn.run("scptest.editor_server:app", host=args.host, port=args.port, reload=False)
            sys.exit(0)
        elif args.cmd == "ui":
            import uvicorn
            print(f"启动 scptest 统一工作台: http://{args.host}:{args.port}")
            uvicorn.run("scptest.ui_server:app", host=args.host, port=args.port, reload=False)
            sys.exit(0)
        elif args.cmd == "if":
            if args.ifs_action == "import":
                fp = Path(args.file)
                cfg = if_config.import_to_config(fp.name, fp.read_bytes(), config_name=args.name)
                _emit({"command_name": "if import", "exit_code": 0, "name": cfg["name"], "total": len(cfg["items"]), "categories": len(cfg["categories"])}, as_json)
                sys.exit(0)
            if args.ifs_action == "list":
                if not args.config:
                    _emit({"command_name": "if list", "exit_code": 0, "configs": if_config.list_configs()}, as_json)
                else:
                    cfg = if_config.load_config(args.config)
                    q = args.q.lower().strip()
                    items = [
                        x for x in cfg["items"]
                        if (not args.category or x.get("category") == args.category)
                        and (not q or q in (x.get("alias", "") + x.get("attr", "") + x.get("component", "") + x.get("note", "")).lower())
                    ]
                    _emit({"command_name": "if list", "exit_code": 0, "config": cfg["name"], "count": len(items), "items": items}, as_json)
                sys.exit(0)
            rec = if_runner.run_if_test(
                args.config,
                categories=args.category or None,
                mode="mock" if args.mock else "real",
                ip=args.ip,
                port=args.port,
                source_ip=args.source_ip,
                cmdline=_cmdline(),
            )
            code = 0 if rec["summary"]["overall_passed"] else 1
            _emit({
                "command_name": "if test",
                "exit_code": code,
                "run_id": rec["run_id"],
                "repro_dir": str(if_runner.IF_RUNS_DIR / rec["run_id"]),
                "report_html": str(if_runner.IF_RUNS_DIR / rec["run_id"] / "report.html"),
                "summary": rec["summary"],
                "categories": [{k: cs[k] for k in ("category", "total", "passed", "failed", "skipped", "pass_rate")} for cs in rec["categories"]],
            }, as_json)
            sys.exit(code)
        elif args.cmd == "interface":
            if args.if_action == "list":
                _emit({"command_name": "interface list", "exit_code": 0, "interfaces": interfaces.list_interfaces()}, as_json)
            elif args.if_action == "import":
                fp = Path(args.file)
                res_i = interfaces.import_interface_file(fp.name, fp.read_bytes(), version_name=args.name)
                _emit({"command_name": "interface import", "exit_code": 0, **res_i}, as_json)
            elif args.if_action == "diff":
                res_d = interfaces.diff_interfaces(args.base, args.target)
                _emit({"command_name": "interface diff", "exit_code": 0, **res_d}, as_json)
            sys.exit(0)
        elif args.cmd == "profile":
            if args.pf_action == "list":
                _emit({"command_name": "profile list", "exit_code": 0, "profiles": profiles.list_profiles(args.ptype)}, as_json)
                sys.exit(0)
            res = profile_exec.execute_profile(
                args.profile_id,
                mode_override="mock" if args.mock else "",
                ip_override=args.ip if not args.mock else "",
                port_override=args.port if not args.mock else None,
                mock_bugs=args.mock_bug,
                tag=args.tag,
                cmdline=_cmdline(),
            )
        elif args.cmd == "plugin":
            from .core import GenericEngine, get_default_registry
            import yaml as _yaml
            reg = get_default_registry()
            if args.plg_action == "list":
                _emit({"command_name": "plugin list", "exit_code": 0, **reg.describe_all()}, as_json)
                sys.exit(0)
            pf = Path(args.plan_file)
            if not pf.is_file():
                pf = ROOT_DIR / args.plan_file
            if not pf.is_file():
                raise FileNotFoundError(f"找不到测试计划文件: {args.plan_file}")
            raw_text = pf.read_text(encoding="utf-8")
            plan = json.loads(raw_text) if pf.suffix.lower() == ".json" else (_yaml.safe_load(raw_text) or {})
            engine = GenericEngine(reg)
            listeners = [reg.create_listener("repro_bundle"), reg.create_listener("html_report")]
            res = engine.run(
                plan,
                listeners=listeners,
                use_mock=bool(args.mock),
                mock_options={"bugs": list(args.mock_bug)} if args.mock_bug else None,
                env=args.env,
                root_dir=ROOT_DIR,
                command_line=_cmdline(),
            )
            code = _exit_code_from_result(res)
            _emit({
                "command_name": "plugin run",
                "exit_code": code,
                "run_id": res["run_id"],
                "repro_dir": res.get("repro_dir", ""),
                "report_html": res.get("report_html", ""),
                "summary": res["summary"],
            }, as_json)
            sys.exit(code)
        elif args.cmd == "mcp":
            from .core.mcp_server import main as mcp_main
            mcp_main()
            sys.exit(0)
        else:
            raise ValueError(f"未知命令: {args.cmd}")

        code = _exit_code_from_result(res)
        _emit({"command_name": args.cmd, "exit_code": code, **res}, as_json)
        sys.exit(code)

    except Exception as e:
        _emit({"command_name": args.cmd, "exit_code": 2, "error": str(e)}, as_json)
        sys.exit(2)


if __name__ == "__main__":
    main()
