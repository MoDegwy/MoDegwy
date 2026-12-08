import csv
import json
from datetime import timedelta

from app.core.kb_search import KnowledgeBase
from tests.test_conversation import NOW, REVIEWERS, SUPPORT, analysis, env, register, shot, texts  # noqa: F401
from tests.test_followup import Clock

BUG = "الدعاوى لا تظهر في رول الجلسة"


def report(eng, fa, img, uid, text, **an):
    """مستخدم جديد يبلغ عن مشكلة (بدون مراجعة) ويعيد الرسائل الصادرة."""
    import tests.test_conversation as tc
    old = tc.USER
    tc.USER = uid
    try:
        register(eng)
    finally:
        tc.USER = old
    fa.shots = [shot()]
    eng.on_text(uid, uid, text)
    eng.on_button(uid, uid, "w:problem")
    eng.on_media(uid, uid, "photo", str(img), "image/jpeg")
    fa.analysis = analysis(**{"responsibility": "application_bug", "severity": "individual",
                              "needs_escalation": True, "summary_ar": "الدعاوى لا تظهر في رول الجلسة",
                              "screen": "رول الجلسة", **an})
    return eng.on_button(uid, uid, "s:skip")


def test_duplicates_linked_incident_detected_and_solution_fans_out(env):
    eng, fa, jira, img, tmp = env
    eng.reviewers_chat_id = None
    eng.clock = Clock(NOW)
    report(eng, fa, img, 1, BUG)
    assert len(jira.local_issues) == 1
    outs = report(eng, fa, img, 2, "رول الجلسة مش ظاهر فيه الدعاوى")
    assert any("مُبلَّغ عنها بالفعل برقم LOCAL-1" in t for t in texts(outs, 2))
    assert len(jira.local_issues) == 1  # لا تذكرة جديدة
    outs = report(eng, fa, img, 3, "الدعاوي لا تظهر في رول الجلسه عندي")
    alert = [o for o in outs if o.chat_id == SUPPORT and o.text.startswith("🚨 عطل عام")][0]
    assert "3 مستخدمين" in alert.text and "مرتفع" in alert.text
    parent = eng.store.get_ticket(1)
    assert parent.severity == "high" and parent.due_at
    # بلاغ مختلف لا يُربط
    report(eng, fa, img, 4, "خطأ عند تقدير رسوم الطعن", summary_ar="خطأ في تقدير الرسوم", screen="الرسوم")
    assert len(jira.local_issues) == 2

    # تصنيف حرج من جروب الدعم
    outs = eng.on_button(9, SUPPORT, "ic:critical:1", "eng")
    assert "هاتفيًّا" in outs[0].text and eng.store.get_ticket(1).severity == "critical"

    # الحل يصل لكل المرتبطين
    eng.on_button(9, SUPPORT, "sp:d:1", "eng")
    outs = eng.on_text(9, SUPPORT, "تم إصلاح الرول.", "eng")
    assert {o.chat_id for o in outs if "تم إصلاح الرول" in o.text} == {1, 2, 3}
    # صاحب بلاغ مرتبط: لم يُحل ← يعاد فتح الأصلي
    outs = eng.on_button(2, 2, f"fn:{eng.store.tickets()[1].id}")
    assert "إعادة فتح" in outs[0].text and eng.store.get_ticket(1).status == "escalated"


def test_council_data_correction_never_linked(env):
    eng, fa, jira, img, _ = env
    eng.reviewers_chat_id = None
    report(eng, fa, img, 1, "تصحيح اسم المدعي في الدعوى", responsibility="data_correction", severity=None)
    report(eng, fa, img, 2, "تصحيح اسم المدعي في الدعوى", responsibility="data_correction", severity=None)
    assert len(jira.local_issues) == 2


def test_solved_ticket_suggests_faq_and_reviewer_adds_it(env):
    eng, fa, jira, img, tmp = env
    eng.reviewers_chat_id = None
    report(eng, fa, img, 1, BUG)
    eng.reviewers_chat_id = REVIEWERS
    eng.on_button(9, SUPPORT, "sp:d:1", "eng")
    eng.on_text(9, SUPPORT, "حدّث الصفحة بعد التسكين.", "eng")
    outs = eng.on_button(1, 1, "fy:1")
    card = [o for o in outs if o.chat_id == REVIEWERS][0]
    assert "اقتراح إضافة إلى الأسئلة الشائعة" in card.text and "حدّث الصفحة" in card.text
    sid = card.buttons[0][0][1].split(":")[2]
    eng.on_button(77, REVIEWERS, f"fq:e:{sid}", "rev")
    outs = eng.on_text(77, REVIEWERS, "1. حدّث الصفحة\n2. أعد فتح الرول", "rev")
    assert "أُضيف" in outs[0].text
    rows = list(csv.DictReader(open(tmp / "faq.csv", encoding="utf-8")))
    assert rows[0]["الحل"].startswith("1. حدّث") and rows[0]["الأعراض"]
    assert any(d.kind == "faq" for d in eng.kb.docs)  # أُعيد تحميل قاعدة المعرفة
    assert "عولج بالفعل" in eng.on_button(77, REVIEWERS, f"fq:a:{sid}")[0].text


def test_repeated_approved_answers_suggest_faq_once(env):
    eng, fa, jira, img, tmp = env
    path = tmp / "reviews.jsonl"
    for _ in range(2):
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"question": "ازاي اطبع الرول", "final_text": "من أجندة الجلسات اضغط طباعة",
                                 "outcome": "approved", "category": "الجلسات والرول والتسكين"},
                                ensure_ascii=False) + "\n")
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"question": "ازاي اطبع الرول", "final_text": "x", "outcome": "approved",
                             "category": "الجلسات والرول والتسكين"}, ensure_ascii=False) + "\n")
    outs = eng.learning.from_reviews("ازاي اطبع الرول", "من أجندة الجلسات اضغط طباعة", "الجلسات والرول والتسكين")
    assert outs and "رد معتمد تكرر 3 مرات" in outs[0].text
    assert eng.learning.from_reviews("ازاي اطبع الرول", "y", "الجلسات والرول والتسكين") == []


def test_update_command_logs_and_offers_to_notify(env):
    eng, fa, jira, img, tmp = env
    eng.reviewers_chat_id = None
    report(eng, fa, img, 1, BUG)
    outs = eng.on_text(9, SUPPORT, "/update تم إصلاح ظهور الدعاوى في رول الجلسة", "eng")
    assert "سُجّل التحديث" in outs[0].text
    offer = [o for o in outs if o.buttons][0]
    assert "LOCAL-1" in offer.text and offer.buttons[0][0][1] == "up:1"
    kb = KnowledgeBase.load(tmp / "build", tmp)
    assert any(d.kind == "updates" and "رول الجلسة" in d.text for d in kb.docs)
    outs = eng.on_button(9, SUPPORT, "up:1", "eng")
    assert any(o.chat_id == 1 and "تحديث" in o.text for o in outs)
    assert eng.store.get_ticket(1).status == "solved"
    assert "اكتب وصف التحديث" in eng.on_text(9, SUPPORT, "/update", "eng")[0].text
