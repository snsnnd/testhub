# -*- coding: utf-8 -*-
"""ImporterPlugin converting embedded firmware SYS_SCHEMA JSON into TestHub interface items."""
from __future__ import annotations

import json
from typing import Any

from scptest.core.contracts import ImporterPlugin


class EmbeddedSchemaImporter(ImporterPlugin):
    importer_id = "embedded_schema"
    display_name = "嵌入式能力 Schema (JSON)"
    extensions = [".emb.json", ".json"]

    def can_import(self, filename: str, raw: bytes) -> bool:
        if not super().can_import(filename, raw):
            return False
        try:
            doc = json.loads(raw.decode("utf-8"))
        except Exception:
            return False
        return (
            isinstance(doc, dict)
            and isinstance(doc.get("params"), list)
            and isinstance(doc.get("ios"), list)
        )

    def parse(self, filename: str, raw: bytes, **options: Any) -> list[dict[str, Any]]:
        doc = json.loads(raw.decode("utf-8"))
        items: list[dict[str, Any]] = []
        for p in doc.get("params") or []:
            if not isinstance(p, dict) or not p.get("name"):
                continue
            name = str(p["name"])
            comp = str(p.get("component") or (name.split(".", 1)[0] if "." in name else "param"))
            attr = name.split(".", 1)[1] if "." in name else name
            ro = " [只读]" if p.get("readonly") else ""
            rng = ""
            if p.get("type") in ("int", "float") and ("min" in p or "max" in p):
                rng = f" ({p.get('min')}..{p.get('max')})"
            items.append({
                "alias": name,
                "category": "param",
                "component": comp,
                "attr": attr,
                "type": str(p.get("type") or "string"),
                "default": p.get("default"),
                "note": f"{p.get('description') or ''}{rng}{ro}".strip(),
            })
        for io in doc.get("ios") or []:
            if not isinstance(io, dict) or not io.get("name"):
                continue
            name = str(io["name"])
            kind = str(io.get("kind") or "gpio")
            ro = " [只读]" if io.get("readonly") else ""
            items.append({
                "alias": f"io.{name}",
                "category": f"io/{kind}",
                "component": "io",
                "attr": name,
                "type": "float" if kind == "adc" else ("int" if kind == "pwm" else "bool"),
                "default": 0,
                "note": f"{io.get('description') or ''} ({io.get('min', 0)}..{io.get('max', 1)}){ro}".strip(),
            })
        return items
