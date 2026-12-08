"""أدوات النص العربي: إعادة ترتيب حروف PDF، والتطبيع، وإخفاء البيانات الشخصية."""
from __future__ import annotations

import re
import unicodedata

# علامات الاتجاه والمحارف الخفية التي تضيفها ملفات واتساب وPDF
_INVISIBLE = re.compile("[​-‏‪-‮⁦-⁩﻿⁠­]")
_LTR_CHAR = re.compile(r"[A-Za-z0-9٠-٩۰-۹]")
# محارف محايدة يمكن أن تقع داخل مقطع لاتيني أو رقمي دون أن تقطعه
_LTR_JOINER = set(".,:/-_%+()@#&")


def normalize_text(text: str) -> str:
    """يحذف علامات الاتجاه، ويفرد الأشكال العرضية (ﻻ ← لا)، ويوحّد المسافات."""
    if not text:
        return ""
    text = _INVISIBLE.sub("", text)
    # NFKC يحوّل الأشكال العرضية العربية (U+FB50–U+FEFF) إلى حروفها الأصلية
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"[ \t]+", " ", text)
    return text.strip()


_ARABIC_LETTER = "ء-ي"
_CID = re.compile(r"\(cid:\d+\)")  # رموز خطوط لم تُفك في ملف PDF
# بعض ملفات PDF تخرج التنوين كعلامة " بين حرفين عربيين
_STRAY_QUOTE = re.compile(rf'(?<=[{_ARABIC_LETTER}])"(?=[{_ARABIC_LETTER}\s.،:]|$)')


def strip_marks(text: str) -> str:
    """يحذف علامات التشكيل (الفتحة، والشدة، والتنوين…) والتطويل. لا تؤثر على البحث."""
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    return text.replace("ـ", "")


def _is_ltr(token: str) -> bool:
    return bool(_LTR_CHAR.search(token))


def _fix_ltr_runs(tokens: list[str]) -> list[str]:
    """بعد قلب السطر، تنقلب أيضًا المقاطع اللاتينية والأرقام؛ هذه الدالة تعيد ترتيبها."""
    out: list[str] = []
    i = 0
    n = len(tokens)
    while i < n:
        if _is_ltr(tokens[i]):
            j = i
            while j < n and (_is_ltr(tokens[j]) or (tokens[j] in _LTR_JOINER and j + 1 < n and _is_ltr(tokens[j + 1]))):
                j += 1
            out.extend(reversed(tokens[i:j]))
            i = j
        else:
            out.append(tokens[i])
            i += 1
    return out


def chars_to_lines(chars: list[dict], line_tol: float = 3.0, space_ratio: float = 0.25) -> list[str]:
    """يحوّل حروف pdfplumber إلى أسطر بترتيب منطقي من اليمين إلى اليسار.

    كل عنصر في chars حرف (أو رابط مثل «لإ») بموضعه. الترتيب الصحيح للسطر العربي
    هو ترتيب المواضع تنازليًّا. الرابط يبقى عنصرًا واحدًا فلا ينقلب داخليًّا.
    """
    if not chars:
        return []
    rows: list[list[dict]] = []
    for ch in sorted(chars, key=lambda c: (round(c["top"], 1), c["x0"])):
        if rows and abs(rows[-1][0]["top"] - ch["top"]) <= line_tol:
            rows[-1].append(ch)
        else:
            rows.append([ch])

    lines: list[str] = []
    for row in rows:
        row = sorted(row, key=lambda c: c["x0"], reverse=True)
        tokens: list[str] = []
        prev = None
        for ch in row:
            text = strip_marks(_CID.sub("", ch["text"]))
            if not text:
                continue  # علامة تشكيل منفصلة: مكانها البصري غير موثوق، فتُحذف
            if not text.strip():
                if tokens and tokens[-1] != " ":
                    tokens.append(" ")
                prev = ch
                continue
            if prev is not None and tokens and tokens[-1] != " ":
                gap = prev["x0"] - ch["x1"]
                size = ch.get("size") or 10.0
                if gap > size * space_ratio:
                    tokens.append(" ")
            tokens.append(text)
            prev = ch
        line = normalize_text(_STRAY_QUOTE.sub("", "".join(_fix_ltr_runs(tokens))))
        if line:
            lines.append(line)
    return lines


# ---------------------------------------------------------------- إخفاء البيانات الشخصية
_DIGITS = r"[0-9٠-٩۰-۹]"
_PII_PATTERNS = [
    (re.compile(rf"(?<!{_DIGITS}){_DIGITS}{{14}}(?!{_DIGITS})"), "[رقم_قومي]"),
    (re.compile(rf"(?<!{_DIGITS})(?:\+?2)?0?1[0125]{_DIGITS}{{8}}(?!{_DIGITS})"), "[هاتف]"),
    (re.compile(rf"(?:رقم\s*)?{_DIGITS}+\s*(?:/\s*)?لسن[ةه]\s*{_DIGITS}+\s*[قعف]?"), "[رقم_دعوى]"),
    (re.compile(r"\b[a-zA-Z][a-zA-Z0-9]*[._][a-zA-Z0-9._]+\b"), "[مستخدم]"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"), "[بريد]"),
    # الإشارات في واتساب: @⁨الاسم⁩
    (re.compile(r"@⁨?[^⁩\n]{1,60}⁩"), "@[شخص]"),
]


def mask_pii(text: str) -> str:
    for pattern, repl in _PII_PATTERNS:
        text = pattern.sub(repl, text)
    return text
