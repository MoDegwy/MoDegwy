from datetime import datetime

from app.core.reports import compute, render_html, text_summary
from tests.test_conversation import NOW, REVIEWERS, SUPPORT, USER, analysis, env, shot  # noqa: F401
from tests.test_followup import CAIRO, Clock, escalate_high


def solve(eng, t, text="تم الإصلاح."):
    eng.on_button(9, SUPPORT, f"sp:d:{t.id}", "eng1")
    eng.on_text(9, SUPPORT, text, "eng1")
    eng.on_button(USER, USER, f"fy:{t.id}")


def auto_resolved(eng, fa, img):
    fa.shots = [shot()]
    eng.on_text(USER, USER, "ازاي اقدر الرسوم")
    eng.on_button(USER, USER, "w:problem")
    eng.on_media(USER, USER, "photo", str(img), "image/jpeg")
    fa.analysis = analysis()
    outs = eng.on_button(USER, USER, "s:skip")
    did = int([o for o in outs if o.chat_id == REVIEWERS][0].buttons[0][0][1].split(":")[2])
    eng.on_button(77, REVIEWERS, f"rv:a:{did}", "rev")
    t = eng.store.tickets()[-1]
    eng.on_button(USER, USER, f"y:{t.id}")
    return t


def test_metrics_auto_rate_sla_and_reviews(env):
    eng, fa, jira, img, _ = env
    fa.name = "local"
    clock = Clock(NOW)
    eng.clock = clock
    t = escalate_high(eng, fa, img)
    clock.t = datetime(2026, 12, 14, 11, 0, tzinfo=CAIRO)  # قبل الموعد (الثلاثاء 10:00)
    solve(eng, t)
    auto_resolved(eng, fa, img)

    m = compute(eng, 30)
    assert (m["total"], m["auto"], m["escalated"], m["vendor"]) == (2, 1, 1, 1)
    assert m["auto_rate"] == 0.5
    assert m["sla"]["high"]["met"] == 1 and m["sla_compliance"] == 1.0
    assert m["sla"]["high"]["avg_hours"] == 9.0  # الأحد 10:00 ← الإثنين 11:00 بساعات العمل
    assert m["reviews"]["reviewed"] == 2 and m["reviews"]["approved"] == 2
    assert ("الإيداع والرسوم", 2) in m["categories"]
    assert dict(m["sites"]) == {"الدقي": 2}
    assert dict(m["engines"]) == {"المحلّل المحلي": 2}
    s = text_summary(m)
    assert "نسبة الحل الآلي 50%" in s and "الالتزام بالـ SLA: 100%" in s


def test_breach_counted(env):
    eng, fa, jira, img, _ = env
    clock = Clock(NOW)
    eng.clock = clock
    escalate_high(eng, fa, img)
    clock.t = datetime(2026, 12, 15, 12, 0, tzinfo=CAIRO)
    m = compute(eng, 30)
    assert m["sla"]["high"]["breached"] == 1 and m["sla_compliance"] == 0.0 and m["open_escalated"] == 1


def test_commands_only_in_staff_groups(env):
    eng, fa, jira, img, _ = env
    eng.clock = Clock(NOW)
    escalate_high(eng, fa, img)
    assert eng.on_text(USER, USER, "/stats") != [] and "📊" not in eng.on_text(USER, USER, "/stats")[0].text
    out = eng.on_text(9, SUPPORT, "/stats@esc_bot 7")
    assert out[0].chat_id == SUPPORT and "آخر 7 يوم" in out[0].text
    out = eng.on_text(9, REVIEWERS, "/dashboard")
    kinds = [k for k, _ in out[0].attachments]
    assert kinds == ["document", "document"]
    html_doc = open(out[0].attachments[0][1], encoding="utf-8").read()
    assert 'dir="rtl"' in html_doc and "الالتزام باتفاقية مستوى الخدمة" in html_doc
    csv_doc = open(out[0].attachments[1][1], encoding="utf-8-sig").read()
    assert "ahmed.ali" not in csv_doc and str(USER) not in csv_doc and "مرتفع" in csv_doc


def test_weekly_report_once_on_wednesday(env):
    eng, fa, jira, img, _ = env
    clock = Clock(datetime(2026, 12, 15, 16, 30, tzinfo=CAIRO))  # الثلاثاء
    eng.clock = clock
    assert eng.reports.tick() == []
    clock.t = datetime(2026, 12, 16, 15, 0, tzinfo=CAIRO)        # الأربعاء قبل الموعد
    assert eng.reports.tick() == []
    clock.t = datetime(2026, 12, 16, 16, 5, tzinfo=CAIRO)
    out = eng.reports.tick()
    assert [o.chat_id for o in out] == [SUPPORT, REVIEWERS] and "التقرير الأسبوعي" in out[0].text
    assert eng.reports.tick() == []
    clock.t = datetime(2026, 12, 23, 16, 5, tzinfo=CAIRO)        # الأسبوع التالي
    assert len(eng.reports.tick()) == 2


def test_empty_period_renders(env):
    eng, *_ = env
    eng.clock = Clock(NOW)
    m = compute(eng, 7)
    assert m["total"] == 0 and m["auto_rate"] is None
    assert "لا توجد بلاغات" in render_html(m) and "—" in text_summary(m)
