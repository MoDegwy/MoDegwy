import json
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.core import sla
from app.core.conversation import Engine
from app.core.kb_search import Doc, KnowledgeBase
from app.core.reference import Reference
from app.core.store import Store
from app.integrations.jira import JiraClient
from app.integrations.llm import Analysis, ScreenshotCheck

USER, REVIEWERS, SUPPORT = 1001, -500, -600
NOW = datetime(2026, 12, 13, 10, 0, tzinfo=ZoneInfo("Africa/Cairo"))  # الأحد


class FakeAnalyzer:
    def __init__(self):
        self.analysis = None
        self.shots: list[ScreenshotCheck] = []
        self.calls = []

    def analyze(self, **kw):
        self.calls.append(kw)
        return self.analysis

    def check_screenshot(self, image, media_type):
        return self.shots.pop(0) if self.shots else None


def shot(**over):
    base = dict(is_screenshot=True, full_screen=True, url_bar_visible=True, url_text="cms.esc.gov.eg",
                role_visible=True, role_text="موظف الرسوم", readable=True, environment="production",
                error_text="حدث خطأ", screen_name="تقدير الرسوم", description_ar="شاشة الرسوم")
    base.update(over)
    return ScreenshotCheck(**base)


def analysis(**over):
    base = dict(intent="problem", category="الإيداع والرسوم", screen="تقدير الرسوم", responsibility="usage_error",
                severity=None, is_valid_complaint=True, validity_note_ar="الإجراء من صلاحية الدور",
                summary_ar="تعذر تقدير الرسوم", answer_ar="1. افتح شاشة الرسوم\n2. اضغط تقدير", confidence=0.8,
                used_sources=[1], missing_info=[], needs_escalation=False)
    base.update(over)
    return Analysis(**base)


@pytest.fixture
def env(tmp_path):
    db = tmp_path / "build" / "reference.sqlite"
    db.parent.mkdir()
    con = sqlite3.connect(db)
    con.execute("create table ref_rows (source text, sheet text, row_idx int, data text)")
    for i, (name, circuit, site) in enumerate([("محكمة القضاء الإداري بالقاهرة والجيزة", "الدائرة الأولى", "الدقي"),
                                               ("المحكمة التأديبية لمحافظة الغربية", "—", "طنطا")]):
        con.execute("insert into ref_rows values ('x','المحاكم',?,?)", (i, json.dumps(
            {"اسم المحكمة": name, "الدائرة (للعليا والقضاء الإداري)": circuit, "المقر": site}, ensure_ascii=False)))
    con.commit()
    con.close()
    kb = KnowledgeBase([Doc("1", "manuals", "تقدير الرسوم", "خطوات تقدير الرسوم", "m.docx", role="موظف الرسوم")])
    fa = FakeAnalyzer()
    jira = JiraClient(None, None, None)
    eng = Engine(store=Store(":memory:"), kb=kb, ref=Reference(db), analyzer=fa, jira=jira,
                 support_chat_id=SUPPORT, reviewers_chat_id=REVIEWERS, reviews_path=tmp_path / "reviews.jsonl",
                 kb_build=tmp_path / "build", cal=sla.Calendar.from_config(), clock=lambda: NOW)
    img = tmp_path / "s.jpg"
    img.write_bytes(b"\xff\xd8fake")
    return eng, fa, jira, img, tmp_path


def texts(outs, chat=None):
    return [o.text for o in outs if chat is None or o.chat_id == chat]


def register(eng):
    eng.on_start(USER)
    eng.on_button(USER, USER, "k:employee")
    eng.on_button(USER, USER, "r:fees")
    outs = eng.on_text(USER, USER, "القضاء الإداري الدائرة الأولى")
    assert outs[0].buttons[0][0][0].startswith("محكمة القضاء الإداري")
    eng.on_button(USER, USER, "c:0")
    outs = eng.on_text(USER, USER, "ahmed.ali")
    assert "تم تسجيل" in outs[0].text
    u = eng.store.get_user(USER)
    assert u.registered and u.role == "fees" and u.site == "الدقي"


def report_problem(eng, fa, img, shots):
    fa.shots = list(shots)
    eng.on_text(USER, USER, "مش قادر اعمل تقدير رسوم للدعوى 123 لسنة 70 ق")
    outs = eng.on_button(USER, USER, "w:problem")
    assert "صورة شاشة" in outs[0].text
    return outs


def test_registration_requires_valid_username(env):
    eng, *_ = env
    eng.on_start(USER)
    eng.on_button(USER, USER, "k:judge")
    eng.on_button(USER, USER, "r:court_president")
    eng.on_text(USER, USER, "التأديبية الغربية")
    eng.on_button(USER, USER, "c:0")
    assert "غير صحيح" in eng.on_text(USER, USER, "اسم فيه مسافات")[0].text
    assert not eng.store.get_user(USER).registered


def test_bad_screenshot_rejected_then_usage_error_reviewed_and_solved(env):
    eng, fa, jira, img, tmp = env
    register(eng)
    report_problem(eng, fa, img, [shot(url_bar_visible=False, role_visible=False), shot()])
    outs = eng.on_media(USER, USER, "photo", str(img), "image/jpeg")
    assert "الرابط في أعلى الصفحة غير ظاهر" in outs[0].text and "الدور الحالي غير ظاهر" in outs[0].text
    outs = eng.on_media(USER, USER, "photo", str(img), "image/jpeg")
    assert texts(outs)[0] == "تم استلام الصورة ✅" and "الخطوات" in outs[-1].text

    fa.analysis = analysis()
    outs = eng.on_text(USER, USER, "فتحت الشاشة وضغطت حفظ")
    assert "جارٍ مراجعة الرد" in texts(outs, USER)[0]
    card = [o for o in outs if o.chat_id == REVIEWERS][0]
    assert "مسودة رد تنتظر المراجعة" in card.text and card.attachments  # صورة الشاشة مع البطاقة
    # البحث مقيد بدور المستخدم، والصورة المفحوصة وصلت للتحليل
    assert fa.calls[0]["sources"][0]["title"] == "تقدير الرسوم"
    assert fa.calls[0]["screenshot_checks"][0]["error_text"] == "حدث خطأ"
    draft_id = int(card.buttons[0][0][1].split(":")[2])

    outs = eng.on_button(77, REVIEWERS, f"rv:a:{draft_id}", "reviewer1")
    assert "1. افتح شاشة الرسوم" in texts(outs, USER)[0]
    assert "هل تم حل المشكلة" in texts(outs, USER)[1]
    ticket = eng.store.tickets()[0]
    assert ticket.status == "awaiting_confirm" and ticket.case_number.startswith("123 لسنة 70")
    outs = eng.on_button(USER, USER, f"y:{ticket.id}")
    assert eng.store.get_ticket(ticket.id).status == "resolved"
    rec = [json.loads(l) for l in (tmp / "reviews.jsonl").read_text(encoding="utf-8").splitlines()]
    assert rec[0]["outcome"] == "approved" and rec[0]["reviewer"] == "reviewer1"
    assert not jira.local_issues  # خطأ استخدام: لا تذكرة


def test_app_bug_reviewer_edits_then_escalates_with_sla(env):
    eng, fa, jira, img, tmp = env
    register(eng)
    report_problem(eng, fa, img, [shot()])
    eng.on_media(USER, USER, "photo", str(img), "image/jpeg")
    fa.analysis = analysis(responsibility="application_bug", severity="high", needs_escalation=True,
                           answer_ar="سيتم تحويل البلاغ للشركة")
    outs = eng.on_button(USER, USER, "s:skip")
    card = [o for o in outs if o.chat_id == REVIEWERS][0]
    draft_id = int(card.buttons[0][0][1].split(":")[2])

    assert "اكتب الرد الصحيح" in eng.on_button(77, REVIEWERS, f"rv:e:{draft_id}", "rev")[0].text
    assert eng.on_text(55, REVIEWERS, "رسالة من مراجع آخر") == []  # غير المعدِّل لا يؤثر
    outs = eng.on_text(77, REVIEWERS, "نعتذر، جارٍ تحويل البلاغ للشركة المطورة.", "rev")
    assert texts(outs, USER)[0] == "نعتذر، جارٍ تحويل البلاغ للشركة المطورة."
    assert "LOCAL-1" in texts(outs, USER)[1] and "الأحد 2026-12-13" not in texts(outs, USER)[1]
    assert "الثلاثاء 2026-12-15 الساعة 10:00" in texts(outs, USER)[1]  # يوما عمل من الأحد 10:00
    support = texts(outs, SUPPORT)[0]
    assert support.startswith("🟠") and "الحساب: ahmed.ali" in support and "محكمة القضاء الإداري" in support
    issue = jira.local_issues[0]["fields"]
    assert issue["priority"] == {"name": "High"} and "application_bug" in issue["labels"]
    t = eng.store.tickets()[0]
    assert t.status == "escalated" and t.jira_key == "LOCAL-1" and t.due_at
    assert eng.store.get_draft(draft_id).status == "edited"


def test_reclassify_to_critical_adds_phone_banner(env):
    eng, fa, jira, img, _ = env
    register(eng)
    report_problem(eng, fa, img, [shot()])
    eng.on_media(USER, USER, "photo", str(img), "image/jpeg")
    fa.analysis = analysis(responsibility="usage_error")
    outs = eng.on_button(USER, USER, "s:skip")
    did = int([o for o in outs if o.chat_id == REVIEWERS][0].buttons[0][0][1].split(":")[2])
    eng.on_button(77, REVIEWERS, f"rv:c:{did}")
    eng.on_button(77, REVIEWERS, f"rv:r:{did}:application_bug")
    outs = eng.on_button(77, REVIEWERS, f"rv:s:{did}:critical")
    assert "الخطورة: critical" in outs[-1].text
    outs = eng.on_button(77, REVIEWERS, f"rv:a:{did}", "rev")
    assert texts(outs, SUPPORT)[0].startswith("🚨 عطل حرج")
    assert eng.store.get_draft(did).status == "reclassified"


def test_reject_escalates_without_sending_draft(env):
    eng, fa, jira, img, _ = env
    register(eng)
    report_problem(eng, fa, img, [shot()])
    eng.on_media(USER, USER, "photo", str(img), "image/jpeg")
    fa.analysis = analysis(answer_ar="رد خاطئ")
    outs = eng.on_button(USER, USER, "s:skip")
    did = int([o for o in outs if o.chat_id == REVIEWERS][0].buttons[0][0][1].split(":")[2])
    outs = eng.on_button(77, REVIEWERS, f"rv:x:{did}")
    assert "رد خاطئ" not in " ".join(texts(outs, USER))
    assert jira.local_issues and eng.store.tickets()[0].status == "escalated"
    # الضغط المكرر لا يعيد التنفيذ
    assert "روجعت بالفعل" in eng.on_button(77, REVIEWERS, f"rv:a:{did}")[0].text


def test_test_environment_screenshot_rejected(env):
    eng, fa, jira, img, _ = env
    register(eng)
    report_problem(eng, fa, img, [shot(environment="test", url_text="cms-test.esc.gov.eg")])
    outs = eng.on_media(USER, USER, "photo", str(img), "image/jpeg")
    assert "بيئة اختبار" in outs[0].text and eng.store.tickets()[0].status == "rejected"


def test_howto_without_reviewers_then_not_solved_requires_screenshot(env):
    eng, fa, jira, img, _ = env
    eng.reviewers_chat_id = None
    register(eng)
    fa.analysis = analysis(intent="how_to", responsibility="usage_error")
    eng.on_text(USER, USER, "ازاي اعمل تقدير رسوم؟")
    outs = eng.on_button(USER, USER, "w:howto")
    assert "1. افتح" in outs[0].text and "هل تم حل" in outs[1].text
    tid = eng.store.tickets()[0].id
    outs = eng.on_button(USER, USER, f"n:{tid}")
    assert "صورة الشاشة" in outs[0].text and not jira.local_issues
    fa.shots = [shot()]
    outs = eng.on_media(USER, USER, "photo", str(img), "image/jpeg")
    assert jira.local_issues and any("LOCAL-1" in t for t in texts(outs, USER))


def test_group_messages_ignored_and_reviewer_buttons_only_in_reviewers_chat(env):
    eng, *_ = env
    assert eng.on_text(5, -999, "مرحبا") == []
    assert eng.on_button(5, USER, "rv:a:1") == []


def test_analyzer_failure_escalates_safely(env):
    eng, fa, jira, img, _ = env
    eng.reviewers_chat_id = None
    register(eng)
    report_problem(eng, fa, img, [shot()])
    eng.on_media(USER, USER, "photo", str(img), "image/jpeg")
    fa.analysis = None
    outs = eng.on_button(USER, USER, "s:skip")
    assert "إحالة" in outs[0].text and jira.local_issues
