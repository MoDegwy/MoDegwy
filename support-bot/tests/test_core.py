import json
from datetime import date, datetime
from zoneinfo import ZoneInfo

import httpx

from app.core import review, sla
from app.core.kb_search import Doc, KnowledgeBase
from app.core.textnorm import tokens
from app.integrations.jira import IssueRequest, JiraClient
from app.integrations.llm import Analysis, ClaudeAnalyzer, build_user_message

CAIRO = ZoneInfo("Africa/Cairo")
SLA = {
    "working_hours": {"days": ["saturday", "sunday", "monday", "tuesday", "wednesday"], "start": "09:00",
                      "end": "17:00", "timezone": "Africa/Cairo"},
}


def cal(holidays=None):
    return sla.Calendar.from_config(SLA, {"holidays": holidays or {}})


def test_business_hours_skip_weekend():
    c = cal()
    # الأربعاء 15:00 + 4 ساعات عمل ← السبت 11:00 (الخميس والجمعة إجازة)
    start = datetime(2026, 12, 9, 15, 0, tzinfo=CAIRO)
    assert c.add_business_hours(start, 4) == datetime(2026, 12, 12, 11, 0, tzinfo=CAIRO)


def test_business_hours_after_hours_and_holiday():
    c = cal({date(2026, 12, 13): "عطلة"})
    # السبت 20:00 ← يبدأ العد الأحد، لكن الأحد عطلة ← الاثنين 09:00 + 2 ساعة
    start = datetime(2026, 12, 12, 20, 0, tzinfo=CAIRO)
    assert c.add_business_hours(start, 2) == datetime(2026, 12, 14, 11, 0, tzinfo=CAIRO)


def test_business_hours_between():
    c = cal()
    a = datetime(2026, 12, 9, 16, 0, tzinfo=CAIRO)   # الأربعاء
    b = datetime(2026, 12, 12, 10, 0, tzinfo=CAIRO)  # السبت
    assert c.business_hours_between(a, b) == 2.0


def test_due_from_real_config():
    c = sla.Calendar.from_config()
    start = datetime(2026, 12, 13, 10, 0, tzinfo=CAIRO)  # الأحد
    assert sla.due_at("critical", start, c) == datetime(2026, 12, 13, 14, 0, tzinfo=CAIRO)
    assert sla.due_at("high", start, c) == datetime(2026, 12, 15, 10, 0, tzinfo=CAIRO)  # يوما عمل
    st = sla.status("high", start, datetime(2026, 12, 14, 18, 0, tzinfo=CAIRO), c)
    assert st["used_hours"] == 15.0 and st["warn"] is True and st["breached"] is False


def test_review_policy():
    cfg = {"mode": "review_all", "always_review": ["severity:critical", "severity:high"],
           "graduation": {"min_reviews": 2, "min_approval_rate": 0.9}, "low_confidence_threshold": 0.7}
    assert review.needs_review(category="x", severity=None, confidence=1, stats={}, cfg=cfg)
    cfg["mode"] = "review_low_confidence"
    good = {"x": {"reviewed": 10, "approved": 10}}
    assert not review.needs_review(category="x", severity=None, confidence=0.9, stats=good, cfg=cfg)
    assert review.needs_review(category="x", severity=None, confidence=0.5, stats=good, cfg=cfg)
    assert review.needs_review(category="y", severity=None, confidence=0.9, stats=good, cfg=cfg)  # لم تتخرج
    assert review.needs_review(category="x", severity="high", confidence=0.99, stats=good, cfg=cfg)
    cfg["mode"] = "audit"
    assert not review.needs_review(category="z", severity="individual", confidence=0.1, stats={}, cfg=cfg)


def test_tokens_fold_and_synonyms():
    assert tokens("الدعوى اتوزعت بالغلط") == tokens("الدعوي توزيع خطأ")
    assert tokens("ازاي اطبع") == tokens("طباعة")


def test_kb_role_filter():
    kb = KnowledgeBase([
        Doc("1", "manuals", "طباعة الرول", "خطوات طباعة الرول من أجندة الجلسات", "a", role="رئيس محكمة / دائرة"),
        Doc("2", "manuals", "تقدير الرسوم", "تقدير الرسوم للدعوى", "b", role="موظف الرسوم"),
        Doc("3", "procedures", "الرول العام", "الرول ورقة الجلسة", "c"),
    ])
    assert [h.doc.id for h in kb.search("طباعة الرول", ["موظف الرسوم"])] == ["3"]
    assert kb.search("طباعة الرول", ["رئيس محكمة / دائرة"])[0].doc.id == "1"


def test_jira_local_and_payload():
    j = JiraClient(None, None, None)
    key = j.create_issue(IssueRequest("SUP", "ملخص", ["سطر 1", "", "سطر 2"], severity="critical", labels=["a b"]))
    assert key == "LOCAL-1"
    f = j.local_issues[0]["fields"]
    assert f["priority"] == {"name": "Highest"} and f["labels"] == ["a_b"]
    assert f["description"]["content"][1] == {"type": "paragraph", "content": []}


def test_jira_http():
    seen = []

    def handler(req: httpx.Request):
        seen.append((req.method, req.url.path))
        if req.url.path == "/rest/api/3/issue":
            return httpx.Response(201, json={"key": "CMS-7"})
        return httpx.Response(200, json=[])

    j = JiraClient("https://x.atlassian.net", "a@b.c", "t", transport=httpx.MockTransport(handler))
    assert j.create_issue(IssueRequest("CMS", "s", ["d"])) == "CMS-7"
    j.attach("CMS-7", "a.jpg", b"123", "image/jpeg")
    assert seen == [("POST", "/rest/api/3/issue"), ("POST", "/rest/api/3/issue/CMS-7/attachments")]
    assert j.browse_url("CMS-7") == "https://x.atlassian.net/browse/CMS-7"


def test_user_message_masks_pii():
    msg = build_user_message("رقم تليفوني 01012345678 والدعوى 123 لسنة 70 ق", {"kind_ar": "موظف"}, [], [], [])
    assert "01012345678" not in msg and "[هاتف]" in msg and "[رقم_دعوى]" in msg


def test_claude_request_shape():
    import anthropic
    import httpx2

    captured = {}
    result = {"intent": "how_to", "category": "أخرى", "screen": "", "responsibility": "usage_error",
              "severity": None, "is_valid_complaint": True, "validity_note_ar": "", "summary_ar": "س",
              "answer_ar": "1. افتح", "confidence": 0.9, "used_sources": [1], "missing_info": [],
              "needs_escalation": False}

    def handler(req):
        captured["body"] = json.loads(req.content)
        captured["beta"] = req.headers.get("anthropic-beta")
        return httpx2.Response(200, json={
            "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
            "stop_reason": "end_turn", "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}})

    client = anthropic.Anthropic(api_key="test", http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))
    a = ClaudeAnalyzer(client=client).analyze(report="سؤال", profile={}, sources=[], examples=[],
                                              screenshot_checks=[])
    assert isinstance(a, Analysis) and a.answer_ar == "1. افتح"
    body = captured["body"]
    assert body["model"] == "claude-opus-5-5"
    assert body["output_config"]["effort"] == "medium" and body["output_config"]["format"]["type"] == "json_schema"
    assert body["fallbacks"] == "default" and "server-side-fallback-2026-07-01" in captured["beta"]
    assert body["system"][0]["cache_control"] == {"type": "ephemeral"}
