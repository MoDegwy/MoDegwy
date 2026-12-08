import io
import json
import shutil

import pytest

from app.integrations.local import HybridAnalyzer, LocalAnalyzer, NaiveBayes
from tests.test_conversation import analysis


def run(la, report, sources=(), examples=(), checks=()):
    return la.analyze(report=report, profile={}, sources=list(sources), examples=list(examples),
                      screenshot_checks=list(checks))


@pytest.fixture
def la(tmp_path):
    return LocalAnalyzer(tmp_path)


def test_seed_rules_classify_from_day_one(la):
    a = run(la, "المستخدم ليس له صلاحية على شاشة الرسوم، محتاج تفعيل")
    assert a.category == "الصلاحيات والحسابات"
    assert a.responsibility == "permissions" and a.needs_escalation and a.severity is None

    a = run(la, "محتاج تصحيح اسم المدعي في الدعوى")
    assert a.responsibility == "data_correction"

    a = run(la, "السيستم واقع ومش بيفتح خالص عند كل المستخدمين، رسالة خطأ")
    assert a.responsibility == "application_bug" and a.severity == "critical"

    a = run(la, "الدعاوى لا تظهر في الرول والجلسة منعقدة الآن")
    assert a.responsibility == "application_bug" and a.severity == "high"


def test_howto_answered_from_manual_without_escalation(la):
    src = {"kind": "manuals", "title": "طباعة الرول", "text": "1. استعلام\n2. أجندات الجلسات\n3. طباعة الرول"}
    a = run(la, "ازاي اطبع الرول؟", sources=[src])
    assert a.intent == "how_to" and a.responsibility == "usage_error"
    assert not a.needs_escalation and "أجندات الجلسات" in a.answer_ar and a.used_sources == [1]


def test_faq_answer(la):
    faq = {"kind": "faq", "title": "الشاشة بيضاء بعد التحديث", "text": "الشاشة بيضاء بعد التحديث\nالحل: امسح الكاش"}
    a = run(la, "الشاشة بيضاء بعد التحديث", sources=[faq])
    assert a.answer_ar == "امسح الكاش" and a.confidence >= 0.5


def test_reuses_approved_review_answer(la):
    ex = {"question": "الدعوى وزعت بالغلط على دائرة تانية", "final_text": "يُرسل طلب إعادة التوزيع للأدمن"}
    a = run(la, "الدعوى وزعت بالغلط على دائرة تانية", examples=[ex])
    assert a.answer_ar == ex["final_text"] and a.confidence >= 0.8


def test_learns_from_reviews(tmp_path):
    la = LocalAnalyzer(tmp_path)
    q = "الباركود مش بيطلع على الحافظة"
    assert run(la, q).category != "المستندات والسكانر"
    with open(tmp_path / "reviews.jsonl", "w", encoding="utf-8") as fh:
        for _ in range(3):
            fh.write(json.dumps({"question": q, "category": "المستندات والسكانر",
                                 "responsibility": "application_bug", "outcome": "reclassified"},
                                ensure_ascii=False) + "\n")
    a = run(la, "الباركود مش بيطلع")  # إعادة التدريب تلقائيًّا عند تغيّر الملف
    assert a.category == "المستندات والسكانر" and a.responsibility == "application_bug"


def test_naive_bayes_basic():
    nb = NaiveBayes()
    nb.add("a", "قطة كلب")
    nb.add("b", "سيارة قطار")
    s = nb.scores("قطار")
    assert s["b"] > s["a"]


def test_test_environment_marks_invalid(la):
    a = run(la, "خطأ عند الحفظ", checks=[{"environment": "test", "error_text": ""}])
    assert not a.is_valid_complaint


class Remote:
    def __init__(self):
        self.n = 0

    def analyze(self, **kw):
        self.n += 1
        return analysis(confidence=0.9)

    def check_screenshot(self, image, media_type):
        self.n += 1
        return None


def test_hybrid_calls_claude_only_when_unsure(la):
    r = Remote()
    h = HybridAnalyzer(la, r, threshold=0.6)
    ex = {"question": "الدعوى وزعت بالغلط على دائرة تانية", "final_text": "رد معتمد"}
    a = h.analyze(report="الدعوى وزعت بالغلط على دائرة تانية", profile={}, sources=[], examples=[ex],
                  screenshot_checks=[])
    assert a.answer_ar == "رد معتمد" and r.n == 0
    a = h.analyze(report="مشكلة غريبة", profile={}, sources=[], examples=[], screenshot_checks=[])
    assert a.confidence == 0.9 and r.n == 1


@pytest.mark.skipif(not shutil.which("tesseract"), reason="tesseract غير مثبت")
def test_ocr_screenshot(la):
    from PIL import Image, ImageDraw, ImageFont

    font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 28)

    def img(url):
        im = Image.new("RGB", (1600, 900), "white")
        d = ImageDraw.Draw(im)
        d.text((40, 30), url, fill="black", font=font)
        for i in range(8):
            d.text((40, 150 + i * 70), f"Case number {i} session schedule report error saving form", fill="black",
                   font=font)
        b = io.BytesIO()
        im.save(b, "PNG")
        return b.getvalue()

    c = la.check_screenshot(img("https://cms.esc.gov.eg/cases/list"), "image/png")
    assert c.url_bar_visible and c.full_screen and c.readable and c.environment == "production"
    assert "error" in c.error_text.lower()
    c = la.check_screenshot(img("https://test.cms.esc.gov.eg/cases"), "image/png")
    assert c.environment == "test"
    c = la.check_screenshot(img("https://example.com/page"), "image/png")
    assert not c.url_bar_visible
