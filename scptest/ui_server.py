# -*- coding: utf-8 -*-
"""
scptest 极简前端服务
提供 3 个页面所需 API：
  1. 接口配置：导入(.zip/.xml/.json/.xlsx)、分类、搜索、策略、保存 YAML、导出 Excel
  2. 测试与报告：按配置集/分类执行、按分类查看汇总与明细报告、历史记录、导出 Excel/HTML
  3. 流程：把接口与动作自由组合成可复用的 flow，支持编排、执行与历史报告
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import flow_engine, flow_store, frame_codec, if_config, if_runner

WEB_DIR = Path(__file__).resolve().parent / "web"

app = FastAPI(title="scptest · 测试工作台")
app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


class RunIfReq(BaseModel):
    config_name: str
    categories: list[str] | None = None
    mode: str = "mock"
    ip: str = "192.168.124.88"
    port: int = 18066
    source_ip: str = ""


class RunFlowReq(BaseModel):
    flow_id: str
    mode: str = "mock"
    ip: str = "192.168.124.88"
    port: int = 18066
    source_ip: str = ""
    mock_bugs: list[str] = []


class RunPlanReq(BaseModel):
    plan: dict[str, Any]
    use_mock: bool = True
    mock_options: dict[str, Any] | None = None
    resources_config: dict[str, dict[str, Any]] | None = None


@app.get("/", response_class=HTMLResponse)
def index():
    return HTMLResponse((WEB_DIR / "index.html").read_text(encoding="utf-8"))


# ---- 0. 通用插件元数据与计划执行 ----
@app.get("/api/plugins")
def api_list_plugins():
    from .core import get_default_registry
    return get_default_registry().describe_all()


@app.post("/api/plans/run")
def api_run_plan(req: RunPlanReq):
    from .core import GenericEngine, get_default_registry
    reg = get_default_registry()
    engine = GenericEngine(reg)
    listeners = [reg.create_listener("repro_bundle"), reg.create_listener("html_report")]
    try:
        return engine.run(
            req.plan,
            resources_config=req.resources_config,
            listeners=listeners,
            use_mock=req.use_mock,
            mock_options=req.mock_options,
            command_line="api:/api/plans/run",
        )
    except Exception as e:
        raise HTTPException(500, str(e))


# ---- 1. 接口配置集 ----
@app.get("/api/if/configs")
def api_list_configs():
    return if_config.list_configs()


@app.get("/api/if/configs/{name}")
def api_get_config(name: str):
    try:
        return if_config.load_config(name)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))


@app.put("/api/if/configs")
def api_save_config(cfg: dict[str, Any]):
    return if_config.save_config(cfg)


@app.delete("/api/if/configs/{name}")
def api_delete_config(name: str):
    if_config.delete_config(name)
    return {"ok": True}


@app.post("/api/if/import")
async def api_import(file: UploadFile = File(...), name: str = ""):
    raw = await file.read()
    try:
        return if_config.import_to_config(file.filename or "import.json", raw, config_name=name)
    except Exception as e:
        raise HTTPException(400, str(e))


@app.get("/api/if/configs/{name}/export.xlsx")
def api_export_config_xlsx(name: str):
    try:
        raw = if_config.export_config_xlsx(name)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    return Response(
        content=raw,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{name}_interfaces.xlsx"'},
    )


# ---- 2. 测试与按分类报告 ----
@app.post("/api/if/run")
def api_run(req: RunIfReq):
    try:
        return if_runner.run_if_test(
            req.config_name,
            categories=req.categories,
            mode=req.mode,
            ip=req.ip,
            port=req.port,
            source_ip=req.source_ip,
        )
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except Exception as e:
        raise HTTPException(500, str(e))


@app.get("/api/if/reports")
def api_list_reports():
    return if_runner.list_if_reports()


@app.get("/api/if/reports/{run_id}")
def api_get_report(run_id: str):
    rec = if_runner.load_if_report(run_id)
    if not rec:
        raise HTTPException(404, "报告不存在")
    # 兼容旧报告：实时补齐人话解析字段
    for cs in rec.get("categories", []):
        for it in cs.get("items", []):
            if not it.get("packets") and (it.get("tx_hex") or it.get("rx_hex")):
                it["packets"] = [{
                    "label": "请求/应答",
                    "tx_hex": it.get("tx_hex", ""),
                    "rx_hex": it.get("rx_hex", ""),
                    "tx": frame_codec.decode_frame_hex(it.get("tx_hex", "")),
                    "rx": frame_codec.decode_frame_hex(it.get("rx_hex", "")),
                }]
    return rec


@app.delete("/api/if/reports/{run_id}")
def api_delete_report(run_id: str):
    if not if_runner.delete_if_report(run_id):
        raise HTTPException(404, "报告不存在")
    return {"ok": True}


@app.get("/api/if/reports/{run_id}/report.html")
def api_report_html(run_id: str):
    hp = if_runner.IF_RUNS_DIR / run_id / "report.html"
    if not hp.is_file() or hp.resolve().parent.parent != if_runner.IF_RUNS_DIR.resolve():
        raise HTTPException(404, "HTML 报告不存在")
    return FileResponse(hp, media_type="text/html; charset=utf-8")


@app.get("/api/if/reports/{run_id}/export.xlsx")
def api_report_xlsx(run_id: str):
    raw = if_runner.export_report_xlsx(run_id)
    if raw is None:
        raise HTTPException(404, "报告不存在")
    return Response(
        content=raw,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{run_id}.xlsx"'},
    )


# ---- 3. 流程 (Flow) ----
@app.get("/api/flow/meta")
def api_flow_meta():
    return {"atoms": flow_store.ATOMS, "port_labels": flow_store.PORT_LABELS}


@app.get("/api/flow/list")
def api_flow_list(q: str = ""):
    return flow_store.list_flows(q=q)


@app.get("/api/flow/items/{fid}")
def api_flow_get(fid: str):
    try:
        return flow_store.load_flow(fid)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))


@app.put("/api/flow/items")
def api_flow_save(data: dict[str, Any]):
    return flow_store.save_flow(data)


@app.delete("/api/flow/items/{fid}")
def api_flow_delete(fid: str):
    flow_store.delete_flow(fid)
    return {"ok": True}


@app.post("/api/flow/run")
def api_flow_run(req: RunFlowReq):
    try:
        return flow_engine.run_flow(
            req.flow_id, mode=req.mode, ip=req.ip, port=req.port, source_ip=req.source_ip, mock_bugs=req.mock_bugs
        )
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except Exception as e:
        raise HTTPException(500, str(e))


@app.get("/api/flow/reports")
def api_flow_reports():
    return flow_engine.list_flow_reports()


@app.get("/api/flow/reports/{run_id}")
def api_flow_report_get(run_id: str):
    rec = flow_engine.load_flow_report(run_id)
    if not rec:
        raise HTTPException(404, "流程报告不存在")
    return rec


@app.delete("/api/flow/reports/{run_id}")
def api_flow_report_del(run_id: str):
    if not flow_engine.delete_flow_report(run_id):
        raise HTTPException(404, "流程报告不存在")
    return {"ok": True}


@app.get("/api/flow/reports/{run_id}/report.html")
def api_flow_report_html(run_id: str):
    hp = flow_engine.RUNS_DIR / run_id / "report.html"
    if not hp.is_file() or hp.resolve().parent.parent != flow_engine.RUNS_DIR.resolve():
        raise HTTPException(404, "HTML 报告不存在")
    return FileResponse(hp, media_type="text/html; charset=utf-8")


@app.get("/api/flow/reports/{run_id}/files/{filename}")
def api_flow_report_file(run_id: str, filename: str):
    fp = flow_engine.RUNS_DIR / run_id / filename
    if not fp.is_file() or fp.resolve().parent.parent != flow_engine.RUNS_DIR.resolve():
        raise HTTPException(404, "文件不存在")
    return FileResponse(fp)


@app.get("/api/device/image")
def api_device_image(ip: str, port: int = 18066, source_ip: str = "", inspector: str = "图像检测器-4"):
    """即时从真机抓取一帧 PNG 图像并返回。"""
    import tempfile
    from .protocol import SCPClient
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
        tmp_path = Path(tf.name)
    try:
        with SCPClient(ip, port, timeout=5.0, source_ip=source_ip) as c:
            res = c.capture_image(inspector, save_path=tmp_path)
        if not res["ok"]:
            raise HTTPException(502, res.get("error", "抓图失败"))
        data = tmp_path.read_bytes()
        return Response(
            content=data,
            media_type="image/png",
            headers={
                "X-Image-Width": str(res["width"]),
                "X-Image-Height": str(res["height"]),
            },
        )
    finally:
        tmp_path.unlink(missing_ok=True)
