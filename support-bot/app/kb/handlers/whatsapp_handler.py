"""محادثات واتساب المصدّرة: تُقرأ الرسائل وتُخفى البيانات الشخصية.

لا تدخل المحادثات قاعدة المعرفة مباشرة: تُحفظ رسائلها بعد الإخفاء كسجلات للتحليل،
ثم تُستخرج منها اقتراحات «مشكلة ← حل» يراجعها المستشار قبل إضافتها.
اسم المرسل لا يُحفظ أبدًا؛ يُستبدل بفئته (الشركة، فريق التقاضي، مستخدم…).
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from app.kb.arabic import mask_pii, normalize_text
from app.kb.model import HandlerResult

_LINE = re.compile(
    r"^‎?\[(\d{1,2}/\d{1,2}/\d{4}),\s*(\d{1,2}:\d{2}(?::\d{2})?\s*[ap]m)\]\s([^:]+?):\s(.*)$",
    re.IGNORECASE,
)

_SYSTEM = re.compile(
    r"end-to-end encrypted|created the group|added you|joined from the community|requested to (?:join|add)"
    r"|changed the group|security code|You're now an admin|turned on admin approval|removed |left$|joined using",
    re.IGNORECASE,
)

_MEDIA = {
    "image omitted": "image",
    "video omitted": "video",
    "document omitted": "document",
    "audio omitted": "audio",
    "sticker omitted": "sticker",
    "GIF omitted": "gif",
}

# ترتيب الفحص مهم: الأكثر تحديدًا أولًا
_SPEAKER_RULES = [
    (re.compile(r"حلول|ISFP|cms", re.I), "الشركة"),
    (re.compile(r"التقاضي الال?كتروني"), "فريق التقاضي الإلكتروني"),
    (re.compile(r"برمجة"), "وحدة البرمجة"),
    (re.compile(r"التحول الرقمي|مدير الإدارة"), "إدارة التحول الرقمي"),
    (re.compile(r"المستشار|بيه|معالي|مجلس الدولة$"), "قاضٍ"),
]


def speaker_category(sender: str) -> str:
    for pattern, label in _SPEAKER_RULES:
        if pattern.search(sender):
            return label
    return "مستخدم"


def _timestamp(date: str, time: str) -> str:
    fmt = "%d/%m/%Y %I:%M:%S %p" if time.count(":") == 2 else "%d/%m/%Y %I:%M %p"
    return datetime.strptime(f"{date} {time.upper()}", fmt).isoformat()


def handle(path: Path, rel: str, kind: str) -> HandlerResult:
    result = HandlerResult()
    raw_text = path.read_text(encoding="utf-8", errors="replace")
    current: dict | None = None
    messages: list[dict] = []

    for line in raw_text.splitlines():
        m = _LINE.match(line)
        if not m:
            if current is not None and line.strip():
                current["lines"].append(line)
            continue
        date, time, sender, body = m.groups()
        current = {"ts": _timestamp(date, time), "sender": sender.strip(), "lines": [body]}
        messages.append(current)

    for msg in messages:
        body = "\n".join(msg["lines"])
        clean = normalize_text(body)
        if _SYSTEM.search(clean) and len(clean) < 200:
            continue
        media = next((v for k, v in _MEDIA.items() if k.lower() in clean.lower()), None)
        text = "" if media else mask_pii(body)
        text = normalize_text(text.replace("<This message was edited>", ""))
        result.records.append(
            {
                "ts": msg["ts"],
                "speaker": speaker_category(msg["sender"]),
                "text": text,
                "media": media,
                "group": rel,
            }
        )
    return result
