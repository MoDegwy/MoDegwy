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
from app.integrations.llm import ClaudeAnalyzer
from app.integrations.local import HybridAnalyzer, LocalAnalyzer


def make_analyzer(s: config.Settings, kb_dir):
    """ANALYZER_MODE: local (بدون Claude) | hybrid (Claude عند انخفاض الثقة فقط) | claude.
    الافتراضي: local لو لا يوجد مفتاح، وclaude لو وُجد."""
    has_key = bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))
    mode = (os.environ.get("ANALYZER_MODE") or ("claude" if has_key else "local")).strip().lower()
    if mode in ("hybrid", "claude") and not has_key:
        logging.warning("ANALYZER_MODE=%s يحتاج مفتاح Claude؛ سيعمل البوت محليًّا.", mode)
        mode = "local"
    local = LocalAnalyzer(kb_dir)
    if not local.ocr:
        logging.warning("tesseract غير مثبت: فحص صور الشاشة محليًّا معطّل، ويتولاه المراجع.")
    logging.info("وضع التحليل: %s", mode)
    if mode == "claude":
        return ClaudeAnalyzer(model=s.llm_model)
    if mode == "hybrid":
        return HybridAnalyzer(local, ClaudeAnalyzer(model=s.llm_model))
    return local


def build_engine(s: config.Settings | None = None) -> Engine:
    s = s or config.settings()
    kb_dir = s.kb_build.parent
    analyzer = make_analyzer(s, kb_dir)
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
        reports_dir=s.data_dir / "reports",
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
