# -*- coding: utf-8 -*-
"""
Thin Python IPC client for the standalone C++ Device Gateway (`th_gateway`).
Zero framing/CRC/reconnect protocol logic lives here — all 4 layers reside in C++.
"""
from __future__ import annotations

import itertools
import json
import socket
import threading
from typing import Any


class GatewayError(RuntimeError):
    """Raised when the IPC transport or gateway returns an error."""

    def __init__(self, message: str, code: str = "ERROR") -> None:
        super().__init__(message)
        self.code = code


class EmbeddedGatewayClient:
    """Thread-safe JSON-Lines TCP client talking to `th_gateway`."""

    def __init__(
        self,
        gateway_host: str,
        gateway_port: int,
        *,
        auth_token: str = "",
        timeout_s: float = 5.0,
    ) -> None:
        self.gateway_host = str(gateway_host or "").strip()
        self.gateway_port = int(gateway_port)
        self.auth_token = str(auth_token or "")
        self.timeout_s = max(0.5, float(timeout_s))
        self._sock: socket.socket | None = None
        self._lock = threading.RLock()
        self._seq = itertools.count(1)
        self._buf = bytearray()

    def connect(self) -> None:
        with self._lock:
            self.close()
            if not self.gateway_host or not (1 <= self.gateway_port <= 65535):
                raise GatewayError("无效的网关地址或端口", code="BAD_CONFIG")
            sock = socket.create_connection((self.gateway_host, self.gateway_port), timeout=self.timeout_s)
            sock.settimeout(self.timeout_s)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self._sock = sock
            self._buf.clear()

    def close(self) -> None:
        with self._lock:
            if self._sock is not None:
                try:
                    self._sock.close()
                except Exception:
                    pass
                self._sock = None
            self._buf.clear()

    def is_connected(self) -> bool:
        with self._lock:
            return self._sock is not None

    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if self._sock is None:
                raise GatewayError("未连接到网关进程", code="DISCONNECTED")
            req_id = str(next(self._seq))
            payload: dict[str, Any] = {
                "id": req_id,
                "method": method,
                "params": dict(params or {}),
            }
            if self.auth_token:
                payload["token"] = self.auth_token
            wire = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")

            prev_timeout = self._sock.gettimeout()
            if timeout_s is not None and timeout_s > 0:
                self._sock.settimeout(max(0.2, float(timeout_s) + 1.0))
            try:
                self._sock.sendall(wire)
                line = self._readline()
            except OSError as exc:
                self.close()
                raise GatewayError(f"网关 IPC 通信失败: {exc}", code="IPC_ERROR") from exc
            finally:
                if self._sock is not None:
                    try:
                        self._sock.settimeout(prev_timeout)
                    except OSError:
                        pass

        try:
            resp = json.loads(line)
        except json.JSONDecodeError as exc:
            raise GatewayError(f"网关返回非法 JSON: {exc}", code="BAD_RESPONSE") from exc

        if not resp.get("ok"):
            raise GatewayError(str(resp.get("error") or "未知网关错误"), code=str(resp.get("code") or "ERROR"))
        data = resp.get("data")
        return data if isinstance(data, dict) else {"value": data}

    def _readline(self) -> str:
        assert self._sock is not None
        while True:
            idx = self._buf.find(b"\n")
            if idx != -1:
                raw = bytes(self._buf[:idx])
                del self._buf[: idx + 1]
                return raw.decode("utf-8", errors="replace").strip()
            chunk = self._sock.recv(4096)
            if not chunk:
                raise OSError("gateway closed connection")
            self._buf.extend(chunk)
