"""البيانات المرجعية (Excel): كل ورقة جدول، وكل صف جزء نصي قابل للبحث."""
from __future__ import annotations

from pathlib import Path

import openpyxl

from app.kb.arabic import normalize_text
from app.kb.model import Chunk, HandlerResult, Table


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return normalize_text(str(value))


def _header_index(rows: list[list[str]]) -> int:
    """أول صف فيه عمودان غير فارغين على الأقل يُعتبر رأس الجدول (قبله قد يوجد عنوان الورقة)."""
    for i, row in enumerate(rows[:5]):
        if sum(1 for c in row if c) >= 2:
            return i
    return 0


def handle(path: Path, rel: str, kind: str) -> HandlerResult:
    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    result = HandlerResult()
    for ws in wb.worksheets:
        rows = [[_cell(v) for v in r] for r in ws.iter_rows(values_only=True)]
        rows = [r for r in rows if any(r)]
        if not rows:
            continue
        h = _header_index(rows)
        width = max(len(r) for r in rows)
        header = (rows[h] + [""] * width)[:width]
        keep = [i for i, name in enumerate(header) if name or any(i < len(r) and r[i] for r in rows[h + 1:])]
        columns = [header[i] or f"عمود {i + 1}" for i in keep]

        data: list[list[str]] = []
        previous: list[str] = [""] * len(keep)
        for raw in rows[h + 1:]:
            raw = (raw + [""] * width)[:width]
            row = [raw[i] for i in keep]
            # الخلايا المدمجة تأتي فارغة: تُستكمل أعمدة التجميع من الصف السابق
            filled = [v or (previous[j] if j < 2 else "") for j, v in enumerate(row)]
            data.append(filled)
            previous = filled

        result.tables.append(Table(source=rel, name=ws.title, columns=columns, rows=data))
        for idx, row in enumerate(data):
            text = "\n".join(f"{c}: {v}" for c, v in zip(columns, row) if v)
            result.chunks.append(
                Chunk(
                    source=rel,
                    kind=kind,
                    title=f"{ws.title} — صف {idx + 1}",
                    text=text,
                    section_path=[ws.title],
                    meta={"sheet": ws.title, "row": idx + 1},
                )
            )
    wb.close()
    return result
