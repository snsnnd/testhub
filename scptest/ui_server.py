# -*- coding: utf-8 -*-
"""
TestHub Studio Web 后端（项目为中心，零旧版兼容映射）：
  - 项目管理：/api/projects/*（含 plugin 开关 enabled_plugins）
  - 环境管理：/api/projects/{pid}/environments/*（完整 CRUD + 密钥掩码保护）
  - 接口库：  /api/projects/{pid}/interfaces/*（区分 HTTP OpenAPI 与 SCP 硬件配置集）
  - 流程编排：/api/flow/*（按 project_id 隔离）
  - 执行与报告：/api/plans/validate、/api/jobs*、/api/runs*（按 project_id 隔离）
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import flow_store
from .core import (
    GenericEngine,
    JobManager,
    LocalFileStorage,
    annotate_plugins_meta,
    default_root_dir,
    delete_env,
    delete_project,
    delete_project_interface,
    find_plan_template_vars,
    get_default_registry,
    list_envs,
    list_project_interfaces,
    list_projects,
    load_env,
    load_project,
    load_project_interface,
    plan_used_packs,
    project_subdir,
    save_env,
    save_project,
    save_project_interface,
)
from .core.storage import _safe_child
from .plugins.reporters import HtmlReportListener, ReproBundleListener

WEB_DIR = Path(__file__).resolve().parent / "web"

app = FastAPI(title="TestHub Studio · 通用插件化自动化测试工作台")
app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")
JOB_MANAGER = JobManager()


class RunPlanReq(BaseModel):
    plan: dict[str, Any]
    project_id: str = "hub"
    resources_config: dict[str, dict[str, Any]] | None = None
    env: str = ""
    strict_vars: bool = False


class RunIfReq(BaseModel):
    config_name: str
    categories: list[str] | None = None
    ip: str = ""
    port: int = 18066
    source_ip: str = ""


class RunFlowReq(BaseModel):
    flow_id: str
    project_id: str = "hub"
    env: str = ""
    ip: str = ""
    port: int = 18066
    source_ip: str = ""


def _root() -> Path:
    return default_root_dir()


def _make_listeners(project_id: str) -> list[Any]:
    st = LocalFileStorage(_root())
    return [
        ReproBundleListener(storage=st, project_id=project_id),
        HtmlReportListener(storage=st, project_id=project_id),
    ]


def _safe_project_enabled(project_id: str) -> list[str] | None:
    try:
        return load_project(_root(), project_id)["enabled_plugins"]
    except FileNotFoundError:
        return None


@app.get("/", response_class=HTMLResponse)
def index():
    return HTMLResponse((WEB_DIR / "index.html").read_text(encoding="utf-8"))


# ---- 0. 健康检查 & 插件元数据 ----
@app.get("/api/health")
def api_health():
    reg = get_default_registry()
    errs = reg.list_load_errors()
    return {"ok": len(errs) == 0, "kernel_version": "v3", "load_errors": errs}


@app.get("/api/plugins")
def api_list_plugins(project_id: str = ""):
    desc = get_default_registry().describe_all()
    enabled = _safe_project_enabled(project_id) if project_id else None
    return annotate_plugins_meta(desc, enabled_plugins=enabled)


# ---- 1. 多项目管理 ----
@app.get("/api/projects")
def api_list_projects():
    return list_projects(_root())


@app.get("/api/projects/{project_id}")
def api_get_project(project_id: str):
    try:
        return load_project(_root(), project_id)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.put("/api/projects")
@app.post("/api/projects")
def api_save_project(data: dict[str, Any]):
    try:
        return save_project(_root(), data)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/projects/{project_id}")
def api_delete_project(project_id: str):
    try:
        if not delete_project(_root(), project_id):
            raise HTTPException(404, "项目不存在")
        return {"ok": True}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/projects/{project_id}/plugins")
def api_project_plugins(project_id: str):
    try:
        proj = load_project(_root(), project_id)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    desc = get_default_registry().describe_all()
    return annotate_plugins_meta(desc, enabled_plugins=proj["enabled_plugins"])


# ---- 2. 项目级环境管理（完整 CRUD） ----
@app.get("/api/environments")
def api_list_environments_legacy(project_id: str = "hub"):
    return [e["name"] for e in list_envs(_root(), project_id)]


@app.get("/api/projects/{project_id}/environments")
def api_project_envs(project_id: str):
    try:
        return list_envs(_root(), project_id)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/projects/{project_id}/environments/{env_name}")
def api_project_env_get(project_id: str, env_name: str, reveal: bool = False):
    try:
        return load_env(_root(), project_id, env_name, reveal_secrets=reveal)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.put("/api/projects/{project_id}/environments/{env_name}")
def api_project_env_save(project_id: str, env_name: str, payload: dict[str, Any]):
    try:
        return save_env(_root(), project_id, env_name, payload)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/projects/{project_id}/environments/{env_name}")
def api_project_env_delete(project_id: str, env_name: str):
    try:
        if not delete_env(_root(), project_id, env_name):
            raise HTTPException(404, "环境不存在")
        return {"ok": True}
    except ValueError as e:
        raise HTTPException(400, str(e))


# ---- 3. 项目级接口库（区分 OpenAPI / SCP） ----
@app.get("/api/projects/{project_id}/interfaces")
def api_project_interfaces(project_id: str):
    try:
        return list_project_interfaces(_root(), project_id)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/projects/{project_id}/interfaces/{name}")
def api_project_interface_detail(project_id: str, name: str, source: str = "root"):
    try:
        return load_project_interface(_root(), project_id, name, source=source)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.put("/api/projects/{project_id}/interfaces/{name}")
def api_project_interface_save(project_id: str, name: str, data: dict[str, Any], source: str = "root"):
    try:
        return save_project_interface(_root(), project_id, name, data, source=source)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/projects/{project_id}/interfaces/{name}")
def api_project_interface_delete(project_id: str, name: str, source: str = "root"):
    try:
        ok = delete_project_interface(_root(), project_id, name, source=source)
        if not ok:
            raise HTTPException(404, f"接口定义不存在: {name}")
        return {"ok": True}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/projects/{project_id}/interfaces/import")
async def api_project_interface_import(project_id: str, file: UploadFile = File(...), name: str = "", env: str = ""):
    raw = await file.read()
    fname = file.filename or "spec.json"
    if_dir = project_subdir(_root(), project_id, "interfaces")
    if_dir.mkdir(parents=True, exist_ok=True)
    stem = (name or Path(fname).stem).strip() or "spec"
    ext = Path(fname).suffix.lower()
    if ext not in (".json", ".yaml", ".yml"):
        raise HTTPException(400, f"暂仅支持 .json / .yaml / .yml 上传: {fname}")
    try:
        target = _safe_child(if_dir, f"{stem}{ext}")
    except ValueError as e:
        raise HTTPException(400, str(e))
    env_tag = str(env or "").strip()
    if env_tag:
        try:
            import yaml as _yaml
            obj = json.loads(raw.decode("utf-8-sig")) if ext == ".json" else (_yaml.safe_load(raw.decode("utf-8-sig")) or {})
            if isinstance(obj, dict):
                obj["env"] = env_tag
                out_text = json.dumps(obj, ensure_ascii=False, indent=2) if ext == ".json" else _yaml.safe_dump(obj, allow_unicode=True, sort_keys=False)
                target.write_text(out_text, encoding="utf-8")
            else:
                target.write_bytes(raw)
        except Exception:
            target.write_bytes(raw)
    else:
        target.write_bytes(raw)
    return {"ok": True, "name": stem, "filename": target.name, "env": env_tag}


@app.post("/api/openapi/draft")
async def api_openapi_draft(
    file: UploadFile = File(...),
    base_url: str = "",
    tag: str = "",
    path_prefix: str = "",
    project_id: str = "hub",
):
    from .plugins.http.openapi_gen import generate_plan_draft

    raw = await file.read()
    try:
        draft = generate_plan_draft(
            file.filename or "openapi.json",
            raw,
            base_url=base_url,
            tag=tag,
            path_prefix=path_prefix,
        )
        draft["project_id"] = project_id
        return draft
    except Exception as e:
        raise HTTPException(400, str(e))


# ---- 4. 计划校验 / 异步任务 / 实时进度 SSE / 取消 ----
@app.post("/api/plans/validate")
def api_validate_plan(req: RunPlanReq):
    pid = req.project_id or str(req.plan.get("project_id") or "hub")
    engine = GenericEngine(
        get_default_registry(),
        flow_loader=lambda fid: flow_store.load_flow(fid, project_id=pid),
    )
    chk = engine.validate_plan(req.plan, resources_config=req.resources_config)
    warnings = list(chk.get("warnings") or [])

    # 检查项目插件开关
    used_packs = plan_used_packs(req.plan)
    enabled = _safe_project_enabled(pid)
    disabled_used = [p for p in used_packs if enabled is not None and p not in enabled]
    if disabled_used:
        warnings.append(f"当前项目未启用插件包: {', '.join(disabled_used)}（可在插件中心开启）")

    # 检查环境缺失变量
    needed_vars = find_plan_template_vars(req.plan)
    env_vars: set[str] = set()
    if req.env:
        try:
            env_data = load_env(_root(), pid, req.env, reveal_secrets=False)
            env_vars = set((env_data.get("vars") or {}).keys())
        except Exception:
            pass
    missing_vars = [v for v in needed_vars if v not in env_vars]
    if missing_vars:
        warnings.append(f"当前环境缺少变量: {', '.join(missing_vars)}")

    chk["warnings"] = warnings
    chk["used_packs"] = used_packs
    chk["disabled_packs"] = disabled_used
    chk["needed_vars"] = needed_vars
    chk["missing_vars"] = missing_vars
    return chk


@app.post("/api/plans/run")
def api_run_plan(req: RunPlanReq):
    pid = req.project_id or str(req.plan.get("project_id") or "hub")
    plan = dict(req.plan)
    plan["project_id"] = pid
    engine = GenericEngine(
        get_default_registry(),
        flow_loader=lambda fid: flow_store.load_flow(fid, project_id=pid),
    )
    try:
        return engine.run(
            plan,
            resources_config=req.resources_config,
            listeners=_make_listeners(pid),
            env=req.env,
            root_dir=_root(),
            strict_vars=req.strict_vars,
            command_line=f"api:/api/plans/run?project={pid}",
        )
    except Exception as e:
        raise HTTPException(500, str(e))


@app.post("/api/jobs")
def api_start_job(req: RunPlanReq):
    pid = req.project_id or str(req.plan.get("project_id") or "hub")
    plan = dict(req.plan)
    plan["project_id"] = pid
    engine = GenericEngine(
        get_default_registry(),
        flow_loader=lambda fid: flow_store.load_flow(fid, project_id=pid),
    )
    return JOB_MANAGER.start(
        engine,
        plan,
        resources_config=req.resources_config,
        listeners=_make_listeners(pid),
        env=req.env,
        root_dir=_root(),
        strict_vars=req.strict_vars,
        command_line=f"api:/api/jobs?project={pid}",
    )


@app.get("/api/jobs")
def api_list_jobs(limit: int = 30, project_id: str = ""):
    jobs = JOB_MANAGER.list_jobs(limit=max(1, int(limit)) if limit else 30)
    if project_id:
        jobs = [j for j in jobs if str(j.get("project_id") or "") == project_id]
    return jobs


@app.get("/api/jobs/{job_id}")
def api_get_job(job_id: str, include_result: bool = True):
    st = JOB_MANAGER.get(job_id, include_result=include_result)
    if st is None:
        raise HTTPException(404, "任务不存在")
    return st


@app.post("/api/jobs/{job_id}/cancel")
def api_cancel_job(job_id: str, reason: str = "用户停止"):
    if not JOB_MANAGER.cancel(job_id, reason=reason):
        raise HTTPException(404, "任务不存在")
    return {"ok": True, "job_id": job_id}


@app.get("/api/jobs/{job_id}/events")
def api_job_events(
    job_id: str,
    from_index: int = 0,
    last_event_id: str | None = Header(default=None),
):
    if JOB_MANAGER.get(job_id, include_result=False) is None:
        raise HTTPException(404, "任务不存在")

    # 浏览器 EventSource 自动重连时会携带 Last-Event-ID；它优先于查询参数，
    # 避免重连后重复投递已消费事件。
    start_index = from_index
    if last_event_id is not None and last_event_id.strip() != "":
        try:
            start_index = int(last_event_id.strip())
        except (TypeError, ValueError):
            start_index = from_index

    def _gen():
        for event_name, payload, event_id in JOB_MANAGER.iter_events(
            job_id, from_index=start_index, include_id=True
        ):
            lines: list[str] = []
            if event_id is not None:
                lines.append(f"id: {event_id}")
            lines.append(f"event: {event_name}")
            lines.append(f"data: {json.dumps(payload, ensure_ascii=False, default=str)}")
            yield "\n".join(lines) + "\n\n"

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---- 5. 统一运行记录（按 project_id 隔离） ----
@app.get("/api/projects/{project_id}/offline_report.zip")
def api_project_offline_report_zip(project_id: str, env: str = ""):
    from urllib.parse import quote
    from .plugins.reporters.project_summary import build_project_offline_zip

    proj = load_project(_root(), project_id)
    if proj is None:
        raise HTTPException(404, "项目不存在")
    st = LocalFileStorage(_root())
    flows = flow_store.list_flows(project_id=project_id)
    runs = st.list_runs(project_id=project_id)
    runs_dir = st._kind_dir("runs", project_id)
    zbytes = build_project_offline_zip(proj, flows, runs, runs_dir, env_filter=env)
    suffix = f"_{env.replace(' ', '').replace('·', '-')}" if env and env != "all" else ""
    fname = f"{project_id}{suffix}_完整离线测试报告.zip"
    encoded = quote(fname)
    return Response(
        content=zbytes,
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename=\"{project_id}_offline_report.zip\"; filename*=UTF-8''{encoded}"},
    )


@app.get("/api/projects/{project_id}/summary_cases.csv")
def api_project_summary_cases_csv(project_id: str, request: Request):
    from .plugins.reporters.project_summary import build_project_cases_csv

    proj = load_project(_root(), project_id)
    if proj is None:
        raise HTTPException(404, "项目不存在")
    st = LocalFileStorage(_root())
    flows = flow_store.list_flows(project_id=project_id)
    runs = st.list_runs(project_id=project_id)
    runs_dir = st._kind_dir("runs", project_id)
    base_url = str(request.base_url).rstrip("/")
    csv_text = build_project_cases_csv(proj, flows, runs, runs_dir, base_url=base_url)
    return Response(
        content=csv_text.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{project_id}_all_cases.csv"'},
    )


@app.get("/api/projects/{project_id}/summary_cases.json")
def api_project_summary_cases(project_id: str):
    from .plugins.reporters.project_summary import build_project_cases_payload

    proj = load_project(_root(), project_id)
    if proj is None:
        raise HTTPException(404, "项目不存在")
    st = LocalFileStorage(_root())
    flows = flow_store.list_flows(project_id=project_id)
    runs = st.list_runs(project_id=project_id)
    runs_dir = st._kind_dir("runs", project_id)
    return build_project_cases_payload(proj, flows, runs, runs_dir)


@app.get("/api/projects/{project_id}/summary_report.html")
def api_project_summary_report(project_id: str, download: int = 0, env: str = ""):
    from .plugins.reporters.project_summary import build_project_summary_html

    proj = load_project(_root(), project_id)
    if proj is None:
        raise HTTPException(404, "项目不存在")
    st = LocalFileStorage(_root())
    flows = flow_store.list_flows(project_id=project_id)
    runs = st.list_runs(project_id=project_id)
    runs_dir = st._kind_dir("runs", project_id)
    doc = build_project_summary_html(proj, flows, runs, runs_dir, env_filter=env)
    headers: dict[str, str] = {}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="{project_id}_summary_report.html"'
    return Response(content=doc, media_type="text/html; charset=utf-8", headers=headers)


@app.get("/api/runs")
def api_list_runs(project_id: str = "hub"):
    st = LocalFileStorage(_root())
    runs = st.list_runs(project_id=project_id)
    flows = flow_store.list_flows(project_id=project_id)
    _, cat_rules = flow_store.load_project_category_config(project_id)
    by_id = {str(f.get("id") or ""): f for f in flows}
    by_name = {str(f.get("name") or ""): f for f in flows}
    from .core import classify_run_status
    for r in runs:
        m = r.get("manifest") if isinstance(r.get("manifest"), dict) else {}
        fid = str(m.get("plan_id") or "")
        fname = str(m.get("plan_name") or "")
        matched = by_id.get(fid) or by_name.get(fname)
        if matched and matched.get("category"):
            cat = str(matched["category"])
        else:
            cat = flow_store.infer_category(m, fid=fid or str(r.get("run_id") or ""), name=fname, tags=m.get("tags") or [], rules=cat_rules)
        r["category"] = cat
        r["status_class"] = classify_run_status(r.get("summary"))
    return runs


@app.get("/api/runs/{run_id}")
def api_get_run(run_id: str, project_id: str = "hub"):
    st = LocalFileStorage(_root())
    try:
        rdir = _safe_child(st._kind_dir("runs", project_id), run_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not rdir.is_dir():
        raise HTTPException(404, "运行记录不存在")

    def _rj(fname: str, default: Any) -> Any:
        p = rdir / fname
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else default

    def _rjl(fname: str) -> list[dict[str, Any]]:
        p = rdir / fname
        if not p.is_file():
            return []
        rows: list[dict[str, Any]] = []
        for ln in p.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                try:
                    rows.append(json.loads(ln))
                except Exception:
                    continue
        return rows

    from urllib.parse import quote as _q
    from .core import classify_run_status
    manifest = _rj("manifest.json", {})
    summary = _rj("summary.json", {})
    steps = _rjl("steps.jsonl")
    for srow in steps:
        sfiles = srow.get("saved_files") or []
        if sfiles:
            srow["saved_file_urls"] = {
                str(f): f"/api/runs/{_q(run_id, safe='')}/files/{_q(str(f).replace(chr(92), '/'), safe='/')}?project_id={_q(project_id, safe='')}"
                for f in sfiles
            }
    _, cat_rules = flow_store.load_project_category_config(project_id)
    return {
        "run_id": run_id,
        "project_id": project_id,
        "manifest": manifest,
        "summary": summary,
        "status_class": classify_run_status(summary),
        "category": flow_store.infer_category(manifest, fid=str(manifest.get("plan_id") or run_id), name=str(manifest.get("plan_name") or ""), rules=cat_rules),
        "steps": steps,
        "metrics": _rjl("metrics.jsonl"),
        "diff": _rj("config_diff.json", []),
        "extra": _rj("extra_data.json", {}),
        "report_html_url": f"/api/runs/{run_id}/report.html?project_id={project_id}" if (rdir / "report.html").is_file() else "",
    }


@app.delete("/api/runs/{run_id}")
def api_delete_run(run_id: str, project_id: str = "hub"):
    st = LocalFileStorage(_root())
    try:
        rdir = _safe_child(st._kind_dir("runs", project_id), run_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not rdir.is_dir():
        raise HTTPException(404, "运行记录不存在")
    shutil.rmtree(rdir, ignore_errors=True)
    return {"ok": True}


@app.get("/api/runs/{run_id}/report.html")
def api_run_report_html(run_id: str, project_id: str = "hub"):
    st = LocalFileStorage(_root())
    try:
        hp = _safe_child(st._kind_dir("runs", project_id), run_id) / "report.html"
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not hp.is_file():
        raise HTTPException(404, "HTML 报告不存在")
    return FileResponse(hp, media_type="text/html; charset=utf-8")


@app.get("/api/runs/{run_id}/files/{filename:path}")
def api_run_file(run_id: str, filename: str, project_id: str = "hub"):
    st = LocalFileStorage(_root())
    try:
        rdir = _safe_child(st._kind_dir("runs", project_id), run_id).resolve()
    except ValueError as e:
        raise HTTPException(400, str(e))
    fp = (rdir / filename).resolve()
    if fp == rdir or not fp.is_relative_to(rdir) or not fp.is_file():
        raise HTTPException(404, "附件不存在")
    return FileResponse(fp)


# ---- 6. 流程 (Flow，按 project_id 隔离) ----
@app.get("/api/flow/meta")
def api_flow_meta(project_id: str = ""):
    reg = get_default_registry()
    desc = reg.describe_all()
    enabled = _safe_project_enabled(project_id) if project_id else None
    meta = annotate_plugins_meta(desc, enabled_plugins=enabled)
    atoms = [*meta["steps"], *[{**b, "pack_id": "control", "enabled": True} for b in flow_store.BUILTIN_NODE_SPECS]]
    return {"atoms": atoms, "port_labels": flow_store.PORT_LABELS, "packs": meta["packs"]}


@app.get("/api/plugins/examples")
def api_plugin_examples(action: str, project_id: str = "hub", limit: int = 3):
    target_action = str(action or "").strip()
    if not target_action:
        return []

    def _scan_project(pid: str) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        try:
            items = flow_store.list_flows(project_id=pid)
        except Exception:
            return found
        for item in items:
            fid = str(item.get("id") or "")
            if not fid:
                continue
            try:
                fl = flow_store.load_flow(fid, project_id=pid)
            except Exception:
                continue
            nodes = fl.get("nodes") or []
            edges = fl.get("edges") or []
            node_map = {str(n.get("id")): n for n in nodes if isinstance(n, dict)}
            for n in nodes:
                if not isinstance(n, dict) or str(n.get("action") or "") != target_action:
                    continue
                nid = str(n.get("id") or "")
                prev_e = next((e for e in edges if str(e.get("to")) == nid), None)
                next_e = next((e for e in edges if str(e.get("from")) == nid), None)
                prev_n = node_map.get(str(prev_e.get("from"))) if prev_e else None
                next_n = node_map.get(str(next_e.get("to"))) if next_e else None
                found.append({
                    "project_id": pid,
                    "flow_id": fid,
                    "flow_name": fl.get("name") or fid,
                    "category": item.get("category") or "",
                    "node_id": nid,
                    "label": n.get("label") or target_action,
                    "params": n.get("params") or {},
                    "prev_label": (prev_n.get("label") or prev_n.get("action")) if prev_n else "",
                    "next_label": (next_n.get("label") or next_n.get("action")) if next_n else "",
                })
                if len(found) >= max(1, int(limit)):
                    return found
        return found

    examples = _scan_project(project_id)
    if not examples:
        try:
            for proj in list_projects(_root()):
                other = str(proj.get("id") or "")
                if other and other != project_id:
                    examples.extend(_scan_project(other))
                    if len(examples) >= max(1, int(limit)):
                        break
        except Exception:
            pass
    return examples[: max(1, int(limit))]


@app.get("/api/flow/list")
def api_flow_list(q: str = "", project_id: str = "hub"):
    return flow_store.list_flows(q=q, project_id=project_id)


@app.get("/api/flow/items/{fid}")
def api_flow_get(fid: str, project_id: str = "hub"):
    try:
        return flow_store.load_flow(fid, project_id=project_id)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))


@app.put("/api/flow/items")
def api_flow_save(data: dict[str, Any], project_id: str = ""):
    pid = project_id or str(data.get("project_id") or "hub")
    return flow_store.save_flow(data, project_id=pid)


@app.delete("/api/flow/items/{fid}")
def api_flow_delete(fid: str, project_id: str = "hub"):
    flow_store.delete_flow(fid, project_id=project_id)
    return {"ok": True}


@app.post("/api/flow/run")
def api_flow_run(req: RunFlowReq):
    try:
        pid = req.project_id or "hub"
        plan = flow_store.load_flow(req.flow_id, project_id=pid)
        engine = GenericEngine(
            get_default_registry(),
            flow_loader=lambda fid: flow_store.load_flow(fid, project_id=pid),
        )
        res_override = (
            {"default": {"host": req.ip, "port": req.port, "source_ip": req.source_ip}}
            if req.ip
            else None
        )
        res = engine.run(
            plan,
            resources_config=res_override,
            listeners=_make_listeners(pid),
            env=req.env,
            root_dir=_root(),
            command_line=f"api:/api/flow/run/{req.flow_id}?project={pid}",
        )
        res["flow_id"] = req.flow_id
        res["flow_name"] = plan.get("name", req.flow_id)
        return res
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except Exception as e:
        raise HTTPException(500, str(e))


# ---- 7. 可选硬件插件抓图辅助（需安装 testhub-plugin-scp） ----
@app.get("/api/device/image")
def api_device_image(ip: str, port: int = 18066, source_ip: str = "", inspector: str = ""):
    if not inspector:
        raise HTTPException(400, "缺少 inspector 参数（图像检测器组件名）")
    import tempfile
    try:
        from testhub_plugin_scp.protocol import SCPClient
    except ModuleNotFoundError:
        raise HTTPException(501, "未安装 SCP 插件包 (testhub-plugin-scp)")
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
        tmp_path = Path(tf.name)
    try:
        with SCPClient(ip, port, timeout=5.0, source_ip=source_ip) as c:
            res = c.capture_image(inspector, save_path=tmp_path)
        if not res["ok"]:
            raise HTTPException(502, res.get("error", "抓图失败"))
        return Response(
            content=tmp_path.read_bytes(),
            media_type="image/png",
            headers={"X-Image-Width": str(res["width"]), "X-Image-Height": str(res["height"])},
        )
    finally:
        tmp_path.unlink(missing_ok=True)
