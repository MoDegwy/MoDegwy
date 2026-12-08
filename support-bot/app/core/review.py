"""وضع مراجعة الردود بواسطة السادة المستشارين.

review_all            كل رد يُراجَع قبل إرساله.
review_low_confidence تُراجَع الردود منخفضة الثقة، والفئات التي لم «تتخرّج» بعد.
audit                 يُرسل الرد مباشرة ويُعرض على المراجعين بعد الإرسال.
التصنيفات ذات الغرامات (حرج/مرتفع) تُراجَع دائمًا.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from app.core import config


def graduated(category: str, stats: dict[str, dict], cfg: dict | None = None) -> bool:
    cfg = cfg or config.load("review")
    g = cfg.get("graduation") or {}
    s = stats.get(category) or {"reviewed": 0, "approved": 0}
    if s["reviewed"] < g.get("min_reviews", 50):
        return False
    return s["approved"] / s["reviewed"] >= g.get("min_approval_rate", 0.95)


def needs_review(*, category: str, severity: str | None, confidence: float, stats: dict[str, dict],
                 cfg: dict | None = None) -> bool:
    """هل يجب أن تمر المسودة على مراجع قبل إرسالها للمستخدم؟"""
    cfg = cfg or config.load("review")
    always = set(cfg.get("always_review") or [])
    if severity and f"severity:{severity}" in always:
        return True
    if f"category:{category}" in always:
        return True
    mode = cfg.get("mode", "review_all")
    if mode == "review_all":
        return True
    if mode == "review_low_confidence":
        return confidence < cfg.get("low_confidence_threshold", 0.7) or not graduated(category, stats, cfg)
    return False  # audit


def record(path: Path, *, question: str, draft: str, final_text: str | None, outcome: str, category: str,
           severity: str | None, reviewer: str | None, responsibility: str | None = None) -> None:
    """حفظ نتيجة المراجعة مادةً للتعلم (kb/reviews.jsonl)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "at": datetime.now(timezone.utc).isoformat(), "question": question, "draft": draft,
            "final_text": final_text, "outcome": outcome, "category": category, "severity": severity,
            "responsibility": responsibility, "reviewer": reviewer,
        }, ensure_ascii=False) + "\n")
