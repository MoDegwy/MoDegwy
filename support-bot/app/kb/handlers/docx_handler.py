"""أدلة المستخدم (Word): تقسيم حسب العناوين، مع تحديد الدور وصور الشاشات لكل قسم."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn

from app.kb.arabic import normalize_text
from app.kb.model import Chunk, HandlerResult

# (?=\s|$): «مراجع الإيداع» دور، أما «مراجعة الطعن» فموضوع
_ROLE_START = re.compile(r"^(?:السادة\s+)?(رئيس|عضو|أعضاء|اعضاء|موظف|سكرتير|مراجع)(?=\s|$)")
_SKIP_TITLES = {"الفهرس", "المحتويات"}


def _clean_heading(text: str) -> str:
    text = normalize_text(text)
    return re.sub(r"\s*:?-?\s*$", "", text).strip(" :-")


def _role_from_heading(text: str) -> str | None:
    """«( موظف الإيداع)» أو «رئيس المفوضيين» أو «أعضاء المحكمة الإدارية :-» تعني بداية قسم دور جديد."""
    raw = normalize_text(text)
    if raw.startswith("(") and raw.rstrip(" :-").endswith(")"):
        return raw.strip(" :-()").strip()
    cleaned = _clean_heading(raw)
    if _ROLE_START.match(cleaned) and len(cleaned.split()) <= 6:
        return cleaned
    return None


def _is_heading(paragraph) -> bool:
    name = (paragraph.style.name or "").lower()
    return name.startswith("heading") or name == "title"


def _images(paragraph, doc, media: dict[str, bytes]) -> list[str]:
    names = []
    for blip in paragraph._p.iter(qn("a:blip")):
        rid = blip.get(qn("r:embed"))
        part = doc.part.related_parts.get(rid) if rid else None
        if part is None:
            continue
        blob = part.blob
        ext = Path(part.partname).suffix or ".png"
        name = hashlib.sha1(blob).hexdigest()[:16] + ext
        media[name] = blob
        names.append(name)
    return names


def handle(path: Path, rel: str, kind: str) -> HandlerResult:
    doc = Document(str(path))
    result = HandlerResult()
    role: str | None = None
    title: str | None = None
    lines: list[str] = []
    images: list[str] = []

    def flush():
        if title and title not in _SKIP_TITLES and (lines or images):
            result.chunks.append(
                Chunk(
                    source=rel,
                    kind=kind,
                    title=title,
                    text="\n".join(lines),
                    section_path=[p for p in (role, title) if p],
                    role=role,
                    images=list(images),
                )
            )

    for paragraph in doc.paragraphs:
        text = normalize_text(paragraph.text)
        if _is_heading(paragraph) and text:
            new_role = _role_from_heading(text)
            flush()
            lines, images = [], []
            if new_role:
                role, title = new_role, None
            else:
                title = _clean_heading(text)
            continue
        if text:
            lines.append(text)
        images.extend(_images(paragraph, doc, result.media))
    flush()

    if not result.chunks:
        result.warnings.append("لم يُعثر على عناوين في الملف؛ لم يُستخرج أي قسم.")
    return result
