import json
import os

import httpx

from app import setup_wizard as w
from app.core import config

TOKEN = "123:ABC"
UPDATES = [
    {"message": {"chat": {"id": -1001, "type": "supergroup", "title": "الدعم الفني – التقاضي الإلكتروني"}}},
    {"message": {"chat": {"id": -1002, "type": "supergroup", "title": "مراجعة ردود البوت"}}},
    {"message": {"chat": {"id": 55, "type": "private"}}},
    {"message": {"chat": {"id": -9, "type": "group", "title": "قديم"}, "migrate_to_chat_id": -1001}},
]


def client(updates=UPDATES, privacy_off=True):
    sent = []

    def handler(req):
        method = req.url.path.rsplit("/", 1)[-1]
        if "bad" in req.url.path:
            return httpx.Response(401, json={"ok": False, "error_code": 401, "description": "Unauthorized"})
        if method == "getMe":
            res = {"username": "esc_support_bot", "can_join_groups": True, "can_read_all_group_messages": privacy_off}
        elif method == "getUpdates":
            res = updates
        else:
            sent.append(json.loads(req.content))
            res = {}
        return httpx.Response(200, json={"ok": True, "result": res})

    c = httpx.Client(transport=httpx.MockTransport(handler))
    c.sent = sent
    return c


def test_find_and_guess_groups():
    g = w.find_groups(UPDATES)
    assert g == {-1001: UPDATES[0]["message"]["chat"]["title"], -1002: "مراجعة ردود البوت"}
    assert w.guess(g) == (-1001, -1002)


def test_wizard_writes_env_and_confirms_in_groups(tmp_path, monkeypatch):
    (tmp_path / "x").mkdir()
    answers = iter(["bad-token", TOKEN, ""])
    monkeypatch.setattr(w, "ask", lambda p: next(answers))
    env = tmp_path / ".env"
    env.write_text("# تعليق\nTELEGRAM_BOT_TOKEN=\nSUPPORT_CHAT_ID=\nREVIEWERS_CHAT_ID=\nJIRA_EMAIL=a@b\n", encoding="utf-8")
    c = client()
    assert w.run(env_path=env, client=c) == 0
    vals = w.read_env(env)
    assert vals["TELEGRAM_BOT_TOKEN"] == TOKEN and vals["SUPPORT_CHAT_ID"] == "-1001"
    assert vals["REVIEWERS_CHAT_ID"] == "-1002" and vals["JIRA_EMAIL"] == "a@b" and vals["ANALYZER_MODE"] == "local"
    assert "# تعليق" in env.read_text(encoding="utf-8")
    assert [m["chat_id"] for m in c.sent] == [-1001, -1002]
    # التشغيل التالي: الإعداد مكتمل فلا يسأل شيئًا
    monkeypatch.setattr(w, "ask", lambda p: (_ for _ in ()).throw(AssertionError("asked")))
    assert w.run(env_path=env, client=client()) == 0


def test_wizard_asks_numbers_when_titles_unclear(tmp_path, monkeypatch):
    ups = [{"message": {"chat": {"id": -1, "type": "group", "title": "A"}}},
           {"message": {"chat": {"id": -2, "type": "group", "title": "B"}}}]
    answers = iter([TOKEN, "", "2", "1"])
    monkeypatch.setattr(w, "ask", lambda p: next(answers))
    env = tmp_path / ".env"
    c = client(ups)
    assert w.run(env_path=env, client=c) == 0
    vals = w.read_env(env)
    assert (vals["SUPPORT_CHAT_ID"], vals["REVIEWERS_CHAT_ID"]) == ("-2", "-1")
    assert "رقم هذا الجروب" in c.sent[0]["text"]


def test_load_env_file(tmp_path, monkeypatch):
    p = tmp_path / ".env"
    p.write_text('# x\nX_TEST_A=1\nX_TEST_B="two"  # note\nX_TEST_C=\n', encoding="utf-8")
    monkeypatch.setenv("X_TEST_A", "kept")
    monkeypatch.delenv("X_TEST_B", raising=False)
    config.load_env_file(p)
    assert os.environ["X_TEST_A"] == "kept" and os.environ["X_TEST_B"] == "two" and "X_TEST_C" not in os.environ
    monkeypatch.delenv("X_TEST_B")
