"""دورات العمل (draw.io): كل صفحة دورة، تتحول إلى قائمة خطوات وانتقالات."""
from __future__ import annotations

import base64
import html
import re
import urllib.parse
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path

from app.kb.arabic import normalize_text
from app.kb.model import Chunk, HandlerResult

_TAG = re.compile(r"<[^>]+>")


def _label(value: str | None) -> str:
    if not value:
        return ""
    text = html.unescape(value)
    text = re.sub(r"<br\s*/?>|</div>|</p>", " ", text, flags=re.I)
    return normalize_text(_TAG.sub("", text))


def _model(diagram: ET.Element) -> ET.Element | None:
    inline = diagram.find("mxGraphModel")
    if inline is not None:
        return inline
    payload = (diagram.text or "").strip()
    if not payload:
        return None
    raw = zlib.decompress(base64.b64decode(payload), -15).decode("utf-8")
    return ET.fromstring(urllib.parse.unquote(raw))


def handle(path: Path, rel: str, kind: str) -> HandlerResult:
    result = HandlerResult()
    root = ET.parse(str(path)).getroot()
    for diagram in root.iter("diagram"):
        name = normalize_text(diagram.get("name", "")) or "دورة بدون اسم"
        try:
            model = _model(diagram)
        except (ValueError, zlib.error, ET.ParseError) as exc:
            result.warnings.append(f"تعذّر فك الصفحة «{name}»: {exc}")
            continue
        if model is None:
            continue

        cells = list(model.iter("mxCell"))
        labels = {c.get("id"): _label(c.get("value")) for c in cells if c.get("vertex") == "1"}
        nodes = [t for t in labels.values() if t]
        edges = []
        for c in cells:
            if c.get("edge") != "1":
                continue
            src, dst = labels.get(c.get("source"), ""), labels.get(c.get("target"), "")
            if src and dst:
                cond = _label(c.get("value"))
                edges.append(f"{src} ← {dst}" + (f" ({cond})" if cond else ""))

        parts = []
        if edges:
            parts.append("الانتقالات:\n" + "\n".join(f"- {e}" for e in edges))
        parts.append("عناصر الدورة:\n" + "\n".join(f"- {n}" for n in nodes))
        result.chunks.append(
            Chunk(source=rel, kind=kind, title=name, text="\n\n".join(parts), section_path=[name],
                  meta={"nodes": len(nodes), "edges": len(edges)})
        )
    return result
