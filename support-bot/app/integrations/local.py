"""المحلّل المحلي: يعمل بدون Claude API ولا يرسل أي بيانات خارج الخادم.

- التصنيف (الفئة وجهة المسؤولية): نموذج Naive Bayes بسيط يبدأ من كلمات «بذور» في config/local.yaml،
  ثم يتعلّم تلقائيًّا من مراجعات المستشارين (kb/reviews.jsonl) ومن الأسئلة الشائعة (kb/faq.csv).
  يُعاد تدريبه كلما تغيّر أحد الملفين، بدون إعادة تشغيل.
- الرد: إعادة استخدام رد اعتمده المراجعون لبلاغ مشابه، أو حل من الأسئلة الشائعة، أو مقتطف من الدليل.
- فحص صورة الشاشة: تعرّف ضوئي محلي على الحروف (tesseract) للبحث عن رابط المنظومة وعلامات بيئة الاختبار.

HybridAnalyzer: المحلي أولًا، ولا يُستدعى Claude إلا حين تكون ثقة المحلي منخفضة (لتوفير الاستهلاك).
"""
from __future__ import annotations

import csv
import io
import json
import logging
import math
import re
import shutil
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

from app.core import config
from app.core.textnorm import fold, tokens
from app.integrations.llm import CATEGORIES, Analysis, ScreenshotCheck

log = logging.getLogger(__name__)

BUG_ESCALATE = {"data_correction", "permissions", "infrastructure", "application_bug"}

# رد ثابت حين يحتاج البلاغ تدخلًا بشريًّا ولا يوجد رد معتمد سابق
ESCALATION_REPLY = {
    "data_correction": "طلب تصحيح البيانات يحتاج تدخل أدمن المنظومة بالمجلس، وسيُحال إليه بالبيانات التي أرسلتموها.",
    "permissions": "طلب الصلاحية أو التفعيل يحتاج تدخل أدمن المنظومة بالمجلس، وسيُحال إليه باسم المستخدم والشاشة.",
    "infrastructure": "يبدو أن المشكلة في الشبكة أو الأجهزة، وسيُحال البلاغ إلى فريق البنية التحتية بالمجلس.",
    "application_bug": "تم توثيق البلاغ، وسيُحال إلى فريق الدعم الفني لفحصه ومعالجته.",
}


def _sim(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def _has(text: str, phrases: list[str]) -> list[str]:
    f = f" {fold(text)} "
    return [p for p in phrases if fold(p) in f]


class NaiveBayes:
    """تصنيف نصي خفيف (multinomial NB مع تنعيم لابلاس)."""

    def __init__(self) -> None:
        self.docs: Counter[str] = Counter()
        self.words: dict[str, Counter[str]] = defaultdict(Counter)
        self.vocab: set[str] = set()

    def add(self, label: str, text: str, weight: int = 1) -> None:
        toks = tokens(text)
        if not toks:
            return
        self.docs[label] += weight
        for t in toks:
            self.words[label][t] += weight
            self.vocab.add(t)

    def scores(self, text: str) -> dict[str, float]:
        toks = tokens(text)
        total = sum(self.docs.values())
        if not total:
            return {}
        v = len(self.vocab) or 1
        out = {}
        for label, n in self.docs.items():
            wc = self.words[label]
            denom = sum(wc.values()) + v
            out[label] = math.log(n / total) + sum(math.log((wc[t] + 1) / denom) for t in toks)
        return out


class LocalAnalyzer:
    name = "local"
    def __init__(self, kb_dir: Path, cfg: dict | None = None):
        self.kb_dir = Path(kb_dir)
        self.cfg = cfg or config.load("local")
        self._stamp: tuple | None = None
        self.cat = NaiveBayes()
        self.resp = NaiveBayes()
        self.ocr = shutil.which("tesseract")

    # ------------------------------------------------------------ التدريب
    def _files(self) -> list[Path]:
        return [self.kb_dir / "reviews.jsonl", self.kb_dir / "faq.csv"]

    def _ensure_trained(self) -> None:
        stamp = tuple(p.stat().st_mtime_ns if p.exists() else 0 for p in self._files())
        if stamp == self._stamp:
            return
        self._stamp = stamp
        self.cat, self.resp = NaiveBayes(), NaiveBayes()
        for label, words in (self.cfg.get("categories") or {}).items():
            for w in words:
                self.cat.add(label, w)
        for label, words in (self.cfg.get("responsibility") or {}).items():
            for w in words:
                self.resp.add(label, w)
        n = 0
        faq = self.kb_dir / "faq.csv"
        if faq.exists():
            with open(faq, encoding="utf-8-sig", newline="") as fh:
                for r in csv.DictReader(fh):
                    if r.get("الفئة") and r.get("الأعراض"):
                        self.cat.add(r["الفئة"], r["الأعراض"], 2)
                        n += 1
        rev = self.kb_dir / "reviews.jsonl"
        if rev.exists():
            for line in rev.read_text(encoding="utf-8").splitlines():
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("outcome") == "rejected" or not r.get("question"):
                    continue
                if r.get("category"):
                    self.cat.add(r["category"], r["question"], 3)  # تصحيح المستشار أوزن من البذور
                if r.get("responsibility"):
                    self.resp.add(r["responsibility"], r["question"], 3)
                n += 1
        log.info("local analyzer trained on %d examples", n)

    def _classify(self, nb: NaiveBayes, rules: dict, text: str, default: str) -> str:
        scores = nb.scores(text)
        for label, words in (rules or {}).items():
            hits = _has(text, words)
            if hits and label in scores:
                scores[label] += 3.0 * len(hits)  # تطابق عبارة كاملة دليل قوي
        if not scores or not tokens(text):
            return default
        return max(scores, key=scores.get)

    # ------------------------------------------------------------ التحليل
    def analyze(self, *, report, profile, sources, examples, screenshot_checks) -> Analysis | None:
        self._ensure_trained()
        th = self.cfg.get("thresholds") or {}
        errors = " ".join(c.get("error_text", "") for c in screenshot_checks or [])
        text = f"{report} {errors}"
        q = set(tokens(report))

        howto = bool(_has(report, self.cfg.get("howto_words") or []))
        category = self._classify(self.cat, self.cfg.get("categories"), text, "أخرى")
        if category not in CATEGORIES:
            category = "أخرى"
        resp = self._classify(self.resp, self.cfg.get("responsibility"), text, "unknown")
        if howto and resp in ("unknown", "application_bug") and not errors.strip():
            resp = "usage_error"
        sev_cfg = self.cfg.get("severity") or {}
        severity = None
        if resp == "application_bug":
            severity = ("critical" if _has(text, sev_cfg.get("critical", [])) else
                        "high" if _has(text, sev_cfg.get("high", [])) else "individual")

        # الرد: رد معتمد لبلاغ مشابه ← سؤال شائع ← مقتطف من الدليل
        answer, conf, used = "", 0.0, []
        best = max(((_sim(q, set(tokens(e["question"]))), e) for e in examples or []),
                   key=lambda x: x[0], default=(0.0, None))
        if best[1] and best[0] >= th.get("reuse_review", 0.45):
            answer, conf = best[1]["final_text"], min(0.9, 0.5 + best[0] / 2)
        else:
            for i, s in enumerate(sources or [], 1):
                if s["kind"] == "faq":
                    sim = _sim(q, set(tokens(s["title"])))
                    if sim >= th.get("faq_answer", 0.3):
                        sol = s["text"].split("الحل:", 1)[-1].strip() if "الحل:" in s["text"] else s["text"]
                        answer, conf, used = sol, min(0.8, 0.45 + sim / 2), [i]
                        break
            if not answer and resp in ESCALATION_REPLY and not howto:
                answer, conf = ESCALATION_REPLY[resp], 0.3
            elif not answer and sources:
                # الأولوية لأدلة المستخدم والفيديوهات على صفحات العروض
                i = next((k for k, s in enumerate(sources, 1) if s["kind"] in ("manuals", "videos")), 1)
                s = sources[i - 1]
                answer = f"📘 من «{s['title']}»:\n{s['text'][:700]}"
                conf, used = (0.35 if howto else 0.25), [i]
        if not answer:
            answer = "تم استلام بلاغكم، وسيُحال إلى المختص لفحصه."

        test_env = any(c.get("environment") == "test" for c in screenshot_checks or [])
        needs = resp in BUG_ESCALATE or conf < 0.5
        if howto and resp == "usage_error" and conf >= 0.3:
            needs = False
        return Analysis(
            intent="how_to" if howto else "problem", category=category, screen="", responsibility=resp,
            severity=severity, is_valid_complaint=not test_env,
            validity_note_ar="من بيئة اختبار" if test_env else "تحليل محلي بالقواعد والتعلّم من المراجعات",
            summary_ar=re.sub(r"\s+", " ", report)[:80], answer_ar=answer, confidence=round(conf, 2),
            used_sources=used, missing_info=[], needs_escalation=needs)

    # ------------------------------------------------------------ فحص الصورة
    def _tesseract(self, image: bytes, lang: str) -> str:
        r = subprocess.run([self.ocr, "stdin", "stdout", "-l", lang, "--psm", "3"], input=image,
                           capture_output=True, timeout=60)
        return r.stdout.decode("utf-8", "ignore")

    def check_screenshot(self, image: bytes, media_type: str) -> ScreenshotCheck | None:
        if not self.ocr:
            return None  # لا يوجد OCR: يتولى المراجع الفحص
        from PIL import Image  # noqa: PLC0415

        sc = self.cfg.get("screenshot") or {}
        img = Image.open(io.BytesIO(image))
        w, h = img.size
        top = io.BytesIO()
        img.crop((0, 0, w, max(1, int(h * 0.15)))).convert("RGB").save(top, "PNG")
        url_part = self._tesseract(top.getvalue(), "eng")
        full = self._tesseract(image, "ara+eng")
        both = f"{url_part}\n{full}"
        url_hits = _has(both.replace(" ", ""), sc.get("url_markers", []))
        url_line = next((ln for ln in both.splitlines() if "esc" in ln.lower() or "gov" in ln.lower()), "")
        is_test = bool(_has(url_line or url_part, sc.get("test_markers", [])))
        words = len(re.findall(r"\w{2,}", full))
        readable = words >= sc.get("min_words", 12)
        roles = [r.get("label_ar", "") for grp in config.load("roles").values() if isinstance(grp, dict)
                 for r in grp.get("roles") or [] if isinstance(r, dict)]
        role_hit = _has(full, [r for r in roles if r])
        errors = [ln.strip() for ln in full.splitlines() if re.search(r"خطأ|error|exception|فشل", ln, re.I)]
        return ScreenshotCheck(
            is_screenshot=readable, full_screen=w >= sc.get("min_width", 900) and w / h >= sc.get("min_aspect", 1.2),
            url_bar_visible=bool(url_hits), url_text=url_line.strip()[:120],
            role_visible=bool(role_hit) or not sc.get("require_role", False),
            role_text=role_hit[0] if role_hit else "", readable=readable,
            environment="test" if is_test else ("production" if url_hits else "unknown"),
            error_text=" | ".join(errors)[:300], screen_name="", description_ar="فحص محلي بالتعرف الضوئي")


class HybridAnalyzer:
    """المحلي أولًا؛ Claude فقط عند انخفاض الثقة أو تعذّر الفحص المحلي."""

    def __init__(self, local: LocalAnalyzer, remote, threshold: float | None = None):
        self.local, self.remote = local, remote
        self.threshold = threshold if threshold is not None else \
            (local.cfg.get("thresholds") or {}).get("hybrid_claude_below", 0.6)
        self.remote_calls = 0
        self.last_engine = "local"

    def analyze(self, **kw) -> Analysis | None:
        a = self.local.analyze(**kw)
        if a and a.confidence >= self.threshold:
            self.last_engine = "local"
            return a
        self.remote_calls += 1
        r = self.remote.analyze(**kw)
        self.last_engine = "claude" if r else "local"
        return r or a

    def check_screenshot(self, image: bytes, media_type: str) -> ScreenshotCheck | None:
        c = self.local.check_screenshot(image, media_type)
        if c is not None:
            return c
        self.remote_calls += 1
        return self.remote.check_screenshot(image, media_type)
