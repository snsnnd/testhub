# -*- coding: utf-8 -*-
"""ResourcePlugin backed by the persistent C++ Device Gateway (`th_gateway`)."""
from __future__ import annotations

from typing import Any

from scptest.core.contracts import ResourcePlugin

from .client import EmbeddedGatewayClient, GatewayError


class EmbeddedResource(ResourcePlugin):
    resource_type = "embedded"
    display_name = "嵌入式设备（C++ 网关）"
    description = "通过独立 C++ 四层网关进程（th_gateway）长连接操控嵌入式最小系统，支持并发多客户端复用与异步事件分流。"
    exclusive = False  # 网关会话层自带 seq 多路复用与线程安全锁

    config_schema = {
        "type": "object",
        "properties": {
            "gateway_host": {"type": "string", "title": "网关主机 IP", "default": "127.0.0.1"},
            "gateway_port": {"type": "integer", "title": "网关 IPC 端口", "default": 19100},
            "auth_token": {"type": "string", "title": "网关鉴权 Token（可选）", "default": ""},
            "session_id": {"type": "string", "title": "设备会话 ID", "default": "default"},
            "host": {"type": "string", "title": "目标设备 IP"},
            "port": {"type": "integer", "title": "目标设备端口"},
            "source_ip": {"type": "string", "title": "绑定源网卡 IP（双网卡可选）", "default": ""},
            "timeout_ms": {"type": "integer", "title": "默认 RPC 超时(ms)", "default": 3000},
            "auto_reconnect": {"type": "boolean", "title": "断线自动重连", "default": True},
            "close_session_on_disconnect": {
                "type": "boolean",
                "title": "Run 结束时关闭网关设备会话（默认否，保持长连接）",
                "default": False,
            },
        },
        "required": ["gateway_host", "gateway_port", "host", "port"],
    }

    def __init__(self) -> None:
        self.client: EmbeddedGatewayClient | None = None
        self.session_id: str = "default"
        self.host: str = ""
        self.port: int = 0
        self.source_ip: str = ""
        self.default_timeout_ms: int = 3000
        self._close_session_on_disconnect: bool = False
        self._cancel_token: Any = None

    def connect(self, config: dict[str, Any]) -> None:
        gw_host = str(config.get("gateway_host") or "").strip()
        gw_port = int(config.get("gateway_port") or 0)
        dev_host = str(config.get("host") or "").strip()
        dev_port = int(config.get("port") or 0)
        if not gw_host or gw_port <= 0:
            raise ValueError("缺少有效的 gateway_host / gateway_port")
        if not dev_host or dev_port <= 0:
            raise ValueError("缺少有效的目标设备 host / port")

        self.session_id = str(config.get("session_id") or "default").strip() or "default"
        self.host = dev_host
        self.port = dev_port
        self.source_ip = str(config.get("source_ip") or "").strip()
        self.default_timeout_ms = max(200, int(config.get("timeout_ms") or 3000))
        self._close_session_on_disconnect = bool(config.get("close_session_on_disconnect", False))

        client = EmbeddedGatewayClient(
            gw_host,
            gw_port,
            auth_token=str(config.get("auth_token") or ""),
            timeout_s=max(2.0, self.default_timeout_ms / 1000.0 + 1.5),
        )
        client.connect()
        client.call(
            "session.open",
            {
                "session_id": self.session_id,
                "host": self.host,
                "port": self.port,
                "source_ip": self.source_ip,
                "auto_reconnect": bool(config.get("auto_reconnect", True)),
                "reuse": True,
                "connect_timeout_ms": max(500, self.default_timeout_ms),
            },
        )
        self.client = client

    def disconnect(self) -> None:
        if self.client is not None:
            if self._close_session_on_disconnect:
                try:
                    self.client.call("session.close", {"session_id": self.session_id})
                except Exception:
                    pass
            self.client.close()
            self.client = None

    def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_ms: int | None = None,
    ) -> dict[str, Any]:
        if self.client is None:
            raise GatewayError("嵌入式资源尚未连接到网关", code="DISCONNECTED")
        t_ms = int(timeout_ms if timeout_ms is not None else self.default_timeout_ms)
        merged = {"session_id": self.session_id, "timeout_ms": t_ms}
        if params:
            merged.update(params)
        return self.client.call(method, merged, timeout_s=max(0.5, t_ms / 1000.0))

    def identity(self) -> dict[str, Any]:
        info: dict[str, Any] = {
            "resource_type": self.resource_type,
            "session_id": self.session_id,
            "host": self.host,
            "port": self.port,
        }
        try:
            res = self.request("device.info")
            dev = res.get("response") or {}
            if isinstance(dev, dict) and dev.get("ok"):
                for k in ("model", "fw_version", "hw_rev", "serial", "proto_version"):
                    if k in dev:
                        info[k] = dev[k]
        except Exception as exc:
            info["error"] = str(exc)
        return info

    def snapshot(self) -> dict[str, Any]:
        cancel = getattr(self, "_cancel_token", None)
        if cancel is not None and cancel.cancelled:
            return {}
        try:
            res = self.request("device.param_list")
            dev = res.get("response") or {}
            params = dev.get("params") if isinstance(dev, dict) else None
            if isinstance(params, dict):
                return dict(params)
        except Exception:
            pass
        return {}

    def restore(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        restored = 0
        failed: list[dict[str, Any]] = []
        if not snapshot:
            return {"restored": 0, "failed": []}
        cancel = getattr(self, "_cancel_token", None)
        for name, value in snapshot.items():
            if cancel is not None and cancel.cancelled:
                break
            try:
                res = self.request("device.param_set", {"name": str(name), "value": value})
                dev = res.get("response") or {}
                if isinstance(dev, dict) and dev.get("ok"):
                    restored += 1
                elif isinstance(dev, dict) and dev.get("code") == 4:
                    # 只读参数跳过
                    continue
                else:
                    failed.append({"name": name, "error": str(dev.get("error") or "restore rejected")})
            except Exception as exc:
                failed.append({"name": name, "error": str(exc)})
        return {"restored": restored, "failed": failed}

    def health_check(self) -> bool:
        try:
            res = self.request("device.ping", timeout_ms=1500)
            return bool((res.get("response") or {}).get("ok"))
        except Exception:
            return False

    def drain_logs(self) -> list[str]:
        lines: list[str] = []
        try:
            ev_res = self.request("device.events_drain", {"max_count": 100})
            for item in ev_res.get("events") or []:
                payload = item.get("payload") or {}
                if isinstance(payload, dict) and payload.get("msg"):
                    lvl = payload.get("level", "INFO")
                    lines.append(f"[EVT#{item.get('event_seq')} {lvl}] {payload['msg']}")
        except Exception:
            pass
        return lines

    def reset_on_timeout(self) -> None:
        # 网关会话层自带 seq 超时清理，无需暴力关闭整个常驻设备连接
        pass
