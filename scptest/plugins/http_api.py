# -*- coding: utf-8 -*-
"""
纯软件 HTTP/REST 插件（用于验证通用微内核跨领域能力，零新增第三方依赖）：
  - HttpResource    — 被测 HTTP 服务资源（支持 Mock 模式）
  - http.request    — 发送 HTTP 请求并断言状态码/响应体
  - OpenApiImporter — 解析 OpenAPI/Swagger JSON/YAML 生成统一接口定义
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any

import yaml

from ..core.contracts import ImporterPlugin, Metric, ResourcePlugin, StepPlugin, StepResult
from ..core.registry import PluginRegistry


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
        },
        "required": ["base_url"],
    }

    def __init__(self) -> None:
        self.base_url: str = ""
        self.timeout: float = 5.0
        self.headers: dict[str, str] = {}
        self.is_mock: bool = False

    def connect(self, config: dict[str, Any]) -> None:
        self.base_url = str(config.get("base_url") or "").rstrip("/")
        self.timeout = float(config.get("timeout", 5.0))
        self.headers = dict(config.get("headers") or {})

    def disconnect(self) -> None:
        pass

    def identity(self) -> dict[str, Any]:
        return {"resource_type": "http", "base_url": self.base_url, "mock": self.is_mock}

    def request(self, method: str, path: str, body: Any = None, headers: dict[str, str] | None = None) -> dict[str, Any]:
        url = path if path.startswith(("http://", "https://")) else f"{self.base_url}/{path.lstrip('/')}"
        req_headers = {**self.headers, **(headers or {})}
        data = None
        if body is not None:
            if isinstance(body, (dict, list)):
                data = json.dumps(body).encode("utf-8")
                req_headers.setdefault("Content-Type", "application/json")
            else:
                data = str(body).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=req_headers, method=method.upper())
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return {"status": resp.status, "body": raw, "duration_ms": (time.perf_counter() - t0) * 1000.0, "ok": True}
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace") if e.fp else ""
            return {"status": e.code, "body": raw, "duration_ms": (time.perf_counter() - t0) * 1000.0, "ok": True}
        except Exception as e:
            return {"status": 0, "body": "", "error": str(e), "duration_ms": (time.perf_counter() - t0) * 1000.0, "ok": False}


class MockHttpResource(HttpResource):
    def __init__(self, options: dict[str, Any] | None = None) -> None:
        super().__init__()
        self.is_mock = True
        self._routes: dict[str, dict[str, Any]] = dict((options or {}).get("routes") or {})

    def request(self, method: str, path: str, body: Any = None, headers: dict[str, str] | None = None) -> dict[str, Any]:
        key = f"{method.upper()} {path}"
        if key in self._routes:
            r = self._routes[key]
            return {"status": int(r.get("status", 200)), "body": str(r.get("body", "")), "duration_ms": 1.2, "ok": True}
        return {"status": 200, "body": json.dumps({"mock": True, "method": method.upper(), "path": path}), "duration_ms": 1.0, "ok": True}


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
            "body": {"type": "string", "title": "请求体（可选）"},
            "expect_status": {"type": "integer", "title": "期望状态码", "default": 200},
            "expect_contains": {"type": "string", "title": "响应体包含（可选）"},
        },
        "required": ["path"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        res: HttpResource = ctx.get_resource(params.get("resource"))
        method = str(params.get("method") or "GET").upper()
        path = str(params.get("path") or "/")
        body = params.get("body")
        expect_status = int(params.get("expect_status", 200))
        expect_contains = str(params.get("expect_contains") or "")

        out = res.request(method, path, body=body, headers=params.get("headers"))
        if not out.get("ok"):
            return StepResult(ok=False, passed=False, error=str(out.get("error", "请求失败")), duration_ms=out["duration_ms"])

        status = int(out["status"])
        resp_body = str(out["body"])
        status_ok = status == expect_status
        body_ok = (not expect_contains) or (expect_contains in resp_body)
        passed = status_ok and body_ok
        err = ""
        if not status_ok:
            err = f"状态码期望 {expect_status}，实际 {status}"
        elif not body_ok:
            err = f"响应体未包含 '{expect_contains}'"

        return StepResult(
            ok=True,
            passed=passed,
            actual=f"{status} {resp_body[:120]}",
            error=err,
            duration_ms=float(out["duration_ms"]),
            output_var=resp_body,
            metrics={"status_code": status, "latency_ms": round(float(out["duration_ms"]), 2)},
            measurements=[
                Metric(name="http_latency", value=round(float(out["duration_ms"]), 2), unit="ms", passed=True),
                Metric(name="http_status", value=status, passed=status_ok),
            ],
        )


class OpenApiImporter(ImporterPlugin):
    importer_id = "openapi"
    display_name = "OpenAPI / Swagger 规范"
    extensions = [".openapi.json", ".openapi.yaml", ".swagger.json", ".yaml", ".yml", ".json"]

    def can_import(self, filename: str, raw: bytes) -> bool:
        text = raw[:512].decode("utf-8", errors="ignore")
        return ("openapi" in text or "swagger" in text) and ("paths" in text)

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
                    "default": str(op.get("summary") or ""),
                })
        return items


def register(registry: PluginRegistry) -> None:
    registry.register_resource(HttpResource, mock_factory=MockHttpResource)
    registry.register_step(HttpRequestStep())
    registry.register_importer(OpenApiImporter())
