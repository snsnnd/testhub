# -*- coding: utf-8 -*-
"""
TCP 18066 二进制协议驱动（带原始 tx/rx hex 留痕与 0x001F 日志收集）

已与真机 (MS1020 V2.8.25.t / MS1015 V2.8.25.b / MS1010 V2.8.25.t) 及 MGDev_SCP.dll 完全对齐：
  header = struct.pack("<IHHI", total_len, msg_type, ver, seq)
  - 0x0001 (ver=0) -> 0x0081: GetComponentTree (拉取组件树)
  - 0x0002 (ver=1) -> 0x0082: GetComponentAttrInfo (拉取组件属性定义)
  - 0x0003 (ver=1) -> 0x0083: GetAttrInfo (拉取单属性元信息/类型/枚举)
  - 0x0004 (ver=1) -> 0x0084: GetAttrVal (读属性显示值；成功 body[:16]=(len,4,w,h)；失败 len=12 ver=0)
  - 0x0005 (ver=1) -> 0x0085: GetAttrRealVal (读属性真实值)
  - 0x0006 (ver=1) -> 0x0086: GetAttributeLink (读属性链接)
  - 0x0007 (ver=1) -> 0x0087: SetAttributeVal (写属性；comp\\0attr\\0val\\0；真机 ACK len=12 ver=0 seq=0)
  - 0x000E (ver=1) -> 0x008E: ComponentCommand (组件命令)
  - 0x001F (ver=1): 设备主动日志帧 (16B HGBD 日志头 + GB18030 字符串)
  - 0x00F0 -> 0x00F1: 仅 Mock 模拟辅助通道（power_cycle / check_led / telemetry / trigger），不与真机命令字冲突
"""
from __future__ import annotations

import json
import re
import socket
import struct
import time
import zlib
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[3]
USER_PARAMS_FILE = ROOT_DIR / "data" / "user_params.json"

MSG_GET_TREE_REQ = 0x0001
MSG_GET_TREE_RESP = 0x0081
MSG_GET_COMP_ATTRS_REQ = 0x0002
MSG_GET_COMP_ATTRS_RESP = 0x0082
MSG_GET_ATTR_INFO_REQ = 0x0003
MSG_GET_ATTR_INFO_RESP = 0x0083
MSG_GET_ATTR_REQ = 0x0004
MSG_GET_ATTR_RESP = 0x0084
MSG_GET_ATTR_REAL_REQ = 0x0005
MSG_GET_ATTR_REAL_RESP = 0x0085
MSG_GET_ATTR_LINK_REQ = 0x0006
MSG_GET_ATTR_LINK_RESP = 0x0086
MSG_SET_ATTR_REQ = 0x0007
MSG_SET_ATTR_RESP = 0x0087
MSG_GET_INSPECTOR_REQ = 0x000A
MSG_GET_INSPECTOR_RESP = 0x008A
MSG_GET_SLOT_REQ = 0x000D
MSG_GET_SLOT_RESP = 0x008D
MSG_COMP_CMD_REQ = 0x000E
MSG_COMP_CMD_RESP = 0x008E
SUB_CMD_GET_IMAGE = 0x0130
SUB_CMD_LIST_FILES = 0x00CC
MSG_ASYNC_LOG = 0x001F


def write_png(path: Path, width: int, height: int, pixels: bytes, bpp: int = 1) -> None:
    """零依赖写出 8-bit 灰度 (bpp=1) 或 RGB (bpp=3) PNG 图片。"""
    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    color_type = 0 if bpp == 1 else 2
    stride = width * bpp
    scanlines = bytearray()
    for y in range(height):
        scanlines.append(0)
        scanlines.extend(pixels[y * stride : (y + 1) * stride])
    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    raw_png = (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(bytes(scanlines), 6))
        + _chunk(b"IEND", b"")
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw_png)
# 仅 Mock 内置模拟动作使用的私有命令字，避免与真机 0x0005/0x0006 冲突
MSG_EXEC_REQ = 0x00F0
MSG_EXEC_RESP = 0x00F1


MAX_SCP_FRAME = 32 * 1024 * 1024


def pack_frame(msg_type: int, payload: bytes, ver: int = 1, seq: int = 1) -> bytes:
    total_len = 12 + len(payload)
    if total_len < 12 or total_len > MAX_SCP_FRAME:
        raise ValueError(f"SCP 帧长度超出范围: {total_len}")
    return struct.pack("<IHHI", total_len, msg_type, ver, seq) + payload


def recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("设备主动关闭了连接")
        buf.extend(chunk)
    return bytes(buf)


def parse_inspector_body(body: bytes) -> str:
    """解析 0x008A 应答体：真机为 <I len=32> + 12B 元数据 + GB18030 C 字符串（兼容纯文本）。"""
    if len(body) >= 16:
        rec_len = struct.unpack_from("<I", body, 0)[0]
        if 16 <= rec_len <= len(body):
            text = body[16:rec_len].split(b"\x00", 1)[0].decode("gb18030", errors="replace").strip()
            if text:
                return text
    return body.split(b"\x00", 1)[0].decode("gb18030", errors="replace").strip()


def parse_slot_info_body(body: bytes) -> dict[str, Any]:
    """解析 0x008D 应答体：连续定长头 TLV 记录（<I rec_len><H rec_type>... + GB18030 字符串）。"""
    records: list[dict[str, Any]] = []
    off = 0
    while off + 8 <= len(body):
        rec_len = struct.unpack_from("<I", body, off)[0]
        if rec_len < 8 or off + rec_len > len(body):
            break
        rec = body[off : off + rec_len]
        rec_type = struct.unpack_from("<H", rec, 4)[0]
        str_off = 8 if rec_type == 6 else 16
        text = ""
        if str_off < len(rec):
            text = rec[str_off:].split(b"\x00", 1)[0].decode("gb18030", errors="replace").strip()
        records.append({"type": rec_type, "len": rec_len, "value": text})
        off += rec_len

    if records and off == len(body):
        slots = [r["value"] for r in records if r["type"] in (5, 6) and r["value"]]
        comp = next((r["value"] for r in records if r["type"] == 1 and r["value"]), "")
        if slots:
            summary = f"{comp}: " + "; ".join(slots) if comp else "; ".join(slots)
        else:
            summary = "; ".join(r["value"] for r in records if r["value"])
        return {"summary": summary, "slots": slots, "records": records}

    text = body.split(b"\x00", 1)[0].decode("gb18030", errors="replace").strip()
    return {"summary": text, "slots": [text] if text else [], "records": []}


def load_param_entries() -> list[dict[str, str]]:
    """从 data/user_params.json 读取全部 20 组 / 168 项参数并生成稳定别名。"""
    if not USER_PARAMS_FILE.is_file():
        return []
    groups = json.loads(USER_PARAMS_FILE.read_text(encoding="utf-8"))
    items: list[dict[str, str]] = []
    used: set[str] = set()
    for grp in groups:
        comp = grp["component"]
        sec = grp["section"]
        m = re.search(r"-(\d+)$", sec)
        prefix = f"s{m.group(1)}" if m else "sys"
        for a in grp.get("attrs", []):
            aname = a["name"]
            clean = re.sub(r"[^0-9A-Za-z\u4e00-\u9fa5_]+", "_", aname).strip("_")
            base = f"{prefix}.{clean}"
            alias = base
            i = 2
            while alias in used:
                alias = f"{base}_{i}"
                i += 1
            used.add(alias)
            items.append({
                "alias": alias,
                "section": sec,
                "component": comp,
                "attr": aname,
                "default": str(a.get("default", "")),
                "type": str(a.get("type", "1")),
            })
    return items


def resolve_param(target: str, iface_items: list[dict[str, Any]] | None = None) -> tuple[str, str]:
    target = target.strip()
    entries = iface_items if iface_items is not None else load_param_entries()
    for it in entries:
        if it.get("alias") == target:
            return it["component"], it["attr"]
    # 兜底：匹配 "组件名.属性名"
    if "." in target:
        c, a = target.split(".", 1)
        return c.strip(), a.strip()
    # 若自定义接口库别名不同，回退到内置默认映射做二次查找
    if iface_items is not None:
        for it in load_param_entries():
            if it.get("alias") == target:
                return it["component"], it["attr"]
    raise KeyError(f"未找到参数映射: {target}")


class SCPClient:
    def __init__(self, host: str, port: int = 18066, timeout: float = 3.5, source_ip: str = ""):
        self.host = host
        self.port = int(port)
        self.timeout = timeout
        self.source_ip = source_ip.strip()
        self._sock: socket.socket | None = None
        self._seq = 1
        self.async_logs: list[str] = []

    def connect(self) -> None:
        self.close()
        src = (self.source_ip, 0) if self.source_ip else None
        sock = socket.create_connection((self.host, self.port), timeout=self.timeout, source_address=src)
        sock.settimeout(self.timeout)
        self._sock = sock

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None

    def __enter__(self) -> "SCPClient":
        self.connect()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _next_seq(self) -> int:
        s = self._seq
        self._seq = (self._seq + 1) & 0xFFFFFFFF or 1
        return s

    def _request(self, req_type: int, resp_type: int, payload: bytes, *, ver: int = 1) -> dict[str, Any]:
        if self._sock is None:
            self.connect()
        assert self._sock is not None
        seq = self._next_seq()
        tx = pack_frame(req_type, payload, ver=ver, seq=seq)
        t0 = time.perf_counter()
        self._sock.sendall(tx)
        discarded: list[dict[str, Any]] = []
        for _ in range(50):
            hdr = recv_exact(self._sock, 12)
            total_len, rtype, rver, rseq = struct.unpack("<IHHI", hdr)
            if total_len < 12 or total_len > MAX_SCP_FRAME:
                raise ValueError(f"异常帧长度: {total_len}")
            body = recv_exact(self._sock, total_len - 12) if total_len > 12 else b""
            if rtype == MSG_ASYNC_LOG:
                if len(body) >= 16 and body[:4] == b"HGBD":
                    _magic, _ilen, _lvl, _tick = struct.unpack("<4sIII", body[:16])
                    txt = body[16:].split(b"\x00", 1)[0].decode("gb18030", errors="replace").strip()
                else:
                    txt = body.split(b"\x00", 1)[0].decode("gb18030", errors="replace").strip()
                self.async_logs.append(f"[{time.strftime('%H:%M:%S')}] [0x001F] {txt}")
                continue
            if rtype == resp_type:
                # 真机成功响应通常固定返回 seq=0；ver=0 的 ACK/错误帧也可能复用 seq
                # 字段，因此只能对正常 ver>0 响应执行严格的事务关联。
                if rver > 0 and rseq not in (seq, 0):
                    discarded.append({"type": rtype, "seq": rseq, "ver": rver, "rx_hex": (hdr + body).hex()})
                    continue
                return {
                    "ok": True,
                    "seq": rseq,
                    "ver": rver,
                    "duration_ms": round((time.perf_counter() - t0) * 1000, 2),
                    "tx_hex": tx.hex(),
                    "rx_hex": (hdr + body).hex(),
                    "body": body,
                    "discarded_responses": discarded,
                    "mismatched_response_count": len(discarded),
                }
        raise TimeoutError(f"等待应答 0x{resp_type:04X} 超时")

    def get_attr(self, comp: str, attr: str) -> dict[str, Any]:
        log_before = len(self.async_logs)
        payload = comp.encode("gb18030") + b"\x00" + attr.encode("gb18030") + b"\x00"
        res = self._request(MSG_GET_ATTR_REQ, MSG_GET_ATTR_RESP, payload)
        body = res.pop("body")
        # 真机失败帧：total_len=12 (body 为空) 且 ver=0，seq 为错误码，具体原因通常经 0x001F 下发
        if len(body) == 0 or res.get("ver") == 0:
            err_logs = self.async_logs[log_before:]
            matched = [ln.split("[0x001F] ", 1)[-1] for ln in err_logs if attr in ln or comp in ln]
            reason = matched[-1] if matched else f"设备返回错误 (ver={res.get('ver')}, code={res.get('seq')})"
            return {**res, "ok": False, "status_code": res.get("seq", 1), "value": "", "error": reason}
        if len(body) < 16:
            return {**res, "ok": False, "error": f"应答体过短({len(body)})", "value": ""}
        w0, w1, w2, w3 = struct.unpack("<IIII", body[:16])
        val = body[16:].split(b"\x00", 1)[0].decode("gb18030", errors="replace").strip()
        # 兼容真机格式 (w0=body_len, w1=4, w2/w3 可能残留复用缓冲区字节) 与 Mock 格式 (w0=0)
        if w0 == len(body) or w0 == 0:
            img_size = f"{w2}x{w3}" if (1 <= w2 <= 16384 and 1 <= w3 <= 16384) else ""
            return {
                **res, "ok": True, "status_code": 0, "value": val, "error": "",
                "img_size": img_size,
            }
        return {**res, "ok": False, "status_code": w0, "value": val, "error": val or f"status={w0}"}

    def set_attr(self, comp: str, attr: str, value: str) -> dict[str, Any]:
        log_before = len(self.async_logs)
        payload = comp.encode("gb18030") + b"\x00" + attr.encode("gb18030") + b"\x00" + str(value).encode("gb18030") + b"\x00"
        res = self._request(MSG_SET_ATTR_REQ, MSG_SET_ATTR_RESP, payload)
        body = res.pop("body")
        # 真机 0x0087 格式：ACK 固定 12 字节头 (body 为空)，ver=0；
        # 注意真机复用响应缓冲区，头部 seq 字段可能残留非零字节（如 0x01010000，且同连接 0x0083/0x0084/0x0085 亦相同），
        # 并非错误码；写入拒绝原因经 0x001F 推送。
        if len(body) == 0:
            err_logs = self.async_logs[log_before:]
            err_hits = [
                ln.split("[0x001F] ", 1)[-1]
                for ln in err_logs
                if "GetAttrVal" not in ln
                and any(k in ln for k in ("不在枚举", "找不到", "失败", "越界", "非法", "错误"))
                and (attr in ln or comp in ln or "范围" in ln)
            ]
            if err_hits:
                return {**res, "ok": False, "status_code": 1, "value": "", "error": err_hits[-1]}
            return {**res, "ok": True, "status_code": 0, "value": str(value), "error": ""}
        if len(body) < 4:
            return {**res, "ok": False, "error": f"应答体过短({len(body)})", "value": ""}
        code = struct.unpack("<I", body[:4])[0]
        msg = body[4:].split(b"\x00", 1)[0].decode("gb18030", errors="replace").strip()
        return {**res, "ok": code == 0, "status_code": code, "value": msg, "error": "" if code == 0 else msg}

    def get_component_tree(self) -> dict[str, Any]:
        """0x0001 (ver=0) -> 0x0081 读取完整组件树。"""
        res = self._request(MSG_GET_TREE_REQ, MSG_GET_TREE_RESP, b"", ver=0)
        body = res.pop("body")
        return {**res, "ok": len(body) > 0, "body_len": len(body), "body": body}

    def get_component_attrs(self, comp: str) -> dict[str, Any]:
        """0x0002 -> 0x0082 读取组件属性定义列表。"""
        payload = str(comp).encode("gb18030") + b"\x00"
        res = self._request(MSG_GET_COMP_ATTRS_REQ, MSG_GET_COMP_ATTRS_RESP, payload)
        body = res.pop("body")
        strings = [p.decode("gb18030", errors="replace") for p in body.split(b"\x00") if p]
        return {**res, "ok": len(body) > 0, "strings": strings, "body": body}

    def get_attr_link(self, comp: str, attr: str) -> dict[str, Any]:
        """0x0006 -> 0x0086 读取属性链接关系（无链接时返回空体）。"""
        payload = str(comp).encode("gb18030") + b"\x00" + str(attr).encode("gb18030") + b"\x00"
        res = self._request(MSG_GET_ATTR_LINK_REQ, MSG_GET_ATTR_LINK_RESP, payload)
        body = res.pop("body")
        text = body.split(b"\x00", 1)[0].decode("gb18030", errors="replace").strip()
        return {**res, "ok": True, "value": text, "body_len": len(body), "body": body}

    def get_inspector_by_image_obj(self, obj: str) -> dict[str, Any]:
        """0x000A -> 0x008A 按图像对象查所属检测器组件。"""
        payload = str(obj).encode("gb18030") + b"\x00"
        res = self._request(MSG_GET_INSPECTOR_REQ, MSG_GET_INSPECTOR_RESP, payload)
        body = res.pop("body")
        text = parse_inspector_body(body)
        return {**res, "ok": bool(text), "value": text, "body": body}

    def get_slot_info(self, comp: str) -> dict[str, Any]:
        """0x000D -> 0x008D 读取组件槽位信息。"""
        payload = str(comp).encode("gb18030") + b"\x00"
        res = self._request(MSG_GET_SLOT_REQ, MSG_GET_SLOT_RESP, payload)
        body = res.pop("body")
        parsed = parse_slot_info_body(body)
        return {**res, "ok": True, "value": parsed["summary"], "slots": parsed["slots"], "records": parsed["records"], "body": body}

    def list_device_files(self, path: str, comp: str = "组件管理器") -> dict[str, Any]:
        """0x000E sub_cmd=0x0CC 列出设备目录文件（分号分隔）。"""
        extra = str(path).encode("gb18030") + b"\x00"
        res = self.comp_command(comp, SUB_CMD_LIST_FILES, extra)
        body = res.pop("body")
        text = body.split(b"\x00", 1)[0].decode("gb18030", errors="replace").strip()
        files = [x for x in text.split(";") if x]
        return {**res, "ok": bool(res.get("ok")), "value": text, "files": files, "body": body}

    def comp_command(self, comp: str, sub_cmd: int, extra: bytes = b"") -> dict[str, Any]:
        """发送真实 0x000E ComponentCommand（sub_cmd 位于头部 seq 字段）。"""
        if self._sock is None:
            self.connect()
        assert self._sock is not None
        payload = comp.encode("gb18030") + b"\x00" + extra
        tx = pack_frame(MSG_COMP_CMD_REQ, payload, ver=1, seq=sub_cmd)
        t0 = time.perf_counter()
        self._sock.sendall(tx)
        discarded: list[dict[str, Any]] = []
        for _ in range(50):
            hdr = recv_exact(self._sock, 12)
            total_len, rtype, rver, rseq = struct.unpack("<IHHI", hdr)
            if total_len < 12 or total_len > MAX_SCP_FRAME:
                raise ValueError(f"异常帧长度: {total_len}")
            body = recv_exact(self._sock, total_len - 12) if total_len > 12 else b""
            if rtype == MSG_ASYNC_LOG:
                if len(body) >= 16 and body[:4] == b"HGBD":
                    txt = body[16:].split(b"\x00", 1)[0].decode("gb18030", errors="replace").strip()
                else:
                    txt = body.split(b"\x00", 1)[0].decode("gb18030", errors="replace").strip()
                self.async_logs.append(f"[{time.strftime('%H:%M:%S')}] [0x001F] {txt}")
                continue
            if rtype == MSG_COMP_CMD_RESP:
                return {
                    "ok": rver != 0 and len(body) > 0,
                    "ver": rver,
                    "seq": rseq,
                    "duration_ms": round((time.perf_counter() - t0) * 1000, 2),
                    "tx_hex": tx.hex(),
                    "rx_len": total_len,
                    "body": body,
                    "discarded_responses": discarded,
                    "mismatched_response_count": len(discarded),
                }
        raise TimeoutError(f"等待 ComponentCommand 0x{sub_cmd:04X} 应答超时")

    def capture_image(self, inspector: str = "图像检测器-4", save_path: Path | None = None) -> dict[str, Any]:
        """从真机拉取当前帧像素（0x000E sub_cmd=0x0130 -> 0x008E，48B 头 + w*h*bpp 原始像素）。"""
        res = self.comp_command(inspector or "图像检测器-4", SUB_CMD_GET_IMAGE)
        body = res.pop("body")
        if not res["ok"] or len(body) < 48:
            return {**res, "ok": False, "error": f"获取图像失败（可能检测器暂无图像，len={len(body)}）"}
        width, height, bpp, data_len = struct.unpack("<IIII", body[8:24])
        if width <= 0 or height <= 0 or bpp not in (1, 3) or data_len <= 0 or len(body) < data_len:
            return {**res, "ok": False, "error": f"异常图像头: {width}x{height} bpp={bpp} data_len={data_len}"}
        pixels = body[len(body) - data_len : len(body)]
        out_path = ""
        if save_path is not None:
            write_png(Path(save_path), width, height, pixels, bpp=bpp)
            out_path = str(save_path)
        return {
            **res,
            "ok": True,
            "width": width,
            "height": height,
            "bpp": bpp,
            "bytes": data_len,
            "path": out_path,
            "error": "",
        }

    def exec_action(self, action: str, arg: str = "") -> dict[str, Any]:
        payload = action.encode("gb18030") + b"\x00" + arg.encode("gb18030") + b"\x00"
        res = self._request(MSG_EXEC_REQ, MSG_EXEC_RESP, payload)
        body = res.pop("body")
        if len(body) < 4:
            return {**res, "ok": False, "error": "应答体过短(<4)", "value": ""}
        code = struct.unpack("<I", body[:4])[0]
        msg = body[4:].split(b"\x00", 1)[0].decode("gb18030", errors="replace").strip()
        return {**res, "ok": code == 0, "status_code": code, "value": msg, "error": "" if code == 0 else msg}

    def snapshot_params(self) -> dict[str, str]:
        snap: dict[str, str] = {}
        for it in load_param_entries():
            try:
                r = self.get_attr(it["component"], it["attr"])
                if r.get("ok"):
                    snap[it["alias"]] = r["value"]
            except Exception:
                break
        return snap

    def read_identity(self) -> dict[str, str]:
        return {
            "model": self.get_attr("C语言脚本组件-1", "设备型号").get("value", ""),
            "fw_version": self.get_attr("C语言脚本组件-1", "当前固件版本号").get("value", ""),
            "device_id": self.get_attr("C语言脚本组件-1", "设备号").get("value", ""),
        }
