"""البحث في قاعدة المعرفة (BM25) مع تقييد النتائج بدور المستخدم.

المصادر:
- أجزاء المستندات من kb/build/chunks (الأدلة، الإجراءات، المراجع، الفيديوهات).
- kb/faq.csv: المشاكل المعروفة وحلولها (يعدّلها المستشار).
- kb/reviews.jsonl: الردود التي اعتمدها المراجعون (أمثلة تعلّم).
الأجزاء الخاصة بدور معيّن لا تظهر إلا لأصحاب هذا الدور.
"""
from __future__ import annotations

import csv
import json
import math
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from app.core.textnorm import tokens

# وزن إضافي لكل نوع مصدر: الحلول المعتمدة أولًا ثم الأدلة
_KIND_BOOST = {"faq": 1.6, "review": 1.5, "manuals": 1.2, "videos": 1.1, "updates": 1.1, "procedures": 1.0, "reference": 0.8}


@dataclass
class Doc:
    id: str
    kind: str
    title: str
    text: str
    source: str
    role: str | None = None
    images: list[str] = field(default_factory=list)
    meta: dict = field(default_factory=dict)


@dataclass
class Hit:
    doc: Doc
    score: float


class KnowledgeBase:
    def __init__(self, docs: list[Doc], k1: float = 1.4, b: float = 0.75):
        self.docs = docs
        self.k1, self.b = k1, b
        self._tf: list[Counter] = []
        df: Counter = Counter()
        for d in docs:
            tf = Counter(tokens(f"{d.title} {d.title} {d.text}"))
            self._tf.append(tf)
            df.update(tf.keys())
        n = max(len(docs), 1)
        self._idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self._len = [sum(tf.values()) for tf in self._tf]
        self._avg = (sum(self._len) / n) if docs else 1.0

    @classmethod
    def load(cls, build: Path, kb_dir: Path | None = None) -> "KnowledgeBase":
        docs: list[Doc] = []
        chunks = Path(build) / "chunks"
        if chunks.exists():
            for f in sorted(chunks.glob("*.jsonl")):
                for i, line in enumerate(f.read_text(encoding="utf-8").splitlines()):
                    c = json.loads(line)
                    docs.append(Doc(id=f"{f.stem}:{i}", kind=c["kind"], title=c.get("title") or "", text=c["text"],
                                    source=c["source"], role=c.get("role"), images=c.get("images") or [],
                                    meta={**(c.get("meta") or {}), "section_path": c.get("section_path") or []}))
        kb_dir = Path(kb_dir) if kb_dir else Path(build).parent
        faq = kb_dir / "faq.csv"
        if faq.exists():
            with open(faq, encoding="utf-8-sig", newline="") as fh:
                for i, r in enumerate(csv.DictReader(fh)):
                    docs.append(Doc(id=f"faq:{i}", kind="faq", title=r.get("الأعراض", ""), source="kb/faq.csv",
                                    text=f"{r.get('الأعراض', '')}\nالحل: {r.get('الحل', '')}",
                                    role=r.get("الدور") or None,
                                    meta={"category": r.get("الفئة"), "escalation": r.get("جهة التصعيد")}))
        updates = kb_dir / "updates.csv"
        if updates.exists():
            with open(updates, encoding="utf-8-sig", newline="") as fh:
                for i, r in enumerate(csv.DictReader(fh)):
                    docs.append(Doc(id=f"update:{i}", kind="updates", title=f"تحديث {r.get('التاريخ', '')}",
                                    text=f"تحديث على المنظومة بتاريخ {r.get('التاريخ', '')}: {r.get('التحديث', '')}",
                                    source="kb/updates.csv"))
        reviews = kb_dir / "reviews.jsonl"
        if reviews.exists():
            for i, line in enumerate(reviews.read_text(encoding="utf-8").splitlines()):
                r = json.loads(line)
                if r.get("final_text") and r.get("outcome") in ("approved", "edited"):
                    docs.append(Doc(id=f"review:{i}", kind="review", title=r.get("question", "")[:120],
                                    text=f"السؤال: {r.get('question', '')}\nالرد المعتمد: {r['final_text']}",
                                    source="kb/reviews.jsonl", role=None,
                                    meta={"category": r.get("category"), "outcome": r.get("outcome")}))
        return cls(docs)

    def search(self, query: str, kb_roles: list[str] | None = None, limit: int = 6,
               kinds: set[str] | None = None) -> list[Hit]:
        q = tokens(query)
        if not q:
            return []
        allowed = set(kb_roles or [])
        hits: list[Hit] = []
        for d, tf, dl in zip(self.docs, self._tf, self._len):
            if d.role and d.role not in allowed:
                continue
            if kinds and d.kind not in kinds:
                continue
            s = 0.0
            for t in q:
                f = tf.get(t)
                if f:
                    s += self._idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * dl / self._avg))
            if s > 0:
                if d.role and d.role in allowed:
                    s *= 1.3  # الجزء الخاص بدور المستخدم نفسه أولى
                hits.append(Hit(d, s * _KIND_BOOST.get(d.kind, 1.0)))
        hits.sort(key=lambda h: h.score, reverse=True)
        # لا نكرر نفس المصدر أكثر من مرتين
        out, per_source = [], Counter()
        for h in hits:
            if per_source[h.doc.source] >= 2:
                continue
            per_source[h.doc.source] += 1
            out.append(h)
            if len(out) >= limit:
                break
        return out
