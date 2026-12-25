# -*- coding: utf-8 -*-
"""
OpenAPI -> GenericEngine 测试计划草稿生成器
自动解析 $ref、识别 Bearer 鉴权与 If-Match 头、生成必填 JSON body 模板、推断预期状态码与 ETag/ID 提取。
"""
from __future__ import annotations

import json
import re
from typing import Any

import yaml


def _resolve_ref(spec: dict[str, Any], obj: Any, depth: int = 0) -> Any:
    if not isinstance(obj, dict) or depth > 6:
        return obj
    ref = obj.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/"):
        cur: Any = spec
        for seg in ref[2:].split("/"):
            if isinstance(cur, dict) and seg in cur:
                cur = cur[seg]
            else:
                return obj
        return _resolve_ref(spec, cur, depth + 1)
    return obj


def _sample_from_schema(spec: dict[str, Any], schema: Any, depth: int = 0) -> Any:
    if depth > 4:
        return None
    s = _resolve_ref(spec, schema, depth)
    if not isinstance(s, dict):
        return None
    if "default" in s:
        return s["default"]
    if isinstance(s.get("enum"), list) and s["enum"]:
        return s["enum"][0]
    t = s.get("type")
    if t == "object" or ("properties" in s and t is None):
        props = s.get("properties") or {}
        required = list(s.get("required") or [])
        out: dict[str, Any] = {}
        for k in required:
            if k in props:
                out[k] = _sample_from_schema(spec, props[k], depth + 1)
        return out
    if t == "array":
        item_s = _sample_from_schema(spec, s.get("items") or {}, depth + 1)
        return [item_s] if item_s is not None else []
    if t == "integer":
        return int(s.get("minimum", 1))
    if t == "number":
        return float(s.get("minimum", 1.0))
    if t == "boolean":
        return True
    if t == "string":
        fmt = s.get("format") or ""
        if fmt == "uuid":
            return "00000000-0000-0000-0000-000000000000"
        if fmt == "date-time":
            return "2026-01-01T00:00:00Z"
        return "example"
    return None


def _requires_bearer(spec: dict[str, Any], op: dict[str, Any]) -> bool:
    sec = op["security"] if "security" in op else spec.get("security")
    if not sec:
        return False
    schemes = (spec.get("components") or {}).get("securitySchemes") or {}
    for req in sec:
        if not isinstance(req, dict):
            continue
        for sname in req:
            sc = schemes.get(sname) or {}
            if sc.get("type") == "http" and str(sc.get("scheme", "")).lower() == "bearer":
                return True
    return False


def _pick_success_status(responses: dict[str, Any]) -> int:
    codes = sorted(int(k) for k in responses if str(k).isdigit() and 200 <= int(k) < 300)
    return codes[0] if codes else 200


def _response_has_etag(spec: dict[str, Any], op: dict[str, Any], status_code: int) -> bool:
    responses = op.get("responses") or {}
    resp = _resolve_ref(spec, responses.get(str(status_code)) or responses.get("200") or {})
    if not isinstance(resp, dict):
        return False
    hdrs = resp.get("headers") or {}
    return any(str(k).lower() == "etag" for k in hdrs)


def _response_json_schema(spec: dict[str, Any], op: dict[str, Any], status_code: int) -> dict[str, Any] | None:
    responses = op.get("responses") or {}
    resp = _resolve_ref(spec, responses.get(str(status_code)) or responses.get("200") or {})
    if not isinstance(resp, dict):
        return None
    jct = (resp.get("content") or {}).get("application/json") or {}
    sch = _resolve_ref(spec, jct.get("schema"))
    return sch if isinstance(sch, dict) else None


def generate_plan_draft(
    filename: str,
    raw: bytes,
    *,
    base_url: str = "",
    tag: str = "",
    path_prefix: str = "",
    plan_id: str = "openapi_draft",
) -> dict[str, Any]:
    """将 OpenAPI JSON/YAML 转换为可直接预检与微调的 GenericEngine Plan 草稿。"""
    text = raw.decode("utf-8", errors="replace")
    spec = json.loads(text) if filename.lower().endswith(".json") else (yaml.safe_load(text) or {})
    if not isinstance(spec, dict) or "paths" not in spec:
        raise ValueError("不是有效的 OpenAPI 规范（缺少 paths）")

    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, str]] = []
    prev_id = ""
    idx = 0

    for path, path_item in sorted((spec.get("paths") or {}).items()):
        if not isinstance(path_item, dict):
            continue
        if path_prefix and not path.startswith(path_prefix):
            continue
        common_params = path_item.get("parameters") or []
        for method in ("get", "post", "put", "patch", "delete"):
            op = path_item.get(method)
            if not isinstance(op, dict):
                continue
            tags = op.get("tags") or ["default"]
            if tag and tag not in tags:
                continue

            idx += 1
            nid = f"n{idx}"
            op_id = str(op.get("operationId") or f"{method}_{re.sub(r'[^0-9A-Za-z]+', '_', path).strip('_')}")
            step_path = re.sub(r"\{([A-Za-z0-9_]+)\}", r"{{\1}}", path)

            all_params = [_resolve_ref(spec, pr) for pr in [*common_params, *(op.get("parameters") or [])]]
            headers: dict[str, str] = {}
            if _requires_bearer(spec, op):
                headers["Authorization"] = "Bearer {{token}}"
            if any(isinstance(pr, dict) and str(pr.get("name", "")).lower() == "if-match" and pr.get("in") == "header" for pr in all_params):
                headers["If-Match"] = "{{etag}}"

            expect_status = _pick_success_status(op.get("responses") or {})
            params: dict[str, Any] = {
                "method": method.upper(),
                "path": step_path,
                "expect_status": expect_status,
            }
            if headers:
                params["headers"] = headers

            rb = _resolve_ref(spec, op.get("requestBody"))
            if isinstance(rb, dict):
                content = rb.get("content") or {}
                if "application/json" in content:
                    sch = content["application/json"].get("schema")
                    sample = _sample_from_schema(spec, sch)
                    if sample is not None:
                        params["json"] = sample
                elif "multipart/form-data" in content:
                    params["multipart"] = {
                        "fields": {},
                        "files": {"file": {"filename": "sample.bin", "content_type": "application/octet-stream", "content": "sample"}},
                    }

            if _response_has_etag(spec, op, expect_status):
                params["extract_headers"] = {"etag": "ETag"}

            resp_sch = _response_json_schema(spec, op, expect_status)
            if isinstance(resp_sch, dict):
                props = resp_sch.get("properties") or {}
                extract_map: dict[str, str] = {}
                if "access_token" in props:
                    extract_map["token"] = "access_token"
                if "id" in props and method == "post":
                    extract_map["created_id"] = "id"
                if extract_map:
                    params["extract"] = extract_map

            col = (idx - 1) % 3
            row = (idx - 1) // 3
            nodes.append({
                "id": nid,
                "action": "http.request",
                "label": f"{method.upper()} {op_id}",
                "x": 48 + col * 280,
                "y": 60 + row * 140,
                "params": params,
            })
            if prev_id:
                edges.append({"from": prev_id, "to": nid, "port": "out"})
            prev_id = nid

    return {
        "id": plan_id,
        "name": f"OpenAPI 草稿: {(spec.get('info') or {}).get('title') or filename}",
        "description": f"由 OpenAPI 自动生成（{len(nodes)} 个接口步骤，含 Bearer / If-Match / JSON 模板 / ETag 提取提示）",
        "mode": "once",
        "resources": {
            "default": {
                "type": "http",
                "base_url": base_url or "http://127.0.0.1:8080",
                "timeout": 10.0,
            }
        },
        "nodes": nodes,
        "edges": edges,
    }
