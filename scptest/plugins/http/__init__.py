# -*- coding: utf-8 -*-
"""
纯软件 HTTP/REST 插件（零新增第三方依赖）：
  - HttpResource    — 被测 HTTP 服务资源（支持 JSON / 文本 / 二进制 / RFC 7578 multipart/form-data）
  - http.request    — 发送 HTTP 请求，支持状态码(单值/数组)、JSON 字段断言、响应头/JSON 提取、SHA-256 完整性校验
  - OpenApiImporter — 解析 OpenAPI/Swagger JSON/YAML 生成统一接口定义与测试草稿
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

import yaml

from ...core.assertions import default_root_dir, validate_json_schema
from ...core.context import _MISSING
from ...core.contracts import ImporterPlugin, Metric, ResourcePlugin, StepPlugin, StepResult
from ...core.registry import PluginRegistry


def _resolve_json_path(obj: Any, path: str) -> Any:
    """解析 JSON 路径：支持扁平点号键、嵌套 dict、数组下标（含根数组如 0.id / [0].id）。"""
    p = str(path or "").strip()
    if not p:
        return obj
    if isinstance(obj, dict) and p in obj:
        return obj[p]
    cur = obj
    for m in re.finditer(r"([^\.\[\]]+)|\[(\d+)\]", p):
        key, idx_s = m.group(1), m.group(2)
        if key is not None:
            if isinstance(cur, dict) and key in cur:
                cur = cur[key]
            elif isinstance(cur, (list, tuple)) and key.isdigit() and int(key) < len(cur):
                cur = cur[int(key)]
            else:
                return _MISSING
        else:
            idx = int(idx_s)
            if isinstance(cur, (list, tuple)) and 0 <= idx < len(cur):
                cur = cur[idx]
            else:
                return _MISSING
    return cur


def _encode_multipart(multipart_cfg: dict[str, Any]) -> tuple[bytes, str]:
    """零依赖构建 RFC 7578 multipart/form-data 请求体。"""
    boundary = f"----scptest-{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    fields = multipart_cfg.get("fields") or {}
    if isinstance(fields, dict):
        for k, v in fields.items():
            chunks.append(f"--{boundary}\r\n".encode("utf-8"))
            chunks.append(f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode("utf-8"))
            chunks.append(str(v).encode("utf-8"))
            chunks.append(b"\r\n")

    files = multipart_cfg.get("files") or {}
    if isinstance(files, dict):
        for field_name, fspec in files.items():
            if not isinstance(fspec, dict):
                continue
            filename = str(fspec.get("filename") or "upload.bin")
            ctype = str(fspec.get("content_type") or "application/octet-stream")
            if fspec.get("content_base64") is not None:
                fbytes = base64.b64decode(str(fspec["content_base64"]))
            elif fspec.get("path"):
                fbytes = Path(str(fspec["path"])).read_bytes()
            elif isinstance(fspec.get("content"), (bytes, bytearray)):
                fbytes = bytes(fspec["content"])
            else:
                fbytes = str(fspec.get("content") or "").encode("utf-8")
            chunks.append(f"--{boundary}\r\n".encode("utf-8"))
            chunks.append(
                f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'.encode("utf-8")
            )
            chunks.append(f"Content-Type: {ctype}\r\n\r\n".encode("utf-8"))
            chunks.append(fbytes)
            chunks.append(b"\r\n")

    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


class HttpResource(ResourcePlugin):
    resource_type = "http"
    display_name = "HTTP/REST 服务"
    description = "通用纯软件 Web/API 服务测试目标"
    config_schema = {
        "type": "object",
        "properties": {
            "base_url": {"type": "string", "title": "基础 URL"},
            "timeout": {"type": "number", "title": "超时(秒)", "default": 5.0},
            "headers": {"type": "object", "title": "默认请求头"},
            "artifact_dir": {"type": "string", "title": "响应体落盘沙箱目录（默认 runs/）"},
            "allow_external_save": {"type": "boolean", "title": "是否允许写到沙箱目录外", "default": False},
        },
        "required": ["base_url"],
    }

    def __init__(self) -> None:
        self.base_url: str = ""
        self.timeout: float = 5.0
        self.headers: dict[str, str] = {}
        self.artifact_dir: Path = default_root_dir() / "runs"
        self.allow_external_save: bool = False

    def connect(self, config: dict[str, Any]) -> None:
        self.base_url = str(config.get("base_url") or "").rstrip("/")
        self.timeout = float(config.get("timeout", 5.0))
        self.headers = dict(config.get("headers") or {})
        self.artifact_dir = Path(str(config["artifact_dir"])).resolve() if config.get("artifact_dir") else (default_root_dir() / "runs").resolve()
        self.allow_external_save = bool(config.get("allow_external_save", False))

    def disconnect(self) -> None:
        pass

    def identity(self) -> dict[str, Any]:
        return {"resource_type": "http", "base_url": self.base_url}

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        headers: dict[str, str] | None = None,
        *,
        multipart: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = path if path.startswith(("http://", "https://")) else f"{self.base_url}/{path.lstrip('/')}"
        req_headers = {**self.headers, **(headers or {})}
        data: bytes | None = None
        if multipart is not None:
            data, m_ctype = _encode_multipart(multipart)
            req_headers["Content-Type"] = m_ctype
        elif body is not None:
            if isinstance(body, (bytes, bytearray)):
                data = bytes(body)
            elif isinstance(body, (dict, list)):
                data = json.dumps(body).encode("utf-8")
                req_headers.setdefault("Content-Type", "application/json")
            else:
                data = str(body).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=req_headers, method=method.upper())
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw_bytes = resp.read()
                raw = raw_bytes.decode("utf-8", errors="replace")
                return {
                    "status": resp.status,
                    "body": raw,
                    "raw_bytes": raw_bytes,
                    "headers": dict(resp.headers.items()),
                    "duration_ms": (time.perf_counter() - t0) * 1000.0,
                    "ok": True,
                }
        except urllib.error.HTTPError as e:
            raw_bytes = e.read() if e.fp else b""
            raw = raw_bytes.decode("utf-8", errors="replace")
            return {
                "status": e.code,
                "body": raw,
                "raw_bytes": raw_bytes,
                "headers": dict(e.headers.items()) if e.headers else {},
                "duration_ms": (time.perf_counter() - t0) * 1000.0,
                "ok": True,
            }
        except Exception as e:
            return {
                "status": 0,
                "body": "",
                "raw_bytes": b"",
                "headers": {},
                "error": str(e),
                "duration_ms": (time.perf_counter() - t0) * 1000.0,
                "ok": False,
            }


class HttpRequestStep(StepPlugin):
    action = "http.request"
    group = "HTTP 接口"
    label = "HTTP 请求"
    color = "#2563eb"
    lane = "channel"
    required_resource = "http"
    params_schema = {
        "type": "object",
        "properties": {
            "method": {"type": "string", "title": "方法", "default": "GET", "enum": ["GET", "POST", "PUT", "DELETE", "PATCH"]},
            "path": {"type": "string", "title": "路径或完整 URL"},
            "headers": {"type": "object", "title": "请求头（可选）"},
            "body": {"title": "请求体（字符串或 JSON 对象）"},
            "body_base64": {"type": "string", "title": "二进制请求体（Base64）"},
            "json": {"title": "JSON 请求体（优先）"},
            "multipart": {"type": "object", "title": "multipart/form-data 上传配置"},
            "expect_status": {"title": "期望状态码（整数或数组）", "default": 200},
            "expect_contains": {"type": "string", "title": "响应体包含（可选）"},
            "expect_json": {"type": "object", "title": "期望 JSON 字段断言（path: val）"},
            "expect_json_schema": {"type": "object", "title": "响应体 JSON Schema 契约校验"},
            "expect_json_where": {"type": "array", "title": "数组过滤/不变量断言"},
            "expect_sha256": {"type": "string", "title": "期望响应字节 SHA-256（hex）"},
            "extract": {"type": "object", "title": "提取 JSON 字段到变量（var: path）"},
            "extract_headers": {"type": "object", "title": "提取响应头到变量（var: header）"},
            "extract_status": {"type": "string", "title": "提取 HTTP 状态码到变量"},
            "extract_sha256": {"type": "string", "title": "提取响应字节 SHA-256 到变量"},
            "binary": {"type": "boolean", "title": "按二进制模式记录摘要", "default": False},
            "save_body_to": {"type": "string", "title": "将原始响应字节保存到文件"},
        },
        "required": ["path"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        res: HttpResource = ctx.get_resource(params.get("resource"))
        method = str(params.get("method") or "GET").upper()
        path = str(params.get("path") or "/")

        multipart_cfg = params.get("multipart") if isinstance(params.get("multipart"), dict) else None
        if multipart_cfg is not None:
            body: Any = None
        elif params.get("json") is not None:
            body = params["json"]
        elif params.get("body_base64") is not None:
            body = base64.b64decode(str(params["body_base64"]))
        else:
            body = params.get("body")

        expect_raw = params.get("expect_status", 200)
        allowed_statuses = [int(x) for x in expect_raw] if isinstance(expect_raw, (list, tuple)) else [int(expect_raw)]
        expect_contains = str(params.get("expect_contains") or "")
        expect_json = params.get("expect_json") or {}
        expect_json_schema = params.get("expect_json_schema") or None
        expect_json_where = params.get("expect_json_where") or []
        expect_sha256 = str(params.get("expect_sha256") or "").strip().lower()
        extract = params.get("extract") or {}
        extract_headers = params.get("extract_headers") or {}
        extract_status = str(params.get("extract_status") or "").strip()
        extract_sha256 = str(params.get("extract_sha256") or "").strip()
        is_binary = bool(params.get("binary", False))
        save_body_to = str(params.get("save_body_to") or "").strip()

        # save_body_to 路径沙箱校验（在发请求前拒绝越界路径）
        save_target: Path | None = None
        if save_body_to:
            raw_t = Path(save_body_to)
            sandbox = getattr(res, "artifact_dir", default_root_dir() / "runs").resolve()
            allow_ext = bool(getattr(res, "allow_external_save", False))
            candidate = raw_t.resolve() if raw_t.is_absolute() else (sandbox / raw_t).resolve()
            if not allow_ext and (candidate == sandbox or not candidate.is_relative_to(sandbox)):
                return StepResult(ok=False, passed=False, error=f"非法 save_body_to 路径（超出沙箱目录 {sandbox}）: {save_body_to!r}")
            save_target = candidate

        if multipart_cfg is not None:
            out = res.request(method, path, body=body, headers=params.get("headers"), multipart=multipart_cfg)
        else:
            out = res.request(method, path, body=body, headers=params.get("headers"))
        if not out.get("ok"):
            return StepResult(ok=False, passed=False, error=str(out.get("error", "请求失败")), duration_ms=out["duration_ms"])

        status = int(out["status"])
        raw_bytes: bytes = out.get("raw_bytes") or b""
        resp_body = str(out["body"])
        actual_sha256 = hashlib.sha256(raw_bytes).hexdigest()

        if save_target is not None:
            save_target.parent.mkdir(parents=True, exist_ok=True)
            save_target.write_bytes(raw_bytes)
        if extract_status:
            ctx.vars[extract_status] = status
        if extract_sha256:
            ctx.vars[extract_sha256] = actual_sha256

        status_ok = status in allowed_statuses
        body_ok = (not expect_contains) or (expect_contains in resp_body)
        sha_ok = (not expect_sha256) or (actual_sha256 == expect_sha256)

        parsed_json: Any = None
        if not is_binary and resp_body.strip().startswith(("{", "[")):
            try:
                parsed_json = json.loads(resp_body)
            except Exception:
                parsed_json = None

        err = ""
        if not status_ok:
            exp_s = allowed_statuses[0] if len(allowed_statuses) == 1 else allowed_statuses
            err = f"状态码期望 {exp_s}，实际 {status}: {resp_body[:160]}"
        elif not body_ok:
            err = f"响应体未包含 '{expect_contains}'"
        elif not sha_ok:
            err = f"SHA-256 期望 {expect_sha256}，实际 {actual_sha256}"

        json_ok = True
        if isinstance(expect_json, dict) and expect_json:
            if parsed_json is None:
                json_ok = False
                if not err:
                    err = "期望 JSON 字段断言但响应体不是合法 JSON"
            else:
                for jpath, exp_val in expect_json.items():
                    got = _resolve_json_path(parsed_json, str(jpath))
                    if got is _MISSING or got != exp_val:
                        json_ok = False
                        if not err:
                            err = f"JSON 字段 '{jpath}' 期望 {exp_val!r}，实际 {'<缺失>' if got is _MISSING else repr(got)}"
                        break

        if json_ok and isinstance(expect_json_schema, dict) and expect_json_schema:
            if parsed_json is None:
                json_ok = False
                if not err:
                    err = "JSON Schema 校验失败: 响应体不是合法 JSON"
            else:
                serr = validate_json_schema(parsed_json, expect_json_schema)
                if serr:
                    json_ok = False
                    if not err:
                        err = f"JSON Schema 校验失败: {serr}"

        if json_ok and isinstance(expect_json_where, list) and expect_json_where:
            if parsed_json is None:
                json_ok = False
                if not err:
                    err = "数组过滤断言失败: 响应体不是合法 JSON"
            else:
                for rule in expect_json_where:
                    if not isinstance(rule, dict):
                        continue
                    rpath = str(rule.get("path") or "")
                    arr = _resolve_json_path(parsed_json, rpath) if rpath else parsed_json
                    if not isinstance(arr, list):
                        json_ok = False
                        if not err:
                            err = f"数组断言失败: 路径 '{rpath or '$'}' 不是数组"
                        break
                    if "min_len" in rule and len(arr) < int(rule["min_len"]):
                        json_ok = False
                        if not err:
                            err = f"数组 '{rpath or '$'}' 长度 {len(arr)} < min_len {rule['min_len']}"
                        break
                    if "max_len" in rule and len(arr) > int(rule["max_len"]):
                        json_ok = False
                        if not err:
                            err = f"数组 '{rpath or '$'}' 长度 {len(arr)} > max_len {rule['max_len']}"
                        break
                    if isinstance(rule.get("any"), dict):
                        want = rule["any"]
                        matched = any(
                            isinstance(elem, dict) and all(_resolve_json_path(elem, str(wk)) == wv for wk, wv in want.items())
                            for elem in arr
                        )
                        if not matched:
                            json_ok = False
                            if not err:
                                err = f"数组 '{rpath or '$'}' 未找到满足 {want} 的元素"
                            break
                    if isinstance(rule.get("all"), dict):
                        want = rule["all"]
                        ok_all = all(
                            isinstance(elem, dict) and all(
                                (_resolve_json_path(elem, str(wk)) not in (_MISSING, None, "") if wv == "__not_empty__" else _resolve_json_path(elem, str(wk)) == wv)
                                for wk, wv in want.items()
                            )
                            for elem in arr
                        )
                        if not ok_all:
                            json_ok = False
                            if not err:
                                err = f"数组 '{rpath or '$'}' 存在不满足 {want} 的元素"
                            break
                    inc_field = rule.get("strictly_increasing")
                    if inc_field:
                        prev_num = None
                        for idx_e, elem in enumerate(arr):
                            cur_v = _resolve_json_path(elem, str(inc_field)) if isinstance(elem, dict) else _MISSING
                            if not isinstance(cur_v, (int, float)):
                                json_ok = False
                                if not err:
                                    err = f"数组 '{rpath or '$'}[{idx_e}].{inc_field}' 不是数值: {cur_v!r}"
                                break
                            if prev_num is not None and cur_v <= prev_num:
                                json_ok = False
                                if not err:
                                    err = f"数组 '{rpath or '$'}' 的 '{inc_field}' 非严格递增: [{idx_e}] {prev_num} -> {cur_v}"
                                break
                            prev_num = cur_v
                        if not json_ok:
                            break

        extracted: dict[str, Any] = {}
        extract_ok = True
        if isinstance(extract, dict) and extract and status_ok:
            if parsed_json is None:
                extract_ok = False
                if not err:
                    err = "提取 JSON 字段失败: 响应体不是合法 JSON"
            else:
                for var_name, jpath in extract.items():
                    got = _resolve_json_path(parsed_json, str(jpath))
                    if got is _MISSING:
                        extract_ok = False
                        if not err:
                            err = f"提取 JSON 字段失败: 响应中不存在路径 '{jpath}' (目标变量 '{var_name}')"
                        break
                    ctx.vars[str(var_name)] = got
                    extracted[str(var_name)] = got

        resp_headers = out.get("headers") or {}
        if isinstance(extract_headers, dict) and extract_headers and status_ok:
            lower_hdrs = {str(k).lower(): v for k, v in resp_headers.items()}
            for var_name, hdr_name in extract_headers.items():
                lk = str(hdr_name).lower()
                if lk not in lower_hdrs:
                    extract_ok = False
                    if not err:
                        err = f"提取响应头失败: 不存在 '{hdr_name}' (目标变量 '{var_name}')"
                    break
                ctx.vars[str(var_name)] = lower_hdrs[lk]
                extracted[str(var_name)] = lower_hdrs[lk]

        passed = status_ok and body_ok and sha_ok and json_ok and extract_ok
        meta: dict[str, Any] = {
            "status_code": status,
            "bytes": len(raw_bytes),
            "sha256": actual_sha256,
            "resp_headers": resp_headers,
        }
        if extracted:
            meta["extracted_keys"] = sorted(extracted.keys())
        if save_body_to:
            meta["saved_body_to"] = save_body_to

        actual_preview = (
            f"{status} <binary {len(raw_bytes)}B sha256={actual_sha256[:12]}>"
            if is_binary
            else f"{status} {resp_body[:140]}"
        )
        return StepResult(
            ok=True,
            passed=passed,
            actual=actual_preview,
            error=err,
            duration_ms=float(out["duration_ms"]),
            output_var=actual_sha256 if is_binary else resp_body,
            metrics={"status_code": status, "latency_ms": round(float(out["duration_ms"]), 2), "bytes": len(raw_bytes)},
            measurements=[
                Metric(name="http_latency", value=round(float(out["duration_ms"]), 2), unit="ms", passed=True),
                Metric(name="http_status", value=status, passed=status_ok),
            ],
            meta=meta,
        )


class OpenApiImporter(ImporterPlugin):
    importer_id = "openapi"
    display_name = "OpenAPI / Swagger 规范"
    extensions = [".openapi.json", ".openapi.yaml", ".swagger.json", ".yaml", ".yml", ".json"]

    def can_import(self, filename: str, raw: bytes) -> bool:
        lower = filename.lower()
        if not any(lower.endswith(ext.lower()) for ext in self.extensions):
            return False
        text = raw[:65536].decode("utf-8", errors="ignore")
        if ("openapi" in text or "swagger" in text) and ("paths" in text):
            return True
        if len(raw) > 65536:
            full = raw.decode("utf-8", errors="ignore")
            return ("openapi" in full or "swagger" in full) and ("paths" in full)
        return False

    def parse(self, filename: str, raw: bytes, **options: Any) -> list[dict[str, Any]]:
        text = raw.decode("utf-8", errors="replace")
        spec = json.loads(text) if filename.lower().endswith(".json") else (yaml.safe_load(text) or {})
        paths = spec.get("paths") or {}
        items: list[dict[str, Any]] = []
        for path, methods in paths.items():
            if not isinstance(methods, dict):
                continue
            for method, op in methods.items():
                if method.lower() not in ("get", "post", "put", "delete", "patch"):
                    continue
                op = op or {}
                tags = op.get("tags") or ["default"]
                items.append({
                    "alias": f"{method.lower()}.{path.strip('/').replace('/', '_') or 'root'}",
                    "section": str(tags[0]),
                    "component": method.upper(),
                    "attr": path,
                    "type": "http",
                    "default": str(op.get("summary") or op.get("operationId") or ""),
                })
        return items


PACK_META = {
    "id": "http",
    "name": "HTTP / REST 接口",
    "description": "REST 请求、multipart 上传、SHA-256 校验、JSON Schema 与 OpenAPI 导入",
    "order": 10,
}


def register(registry: PluginRegistry) -> None:
    registry.register_resource(HttpResource)
    registry.register_step(HttpRequestStep())
    registry.register_importer(OpenApiImporter())
