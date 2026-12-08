"""المسارات الإجرائية والدراسات (PDF): صفحة لكل جزء، مع إعادة ترتيب النص العربي.

ملفات PDF الممسوحة ضوئيًّا (صور بلا نص) تُسجَّل في التحذيرات لتُعالَج بالتعرف الضوئي.
"""
from __future__ import annotations

from pathlib import Path

import pdfplumber

from app.kb.arabic import chars_to_lines
from app.kb.model import Chunk, HandlerResult

_MIN_CHARS = 20


def handle(path: Path, rel: str, kind: str) -> HandlerResult:
    result = HandlerResult()
    empty_pages = []
    doc_title = None
    with pdfplumber.open(str(path)) as pdf:
        meta_title = (pdf.metadata or {}).get("Title")
        for number, page in enumerate(pdf.pages, start=1):
            lines = chars_to_lines(page.chars)
            text = "\n".join(lines)
            if len(text) < _MIN_CHARS:
                empty_pages.append(number)
                continue
            if doc_title is None:
                doc_title = meta_title or lines[0]
            result.chunks.append(
                Chunk(
                    source=rel,
                    kind=kind,
                    title=f"{doc_title} — صفحة {number}",
                    text=text,
                    section_path=[doc_title],
                    meta={"page": number},
                )
            )
        total = len(pdf.pages)
    if empty_pages:
        if len(empty_pages) == total:
            result.warnings.append(f"ملف ممسوح ضوئيًّا بلا نص ({total} صفحة): يحتاج تعرّفًا ضوئيًّا على الحروف.")
        else:
            result.warnings.append(f"صفحات بلا نص: {empty_pages}")
    return result
