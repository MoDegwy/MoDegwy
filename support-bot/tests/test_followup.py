import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.integrations.jira import JiraClient, adf, adf_text
from tests.test_conversation import NOW, REVIEWERS, SUPPORT, USER, analysis, env, register, shot, texts  # noqa: F401

CAIRO = ZoneInfo("Africa/Cairo")


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def escalate_high(eng, fa, img):
    """بلاغ عطل تطبيق «مرتفع» يُعتمد ويُصعَّد. يعيد البلاغ."""
    register(eng)
    fa.shots = [shot()]
    eng.on_text(USER, USER, "الدعاوى لا تظهر في رول الجلسة")
    eng.on_button(USER, USER, "w:problem")
    eng.on_media(USER, USER, "photo", str(img), "image/jpeg")
    fa.analysis = analysis(responsibility="application_bug", severity="high", needs_escalation=True)
    outs = eng.on_button(USER, USER, "s:skip")
    did = int([o for o in outs if o.chat_id == REVIEWERS][0].buttons[0][0][1].split(":")[2])
    outs = eng.on_button(77, REVIEWERS, f"rv:a:{did}", "rev")
    support = [o for o in outs if o.chat_id == SUPPORT][0]
    assert support.buttons == [[("🔧 جارٍ العمل", "sp:w:1"), ("✅ تم الحل", "sp:d:1")]]
    return eng.store.tickets()[0]


def test_support_buttons_full_loop_with_reopen(env):
    eng, fa, jira, img, tmp = env
    t = escalate_high(eng, fa, img)

    outs = eng.on_button(9, SUPPORT, f"sp:w:{t.id}", "eng1")
    assert "يعمل عليه eng1" in texts(outs, SUPPORT)[0] and "بدأ العمل" in texts(outs, USER)[0]
    assert eng.store.get_ticket(t.id).status == "in_progress"

    assert "اكتب الحل" in eng.on_button(9, SUPPORT, f"sp:d:{t.id}", "eng1")[0].text
    assert eng.on_text(8, SUPPORT, "رسالة عابرة من عضو آخر") == []
    outs = eng.on_text(9, SUPPORT, "تم تعديل تسكين الدعاوى، برجاء تحديث الصفحة.", "eng1")
    user_msg = [o for o in outs if o.chat_id == USER][0]
    assert "تم تعديل تسكين" in user_msg.text and user_msg.buttons[0][1][1] == f"fn:{t.id}"
    assert eng.store.get_ticket(t.id).status == "solved"

    outs = eng.on_button(USER, USER, f"fn:{t.id}")
    assert "إعادة فتح" in texts(outs, USER)[0] and "أُعيد فتح" in texts(outs, SUPPORT)[0]
    assert eng.store.get_ticket(t.id).status == "escalated"

    eng.on_button(9, SUPPORT, f"sp:d:{t.id}", "eng1")
    eng.on_text(9, SUPPORT, "تم الإصلاح نهائيًّا.", "eng1")
    outs = eng.on_button(USER, USER, f"fy:{t.id}")
    assert eng.store.get_ticket(t.id).status == "resolved"
    sol = json.loads((tmp / "solutions.jsonl").read_text(encoding="utf-8"))
    assert sol["solution"] == "تم الإصلاح نهائيًّا." and sol["reopened"] == 1
    # أزرار الدعم خارج جروب الدعم تُتجاهل، والمستخدم لا يؤكد بلاغ غيره
    assert eng.on_button(9, REVIEWERS, f"sp:w:{t.id}") == []
    assert eng.on_button(555, 555, f"fy:{t.id}") == []


def test_sla_warn_then_breach_once(env):
    eng, fa, jira, img, _ = env
    clock = Clock(NOW)
    eng.clock = clock
    t = escalate_high(eng, fa, img)  # مرتفع: 16 ساعة عمل من الأحد 10:00 ← الثلاثاء 10:00
    assert eng.followup.check_sla() == []
    clock.t = datetime(2026, 12, 14, 16, 0, tzinfo=CAIRO)   # 14 ساعة = 87.5%
    outs = eng.followup.check_sla()
    assert len(outs) == 1 and outs[0].text.startswith("⏳") and "2.0 ساعة" in outs[0].text
    assert eng.followup.check_sla() == []                   # لا تكرار
    clock.t = datetime(2026, 12, 15, 10, 30, tzinfo=CAIRO)
    outs = eng.followup.check_sla()
    assert outs[0].text.startswith("⛔") and "الإدارة المختصة" in outs[0].text
    assert eng.followup.check_sla() == []


def test_sla_ignores_council_tickets_by_default(env):
    eng, fa, jira, img, _ = env
    register(eng)
    fa.shots = [shot()]
    eng.reviewers_chat_id = None
    eng.on_text(USER, USER, "عايز تصحيح اسم المدعي")
    eng.on_button(USER, USER, "w:problem")
    eng.on_media(USER, USER, "photo", str(img), "image/jpeg")
    fa.analysis = analysis(responsibility="data_correction", needs_escalation=True)
    eng.on_button(USER, USER, "s:skip")
    t = eng.store.tickets()[0]
    assert t.status == "escalated" and t.due_at is None
    eng.clock = Clock(NOW + timedelta(days=30))
    assert eng.followup.check_sla() == []


def test_reviewer_reminder_once(env):
    eng, fa, jira, img, _ = env
    register(eng)
    fa.analysis = analysis(intent="how_to")
    eng.on_text(USER, USER, "ازاي اعمل تقدير رسوم")
    eng.on_button(USER, USER, "w:howto")
    d = eng.store.drafts("pending")[0]
    d.created_at = NOW.isoformat()
    eng.store.save_draft(d)
    eng.clock = Clock(NOW + timedelta(minutes=20))
    assert eng.followup.remind_reviewers() == []
    eng.clock = Clock(NOW + timedelta(minutes=45))
    outs = eng.followup.remind_reviewers()
    assert outs[0].chat_id == REVIEWERS and f"#{d.id}" in outs[0].text
    assert eng.followup.remind_reviewers() == []


def test_my_tickets(env):
    eng, fa, jira, img, _ = env
    escalate_high(eng, fa, img)
    outs = eng.on_button(USER, USER, "m:mine")
    assert "LOCAL-1" in outs[0].text and "مسجَّل وينتظر الفحص" in outs[0].text and "الموعد المتوقع" in outs[0].text


def test_adf_text_roundtrip():
    assert adf_text(adf(["سطر 1", "سطر 2"])) == "سطر 1\nسطر 2\n"


def test_jira_sync_forwards_only_public_comments(env):
    eng, fa, _, img, _ = env
    state = {"cat": "indeterminate", "status": "In Progress", "comments": []}

    def handler(req: httpx.Request):
        if req.method == "POST" and req.url.path == "/rest/api/3/issue":
            return httpx.Response(201, json={"key": "CMS-9"})
        if req.method == "GET" and req.url.path == "/rest/api/3/issue/CMS-9":
            return httpx.Response(200, json={"fields": {
                "status": {"name": state["status"], "statusCategory": {"key": state["cat"]}},
                "resolution": None, "comment": {"comments": state["comments"]}}})
        return httpx.Response(204)

    eng.jira = JiraClient("https://x.atlassian.net", "a@b.c", "t", transport=httpx.MockTransport(handler))
    escalate_high(eng, fa, img)
    state["comments"] = [{"id": "1", "body": adf(["ملاحظة داخلية: المشكلة في قاعدة البيانات"])},
                         {"id": "2", "body": adf(["للمستخدم: جارٍ الفحص مع فريق التطوير"])}]
    outs = eng.followup.sync_jira()
    msgs = texts(outs, USER)
    assert "بدأ العمل" in msgs[0] and "جارٍ الفحص مع فريق التطوير" in msgs[1]
    assert not any("داخلية" in m for m in msgs)
    assert eng.followup.sync_jira() == []  # لا تكرار
    state.update(cat="done", status="Done")
    state["comments"].append({"id": "3", "body": adf(["للمستخدم: تم إصلاح الرول في التحديث الأخير."])})
    outs = eng.followup.sync_jira()
    assert "تم إصلاح الرول" in outs[0].text and outs[0].buttons
    assert eng.store.tickets()[0].status == "solved"
    assert eng.followup.sync_jira() == []  # المغلق لا يُتابع
