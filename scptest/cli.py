# -*- coding: utf-8 -*-
"""
scptest 统一 CLI — 唯一内核（GenericEngine）、零 Mock

退出码契约：
  0 = PASS
  1 = FAIL / 预检未通过
  2 = 环境错误 / 设备离线 / 参数错误
"""
from __future__ import annotations

import argparse
import json
import shlex
import sys
import webbrowser
from pathlib import Path
from typing import Any

import yaml

from . import flow_store
from .core import GenericEngine, classify_run_status, default_root_dir, get_default_registry, load_project


def _load_scp_attr(submodule: str, attr: str = ""):
    import importlib
    try:
        mod = importlib.import_module(f"testhub_plugin_scp.{submodule}")
    except ModuleNotFoundError as exc:
        raise RuntimeError("未安装 SCP 插件包 (testhub-plugin-scp)，请先执行 pip install -e ../testhub-plugin-scp") from exc
    return getattr(mod, attr) if attr else mod

ROOT_DIR = default_root_dir()
RUNS_DIR = ROOT_DIR / "runs"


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
    p.add_argument("--ip", default="", help="设备 IP（直连命令需指定）")
    p.add_argument("--port", type=int, default=18066, help="TCP 控制端口")
    p.add_argument("--source-ip", default="", help="可选：绑定本机网卡 IP（双网卡同网段）")
    p.add_argument("--json", action="store_true", dest="as_json", help="输出标准 JSON")


def _cmdline() -> str:
    return "scptest " + " ".join(shlex.quote(a) for a in sys.argv[1:])


def _exit_code(res: dict[str, Any]) -> int:
    s = res.get("summary", {})
    if "overall_passed" in s or "status" in s:
        return 0 if classify_run_status(s) == "pass" else 1
    return 0 if s.get("failed", 0) == 0 else 1


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(prog="scptest", description="scptest 通用自动化测试 CLI（微内核单引擎）")
    sub = parser.add_subparsers(dest="cmd", required=True)

    # plugin (通用微内核入口)
    p_plg = sub.add_parser("plugin", help="列出插件或运行通用 YAML/JSON 测试计划")
    plg_sub = p_plg.add_subparsers(dest="plg_action", required=True)
    p_plg_list = plg_sub.add_parser("list", help="列出全部自动发现插件与 Schema")
    p_plg_list.add_argument("--json", action="store_true", dest="as_json")
    p_plg_packs = plg_sub.add_parser("packs", help="列出全部插件包分类与前缀归属")
    p_plg_packs.add_argument("--json", action="store_true", dest="as_json")
    p_plg_run = plg_sub.add_parser("run", help="使用 GenericEngine 执行测试计划")
    p_plg_run.add_argument("plan_file", help="YAML/JSON 测试计划文件路径")
    p_plg_run.add_argument("--env", default="", help="环境配置名 (environments/<env>.yaml)")
    p_plg_run.add_argument("--dry-run", action="store_true", help="仅做静态预检，不连接外部资源")
    p_plg_run.add_argument("--strict-vars", action="store_true", help="未定义模板变量直接报错")
    p_plg_run.add_argument("--json", action="store_true", dest="as_json")

    # mcp
    sub.add_parser("mcp", help="启动轻量 MCP Server (stdio)")

    # probe / image (直连 SCP 设备快捷命令)
    p_probe = sub.add_parser("probe", help="探测 SCP 设备在线状态与身份信息")
    _add_conn_args(p_probe)

    p_img = sub.add_parser("image", help="抓取 SCP 现场原图并保存为 PNG")
    p_img.add_argument("--inspector", default="", help="图像检测器组件名")
    p_img.add_argument("--out", default="frame.png")
    _add_conn_args(p_img)

    # flow (转译为 GenericEngine Plan 执行)
    p_flow = sub.add_parser("flow", help="列出或执行 flows/*.yaml（统一经 GenericEngine）")
    fl_sub = p_flow.add_subparsers(dest="action", required=True)
    p_fl_list = fl_sub.add_parser("list")
    p_fl_list.add_argument("--project", default="hub", help="项目 ID")
    p_fl_list.add_argument("--category", default="", help="按分类筛选")
    p_fl_list.add_argument("--json", action="store_true", dest="as_json")
    p_fl_run = fl_sub.add_parser("run")
    p_fl_run.add_argument("file", help="流程 ID 或 YAML 路径")
    p_fl_run.add_argument("--project", default="hub", help="项目 ID")
    p_fl_run.add_argument("--env", default="", help="环境配置名")
    _add_conn_args(p_fl_run)

    # if (接口配置与分类批量测试)
    p_ifs = sub.add_parser("if", help="接口配置集管理与分类批量测试")
    ifs_sub = p_ifs.add_subparsers(dest="ifs_action", required=True)
    p_ifs_imp = ifs_sub.add_parser("import")
    p_ifs_imp.add_argument("file")
    p_ifs_imp.add_argument("--name", default="")
    p_ifs_imp.add_argument("--json", action="store_true", dest="as_json")
    p_ifs_list = ifs_sub.add_parser("list")
    p_ifs_list.add_argument("config", nargs="?", default="")
    p_ifs_list.add_argument("--category", default="")
    p_ifs_list.add_argument("--q", default="")
    p_ifs_list.add_argument("--json", action="store_true", dest="as_json")
    p_ifs_test = ifs_sub.add_parser("test")
    p_ifs_test.add_argument("config")
    p_ifs_test.add_argument("--category", action="append", default=[])
    _add_conn_args(p_ifs_test)

    # interface (原始固件包/XML导入与版本 diff)
    p_iface = sub.add_parser("interface", help="导入接口定义或对比版本差异")
    if_sub = p_iface.add_subparsers(dest="if_action", required=True)
    p_if_list = if_sub.add_parser("list")
    p_if_list.add_argument("--json", action="store_true", dest="as_json")
    p_if_imp = if_sub.add_parser("import")
    p_if_imp.add_argument("file")
    p_if_imp.add_argument("--name", default="")
    p_if_imp.add_argument("--json", action="store_true", dest="as_json")
    p_if_diff = if_sub.add_parser("diff")
    p_if_diff.add_argument("base")
    p_if_diff.add_argument("target")
    p_if_diff.add_argument("--json", action="store_true", dest="as_json")

    # report / replay / ui
    p_rep = sub.add_parser("report", help="查看历史运行记录")
    rep_sub = p_rep.add_subparsers(dest="action", required=True)
    p_rep_list = rep_sub.add_parser("list")
    p_rep_list.add_argument("--project", default="hub", help="项目 ID")
    p_rep_list.add_argument("--env", default="", help="按环境名筛选")
    p_rep_list.add_argument("--json", action="store_true", dest="as_json")
    p_rep_open = rep_sub.add_parser("open")
    p_rep_open.add_argument("run_id")
    p_rep_open.add_argument("--project", default="hub", help="项目 ID")
    p_rep_open.add_argument("--json", action="store_true", dest="as_json")
    p_rep_del = rep_sub.add_parser("delete", help="删除指定运行记录")
    p_rep_del.add_argument("run_id")
    p_rep_del.add_argument("--project", default="hub", help="项目 ID")
    p_rep_del.add_argument("--json", action="store_true", dest="as_json")
    p_rep_sum = rep_sub.add_parser("summary", help="生成项目级综合测试报告 HTML")
    p_rep_sum.add_argument("--project", default="hub", help="项目 ID")
    p_rep_sum.add_argument("--env", default="", help="按环境名筛选")
    p_rep_sum.add_argument("--out", default="", help="输出文件路径（默认 <project>_summary_report.html）")
    p_rep_sum.add_argument("--json", action="store_true", dest="as_json")
    p_rep_exp = rep_sub.add_parser("export", help="导出包含全部流程报告的离线 ZIP 包")
    p_rep_exp.add_argument("--project", default="hub", help="项目 ID")
    p_rep_exp.add_argument("--env", default="", help="按环境名筛选")
    p_rep_exp.add_argument("--out", default="", help="输出 ZIP 路径（默认 <project>_offline_report.zip）")
    p_rep_exp.add_argument("--json", action="store_true", dest="as_json")

    p_rpl = sub.add_parser("replay", help="查询某次运行的一键复现命令")
    p_rpl.add_argument("run_id")
    p_rpl.add_argument("--project", default="hub", help="项目 ID")
    p_rpl.add_argument("--json", action="store_true", dest="as_json")

    p_ui = sub.add_parser("ui", help="启动 Web 测试工作台")
    p_ui.add_argument("--host", default="127.0.0.1")
    p_ui.add_argument("--port", type=int, default=8766)

    args = parser.parse_args()
    as_json = bool(getattr(args, "as_json", False))

    try:
        if args.cmd == "plugin":
            reg = get_default_registry()
            if args.plg_action == "list":
                _emit({"command_name": "plugin list", "exit_code": 0, **reg.describe_all()}, as_json)
                sys.exit(0)
            if args.plg_action == "packs":
                _emit({"command_name": "plugin packs", "exit_code": 0, "packs": reg.list_packs()}, as_json)
                sys.exit(0)
            pf = Path(args.plan_file)
            if not pf.is_file():
                pf = ROOT_DIR / args.plan_file
            if not pf.is_file():
                raise FileNotFoundError(f"找不到测试计划文件: {args.plan_file}")
            raw_text = pf.read_text(encoding="utf-8-sig")
            plan = json.loads(raw_text) if pf.suffix.lower() == ".json" else (yaml.safe_load(raw_text) or {})
            engine = GenericEngine(reg)
            if args.dry_run:
                chk = engine.validate_plan(plan)
                code = 0 if chk["ok"] else 1
                _emit({"command_name": "plugin validate", "exit_code": code, **chk}, as_json)
                sys.exit(code)
            from .core import LocalFileStorage
            from .plugins.reporters import HtmlReportListener, ReproBundleListener
            plan_pid = str(plan.get("project_id") or "hub")
            st = LocalFileStorage(ROOT_DIR)
            listeners = [
                ReproBundleListener(storage=st, project_id=plan_pid),
                HtmlReportListener(storage=st, project_id=plan_pid),
            ]
            res = engine.run(
                plan,
                listeners=listeners,
                env=args.env,
                root_dir=ROOT_DIR,
                strict_vars=bool(args.strict_vars),
                command_line=_cmdline(),
            )
            code = _exit_code(res)
            _emit({
                "command_name": "plugin run",
                "exit_code": code,
                "run_id": res["run_id"],
                "repro_dir": res.get("repro_dir", ""),
                "report_html": res.get("report_html", ""),
                "summary": res["summary"],
            }, as_json)
            sys.exit(code)

        if args.cmd == "mcp":
            from .core.mcp_server import main as mcp_main
            mcp_main()
            sys.exit(0)

        if args.cmd == "probe":
            if not args.ip:
                raise ValueError("probe 命令需要通过 --ip 指定设备地址")
            SCPClient = _load_scp_attr("protocol", "SCPClient")
            with SCPClient(args.ip, args.port, timeout=4.0, source_ip=args.source_ip) as c:
                ident = c.read_identity()
            _emit({"command_name": "probe", "exit_code": 0, "online": True, **ident}, as_json)
            sys.exit(0)

        if args.cmd == "image":
            if not args.ip:
                raise ValueError("image 命令需要通过 --ip 指定设备地址")
            if not args.inspector:
                raise ValueError("image 命令需要通过 --inspector 指定图像检测器组件名")
            SCPClient = _load_scp_attr("protocol", "SCPClient")
            with SCPClient(args.ip, args.port, timeout=5.0, source_ip=args.source_ip) as c:
                res = c.capture_image(args.inspector, save_path=Path(args.out))
            code = 0 if res.get("ok") else 1
            _emit({"command_name": "image", "exit_code": code, **res}, as_json)
            sys.exit(code)

        if args.cmd == "flow":
            pid = args.project
            if args.action == "list":
                flows = flow_store.list_flows(project_id=pid)
                if args.category:
                    flows = [f for f in flows if f.get("category") == args.category]
                _emit({"command_name": "flow list", "exit_code": 0, "project_id": pid, "count": len(flows), "flows": flows}, as_json)
                sys.exit(0)
            target_id = Path(args.file).stem if args.file.endswith(".yaml") else args.file
            plan = flow_store.load_flow(target_id, project_id=pid)
            plan["project_id"] = pid
            res_override = None
            if plan.get("resources", {}).get("default", {}).get("type") == "scp_reader":
                ov: dict[str, Any] = {}
                if "--ip" in sys.argv:
                    ov["host"] = args.ip
                if "--port" in sys.argv:
                    ov["port"] = args.port
                if args.source_ip:
                    ov["source_ip"] = args.source_ip
                if ov:
                    res_override = {"default": ov}
            reg = get_default_registry()
            engine = GenericEngine(reg, flow_loader=lambda fid: flow_store.load_flow(fid, project_id=pid))
            from .core import LocalFileStorage
            from .plugins.reporters import HtmlReportListener, ReproBundleListener
            st = LocalFileStorage(ROOT_DIR)
            listeners = [
                ReproBundleListener(storage=st, project_id=pid),
                HtmlReportListener(storage=st, project_id=pid),
            ]
            res_fl = engine.run(
                plan,
                resources_config=res_override,
                listeners=listeners,
                env=args.env,
                root_dir=ROOT_DIR,
                command_line=_cmdline(),
            )
            code = _exit_code(res_fl)
            _emit({
                "command_name": "flow run",
                "exit_code": code,
                "run_id": res_fl["run_id"],
                "repro_dir": res_fl.get("repro_dir", ""),
                "report_html": res_fl.get("report_html", ""),
                "summary": res_fl["summary"],
            }, as_json)
            sys.exit(code)

        if args.cmd == "if":
            if_config = _load_scp_attr("if_config")
            if_runner = _load_scp_attr("if_runner")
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
                ip=args.ip,
                port=args.port,
                source_ip=args.source_ip,
                cmdline=_cmdline(),
            )
            code = _exit_code(rec)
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

        if args.cmd == "interface":
            interfaces = _load_scp_attr("interfaces")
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

        if args.cmd == "report":
            from .core import LocalFileStorage

            rdir = flow_store.runs_dir(args.project)
            st = LocalFileStorage(ROOT_DIR)
            if args.action == "list":
                raw_runs = st.list_runs(project_id=args.project)
                flows = flow_store.list_flows(project_id=args.project)
                _, cat_rules = flow_store.load_project_category_config(args.project)
                by_id = {str(f.get("id") or ""): f for f in flows}
                by_name = {str(f.get("name") or ""): f for f in flows}
                out_runs: list[dict[str, Any]] = []
                for r in raw_runs:
                    m = r.get("manifest") if isinstance(r.get("manifest"), dict) else {}
                    s = r.get("summary") if isinstance(r.get("summary"), dict) else {}
                    env_name = str(m.get("env") or "").strip()
                    if args.env and args.env not in env_name:
                        continue
                    fid = str(m.get("plan_id") or "")
                    fname = str(m.get("plan_name") or "")
                    matched = by_id.get(fid) or by_name.get(fname)
                    cat = (
                        str(matched["category"])
                        if matched and matched.get("category")
                        else flow_store.infer_category(m, fid=fid or str(r.get("run_id") or ""), name=fname, tags=m.get("tags") or [], rules=cat_rules)
                    )
                    out_runs.append({
                        "run_id": r.get("run_id", ""),
                        "flow_id": fid,
                        "flow_name": fname or fid,
                        "category": cat,
                        "env": env_name,
                        "status_class": classify_run_status(s),
                        "started_at": str(m.get("started_at") or ""),
                        "passed": s.get("passed", 0),
                        "failed": s.get("failed", 0),
                        "total": s.get("total", 0),
                        "pass_rate": s.get("pass_rate", 0),
                    })
                _emit({"command_name": "report list", "exit_code": 0, "project_id": args.project, "count": len(out_runs), "runs": out_runs}, as_json)
                sys.exit(0)
            if args.action == "delete":
                ok = flow_store.delete_flow_report(args.run_id, project_id=args.project)
                if not ok:
                    raise FileNotFoundError(f"找不到运行记录: {args.run_id}")
                _emit({"command_name": "report delete", "exit_code": 0, "project_id": args.project, "deleted": args.run_id}, as_json)
                sys.exit(0)
            if args.action in ("summary", "export"):
                from .plugins.reporters.project_summary import build_project_offline_zip, build_project_summary_html

                proj = load_project(ROOT_DIR, args.project)
                flows = flow_store.list_flows(project_id=args.project)
                runs = st.list_runs(project_id=args.project)
                if args.action == "summary":
                    doc = build_project_summary_html(proj, flows, runs, rdir, env_filter=args.env)
                    out_path = Path(args.out) if args.out else Path(f"{args.project}_summary_report.html")
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    out_path.write_text(doc, encoding="utf-8")
                    _emit({"command_name": "report summary", "exit_code": 0, "project_id": args.project, "report_html": str(out_path.resolve()), "bytes": len(doc.encode("utf-8"))}, as_json)
                else:
                    blob = build_project_offline_zip(proj, flows, runs, rdir, env_filter=args.env)
                    out_path = Path(args.out) if args.out else Path(f"{args.project}_offline_report.zip")
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    out_path.write_bytes(blob)
                    _emit({"command_name": "report export", "exit_code": 0, "project_id": args.project, "zip_path": str(out_path.resolve()), "bytes": len(blob)}, as_json)
                sys.exit(0)
            hp = rdir / args.run_id / "report.html"
            if not hp.is_file():
                raise FileNotFoundError(f"找不到报告: {hp}")
            webbrowser.open(hp.as_uri())
            _emit({"command_name": "report open", "exit_code": 0, "report_html": str(hp)}, as_json)
            sys.exit(0)

        if args.cmd == "replay":
            mp = flow_store.runs_dir(args.project) / args.run_id / "manifest.json"
            if not mp.is_file():
                raise FileNotFoundError(f"找不到运行记录: {mp}")
            m = json.loads(mp.read_text(encoding="utf-8"))
            _emit({"command_name": "replay", "exit_code": 0, "replay_cmd": m.get("command", ""), "repro_dir": str(mp.parent)}, as_json)
            sys.exit(0)

        if args.cmd == "ui":
            import uvicorn
            print(f"启动 scptest 统一工作台: http://{args.host}:{args.port}")
            uvicorn.run("scptest.ui_server:app", host=args.host, port=args.port, reload=False)
            sys.exit(0)

        raise ValueError(f"未知命令: {args.cmd}")

    except Exception as e:
        _emit({"command_name": args.cmd, "exit_code": 2, "error": str(e)}, as_json)
        sys.exit(2)


if __name__ == "__main__":
    main()
