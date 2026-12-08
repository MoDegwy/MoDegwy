"""الاستعلام الدقيق في الجداول المرجعية (reference.sqlite): المحاكم، وقوائم الوظائف."""
from __future__ import annotations

import json
import sqlite3
from functools import lru_cache
from pathlib import Path

from app.core.textnorm import fold, tokens


class Reference:
    def __init__(self, db_path: Path):
        self.path = Path(db_path)

    def _rows(self, sheet: str) -> list[dict]:
        if not self.path.exists():
            return []
        con = sqlite3.connect(self.path)
        try:
            return [json.loads(d) for (d,) in con.execute(
                "select data from ref_rows where sheet=? order by row_idx", (sheet,))]
        finally:
            con.close()

    @lru_cache(maxsize=1)
    def courts(self) -> list[dict]:
        out = []
        for r in self._rows("المحاكم"):
            name = r.get("اسم المحكمة") or ""
            circuit = r.get("الدائرة (للعليا والقضاء الإداري)") or ""
            label = f"{name} – {circuit}" if circuit and circuit not in (name, "—", "-") else name
            out.append({"label": label, "name": name, "circuit": circuit,
                        "degree": r.get("درجة المحكمة"), "site": r.get("المقر"), "subject": r.get("الموضوع")})
        return out

    def search_courts(self, query: str, limit: int = 6) -> list[dict]:
        q = set(tokens(query))
        if not q:
            return []
        scored = []
        for c in self.courts():
            ct = set(tokens(f"{c['label']} {c['site'] or ''}"))
            hit = len(q & ct)
            if hit:
                exact = fold(query) in fold(c["label"])
                scored.append((hit + (2 if exact else 0), -len(c["label"]), c))
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return [c for *_, c in scored[:limit]]

    @lru_cache(maxsize=1)
    def functions(self) -> list[dict]:
        """قائمة الوظائف (الوظيفة والدور المختص) لكل جهة."""
        out = []
        for sheet in ("الإدارية - قائمة الوظائف", "الإدارية - وحدة الجلسة", "التأديبية - قائمة الوظائف",
                      "التأديبية - وحدة الجلسة", "العليا - قائمة الوظائف", "العليا - وحدة الجلسة"):
            for r in self._rows(sheet):
                out.append({"court_type": sheet.split(" - ")[0], "main": r.get("الوظيفة الرئيسية"),
                            "sub": r.get("الوظيفة الفرعية"), "desc": r.get("الوصف"),
                            "role": r.get("الدور (المستخدم)")})
        return out

    def who_does(self, query: str, limit: int = 5) -> list[dict]:
        q = set(tokens(query))
        scored = []
        for f in self.functions():
            ft = set(tokens(f"{f['main']} {f['sub']} {f['desc']}"))
            hit = len(q & ft)
            if hit:
                scored.append((hit, f))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [f for _, f in scored[:limit]]
