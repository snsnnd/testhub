# -*- coding: utf-8 -*-
"""
浏览器端 E2E 插件（基于 Playwright，按需延迟导入，不影响微内核启动）：
  - BrowserResource      — 托管 Chromium/Firefox/WebKit 无头/有头浏览器页面
  - browser.goto         — 导航到 URL
  - browser.fill         — 输入表单文本
  - browser.click        — 点击元素
  - browser.assert_text  — 断言页面文本内容
  - browser.screenshot   — 抓取截图并以 PNG Attachment 落盘

安装依赖：uv pip install playwright && playwright install chromium
"""
from __future__ import annotations

import time
from typing import Any

from ...core.contracts import Attachment, ResourcePlugin, StepPlugin, StepResult
from ...core.registry import PluginRegistry


class BrowserResource(ResourcePlugin):
    resource_type = "browser"
    display_name = "浏览器 E2E (Playwright)"
    description = "Web 前端页面自动化测试资源（需安装 playwright）"
    exclusive = True
    config_schema = {
        "type": "object",
        "properties": {
            "base_url": {"type": "string", "title": "基础 URL", "default": ""},
            "browser": {"type": "string", "title": "浏览器引擎", "default": "chromium", "enum": ["chromium", "firefox", "webkit"]},
            "headless": {"type": "boolean", "title": "无头模式", "default": True},
            "timeout_ms": {"type": "integer", "title": "默认超时(ms)", "default": 10000},
        },
    }

    def __init__(self) -> None:
        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None
        self.page: Any = None
        self.base_url: str = ""
        self.browser_name: str = "chromium"

    def connect(self, config: dict[str, Any]) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RuntimeError(
                "未安装 playwright，请先执行: uv pip install playwright && playwright install chromium"
            ) from exc
        self.base_url = str(config.get("base_url") or "").rstrip("/")
        self.browser_name = str(config.get("browser") or "chromium")
        headless = bool(config.get("headless", True))
        timeout_ms = int(config.get("timeout_ms", 10000))
        self._pw = sync_playwright().start()
        launcher = getattr(self._pw, self.browser_name)
        self._browser = launcher.launch(headless=headless)
        self._context = self._browser.new_context()
        self.page = self._context.new_page()
        self.page.set_default_timeout(timeout_ms)

    def disconnect(self) -> None:
        for obj, method in ((self._context, "close"), (self._browser, "close"), (self._pw, "stop")):
            if obj is not None:
                try:
                    getattr(obj, method)()
                except Exception:
                    pass
        self.page = None
        self._context = None
        self._browser = None
        self._pw = None

    def identity(self) -> dict[str, Any]:
        return {"resource_type": "browser", "browser": self.browser_name, "base_url": self.base_url}

    def resolve_url(self, url: str) -> str:
        if url.startswith(("http://", "https://")):
            return url
        return f"{self.base_url}/{url.lstrip('/')}" if self.base_url else url


class BrowserGotoStep(StepPlugin):
    action = "browser.goto"
    group = "浏览器 E2E"
    label = "打开页面"
    color = "#7c3aed"
    lane = "channel"
    required_resource = "browser"
    params_schema = {
        "type": "object",
        "properties": {"url": {"type": "string", "title": "URL 或相对路径"}},
        "required": ["url"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        res: BrowserResource = ctx.get_resource(params.get("resource"))
        t0 = time.perf_counter()
        target = res.resolve_url(str(params["url"]))
        resp = res.page.goto(target)
        code = resp.status if resp else 0
        title = res.page.title()
        return StepResult(
            ok=True,
            passed=200 <= code < 400 or code == 0,
            actual=f"{code} {title}",
            duration_ms=(time.perf_counter() - t0) * 1000.0,
            output_var=title,
            meta={"url": target, "status": code},
        )


class BrowserFillStep(StepPlugin):
    action = "browser.fill"
    group = "浏览器 E2E"
    label = "填充输入框"
    color = "#7c3aed"
    lane = "channel"
    required_resource = "browser"
    params_schema = {
        "type": "object",
        "properties": {
            "selector": {"type": "string", "title": "CSS 选择器"},
            "value": {"type": "string", "title": "输入文本"},
        },
        "required": ["selector", "value"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        res: BrowserResource = ctx.get_resource(params.get("resource"))
        res.page.fill(str(params["selector"]), str(params["value"]))
        return StepResult(ok=True, passed=True, actual=f"filled {params['selector']}")


class BrowserClickStep(StepPlugin):
    action = "browser.click"
    group = "浏览器 E2E"
    label = "点击元素"
    color = "#7c3aed"
    lane = "channel"
    required_resource = "browser"
    params_schema = {
        "type": "object",
        "properties": {"selector": {"type": "string", "title": "CSS 选择器"}},
        "required": ["selector"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        res: BrowserResource = ctx.get_resource(params.get("resource"))
        res.page.click(str(params["selector"]))
        return StepResult(ok=True, passed=True, actual=f"clicked {params['selector']}")


class BrowserAssertTextStep(StepPlugin):
    action = "browser.assert_text"
    group = "浏览器 E2E"
    label = "断言页面文本"
    color = "#059669"
    lane = "channel"
    required_resource = "browser"
    params_schema = {
        "type": "object",
        "properties": {
            "selector": {"type": "string", "title": "CSS 选择器", "default": "body"},
            "contains": {"type": "string", "title": "期望包含文本"},
        },
        "required": ["contains"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        res: BrowserResource = ctx.get_resource(params.get("resource"))
        sel = str(params.get("selector") or "body")
        exp = str(params["contains"])
        txt = res.page.inner_text(sel)
        ok = exp in txt
        return StepResult(
            ok=True,
            passed=ok,
            actual=txt[:160],
            error="" if ok else f"元素 '{sel}' 文本未包含 '{exp}'",
            output_var=txt,
        )


class BrowserScreenshotStep(StepPlugin):
    action = "browser.screenshot"
    group = "浏览器 E2E"
    label = "页面截图"
    color = "#0891b2"
    lane = "channel"
    required_resource = "browser"
    params_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "附件名", "default": "page.png"},
            "full_page": {"type": "boolean", "title": "全页截图", "default": True},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        res: BrowserResource = ctx.get_resource(params.get("resource"))
        png = res.page.screenshot(full_page=bool(params.get("full_page", True)))
        name = str(params.get("name") or "page.png")
        return StepResult(
            ok=True,
            passed=True,
            actual=f"screenshot {len(png)} B",
            attachments=[Attachment(name=name, content_type="image/png", content=png)],
            metrics={"screenshot_bytes": len(png)},
        )


PACK_META = {
    "id": "browser",
    "name": "浏览器 E2E (Playwright)",
    "description": "Web 页面跳转、输入、点击、断言与截图（需安装 Playwright）",
    "order": 80,
}


def register(registry: PluginRegistry) -> None:
    registry.register_resource(BrowserResource)
    registry.register_step(BrowserGotoStep())
    registry.register_step(BrowserFillStep())
    registry.register_step(BrowserClickStep())
    registry.register_step(BrowserAssertTextStep())
    registry.register_step(BrowserScreenshotStep())
