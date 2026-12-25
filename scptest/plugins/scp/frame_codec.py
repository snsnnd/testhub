# -*- coding: utf-8 -*-
"""TCP 18066 二进制报文解析器（GB18030），已对齐真机与 MGDev_SCP.dll 真实命令表。"""
from __future__ import annotations

import struct
from typing import Any

CMD_NAMES = {
    0x0001: "拉组件树 (GetComponentTree)",
    0x0081: "组件树应答 (GetComponentTreeResp)",
    0x0002: "拉组件属性 (GetComponentAttrInfo)",
    0x0082: "组件属性应答",
    0x0003: "属性元信息 (GetAttrInfo)",
    0x0083: "元信息应答 (GetAttrInfoResp)",
    0x0004: "读属性 (GetAttrVal)",
    0x0084: "读应答 (GetAttrValResp)",
    0x0005: "读真实值 (GetAttrRealVal)",
    0x0085: "真实值应答 (GetAttrRealValResp)",
    0x0006: "读属性链接 (GetAttributeLink)",
    0x0086: "链接应答",
    0x0007: "写属性 (SetAttributeVal)",
    0x0087: "写应答 (SetAttributeValResp)",
    0x0008: "写属性链接 (SetAttributeLink)",
    0x0009: "修改字符串列表 (ModifyStrList)",
    0x000B: "新增组件 (AddNewComponent)",
    0x000C: "删除组件 (DelComponent)",
    0x000D: "读槽位信息 (GetComponentSlotInfo)",
    0x000E: "组件命令 (ComponentCommand)",
    0x008E: "组件命令应答",
    0x001F: "设备主动日志 (AsyncLog)",
    0x00F0: "Mock 动作请求",
    0x00F1: "Mock 动作应答",
}


def decode_frame_hex(hex_str: str) -> dict[str, Any]:
    if not hex_str:
        return {"summary": "(无报文)", "fields": [], "valid": False, "errors": ["报文为空"]}
    try:
        raw = bytes.fromhex(hex_str)
    except ValueError:
        return {"summary": "(HEX 非法)", "fields": [], "valid": False, "errors": ["HEX 格式非法"]}
    if len(raw) < 12:
        return {"summary": f"帧过短 ({len(raw)} 字节)", "fields": [], "valid": False, "errors": ["实际长度小于 SCP 头部 12 字节"]}

    total_len, cmd, ver, seq = struct.unpack("<IHHI", raw[:12])
    errors: list[str] = []
    if total_len < 12:
        errors.append(f"声明帧长非法: {total_len}，必须至少为 12")
    elif total_len != len(raw):
        relation = "短缺" if total_len > len(raw) else "多出"
        errors.append(f"声明帧长 {total_len}B 与实际 {len(raw)}B 不一致（{relation} {abs(total_len - len(raw))}B）")
    body = raw[12:]
    cmd_label = CMD_NAMES.get(cmd, f"未知(0x{cmd:04X})")
    fields = [
        {"k": "帧长", "v": f"{total_len} B"},
        {"k": "命令", "v": f"0x{cmd:04X} {cmd_label}"},
        {"k": "版本", "v": str(ver)},
        {"k": "seq", "v": str(seq)},
    ]

    if cmd in (0x0003, 0x0004, 0x0005):
        parts = [p.decode("gb18030", errors="replace") for p in body.split(b"\x00") if p]
        if len(parts) >= 1:
            fields.append({"k": "组件", "v": parts[0]})
        if len(parts) >= 2:
            fields.append({"k": "属性", "v": parts[1]})
    elif cmd in (0x0084, 0x0085):
        if len(body) == 0 or ver == 0:
            fields.append({"k": "状态", "v": f"失败 (ver={ver}, code={seq})"})
        elif len(body) >= 16:
            w0, w1, w2, w3 = struct.unpack("<IIII", body[:16])
            val = body[16:].split(b"\x00", 1)[0].decode("gb18030", errors="replace")
            if w0 == len(body) or w0 == 0:
                fields.append({"k": "状态", "v": "成功"})
                if cmd == 0x0084 and w0 == len(body) and 1 <= w2 <= 16384 and 1 <= w3 <= 16384:
                    fields.append({"k": "图像尺寸", "v": f"{w2}×{w3}"})
            else:
                fields.append({"k": "状态", "v": f"{w0} (失败)"})
            fields.append({"k": "返回值", "v": val if val != "" else "(空)"})
    elif cmd == 0x001F:
        if len(body) >= 16 and body[:4] == b"HGBD":
            _m, ilen, lvl, tick = struct.unpack("<4sIII", body[:16])
            msg = body[16:].split(b"\x00", 1)[0].decode("gb18030", errors="replace")
            fields.append({"k": "日志头", "v": f"HGBD len={ilen} lvl={lvl} tick={tick}"})
            fields.append({"k": "消息", "v": msg})
        else:
            msg = body.split(b"\x00", 1)[0].decode("gb18030", errors="replace")
            fields.append({"k": "消息", "v": msg})
    elif cmd == 0x0007:
        parts = [p.decode("gb18030", errors="replace") for p in body.split(b"\x00")]
        if len(parts) >= 1 and parts[0]:
            fields.append({"k": "组件", "v": parts[0]})
        if len(parts) >= 2 and parts[1]:
            fields.append({"k": "属性", "v": parts[1]})
        if len(parts) >= 3:
            fields.append({"k": "写入值", "v": parts[2] if parts[2] != "" else "(空)"})
    elif cmd == 0x0087:
        if len(body) == 0:
            fields.append({"k": "状态", "v": "已确认 (ACK)"})
        elif len(body) >= 4:
            status = struct.unpack("<I", body[:4])[0]
            msg = body[4:].split(b"\x00", 1)[0].decode("gb18030", errors="replace")
            fields.append({"k": "状态", "v": f"{status} ({'成功' if status == 0 else '失败'})"})
            if msg:
                fields.append({"k": "消息", "v": msg})
    elif cmd == 0x00F1 and len(body) >= 4:
        status = struct.unpack("<I", body[:4])[0]
        msg = body[4:].split(b"\x00", 1)[0].decode("gb18030", errors="replace")
        fields.append({"k": "状态", "v": f"{status} ({'成功' if status == 0 else '失败'})"})
        if msg:
            fields.append({"k": "消息", "v": msg})
    elif cmd == 0x00F0:
        parts = [p.decode("gb18030", errors="replace") for p in body.split(b"\x00") if p]
        if parts:
            fields.append({"k": "动作", "v": parts[0]})
        if len(parts) >= 2:
            fields.append({"k": "参数", "v": parts[1]})

    if errors:
        fields.append({"k": "校验", "v": "; ".join(errors)})
    summary = " | ".join(f"{f['k']}={f['v']}" for f in fields)
    return {"summary": summary, "fields": fields, "valid": not errors, "errors": errors}
