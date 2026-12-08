"""تشغيل البوت: python -m app.main"""
from __future__ import annotations

import logging
import os
import sys

from app.core import config
from app.core.conversation import Engine
from app.core.kb_search import KnowledgeBase
from app.core.reference import Reference
from app.core.store import Store
from app.integrations.jira import JiraClient
from app.integrations.llm import ClaudeAnalyzer, OfflineAnalyzer


def build_engine(s: config.Settings | None = None) -> Engine:
    s = s or config.settings()
    kb_dir = s.kb_build.parent
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        analyzer = ClaudeAnalyzer(model=s.llm_model)
    else:
        logging.warning("لا يوجد مفتاح Claude: يعمل البوت بالبحث فقط، وكل رد يمر على المراجع.")
        analyzer = OfflineAnalyzer()
    if not s.jira_enabled:
        logging.warning("Jira غير مُعدّ: التذاكر تُسجَّل محليًّا بمفاتيح LOCAL-n.")
    if not s.reviewers_chat_id:
        logging.warning("لم يُحدَّد جروب المراجعين (REVIEWERS_CHAT_ID): الردود ستُرسل دون مراجعة.")
    return Engine(
        store=Store(s.data_dir / "bot.sqlite"),
        kb=KnowledgeBase.load(s.kb_build, kb_dir),
        ref=Reference(s.kb_build / "reference.sqlite"),
        analyzer=analyzer,
        jira=JiraClient(s.jira_base_url, s.jira_email, s.jira_api_token),
        support_chat_id=s.support_chat_id,
        reviewers_chat_id=s.reviewers_chat_id,
        reviews_path=kb_dir / "reviews.jsonl",
        kb_build=s.kb_build,
    )


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    s = config.settings()
    if not s.telegram_token:
        print("TELEGRAM_BOT_TOKEN غير مُعرَّف. انسخ .env.example إلى .env واملأ القيم.", file=sys.stderr)
        return 2
    if config.load("review").get("mode") != "audit" and not s.reviewers_chat_id:
        print("وضع المراجعة مفعّل ولم يُحدَّد جروب المراجعين. عرّف REVIEWERS_CHAT_ID "
              "(أضف البوت للجروب واكتب فيه /chatid)، حتى لا يخرج رد دون مراجعة.", file=sys.stderr)
        return 2
    from app.telegram_bot import TelegramBot

    TelegramBot(build_engine(s), s.telegram_token, s.data_dir / "media").run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
