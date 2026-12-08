"""تحميل ملفات الإعدادات (config/*.yaml) ومتغيرات البيئة."""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = Path(os.environ.get("BOT_CONFIG_DIR", ROOT / "config"))


@lru_cache(maxsize=None)
def load(name: str) -> dict:
    path = CONFIG_DIR / f"{name}.yaml"
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


@dataclass(frozen=True)
class Settings:
    telegram_token: str | None
    support_chat_id: int | None
    reviewers_chat_id: int | None
    jira_base_url: str | None
    jira_email: str | None
    jira_api_token: str | None
    data_dir: Path
    kb_build: Path
    llm_model: str

    @property
    def jira_enabled(self) -> bool:
        return bool(self.jira_base_url and self.jira_email and self.jira_api_token)


def _int(name: str) -> int | None:
    v = os.environ.get(name)
    return int(v) if v else None


def load_env_file(path: Path | None = None) -> None:
    """قراءة ملف .env (عند التشغيل بدون Docker). القيم الموجودة في البيئة لها الأولوية."""
    path = path or ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key, val = key.strip(), val.split(" #", 1)[0].strip().strip('"').strip("'")
        if key and val and key not in os.environ:
            os.environ[key] = val


def settings() -> Settings:
    load_env_file()
    review = load("review")
    return Settings(
        telegram_token=os.environ.get("TELEGRAM_BOT_TOKEN"),
        support_chat_id=_int("SUPPORT_CHAT_ID"),
        reviewers_chat_id=_int("REVIEWERS_CHAT_ID") or review.get("reviewers_chat_id"),
        jira_base_url=os.environ.get("JIRA_BASE_URL"),
        jira_email=os.environ.get("JIRA_EMAIL"),
        jira_api_token=os.environ.get("JIRA_API_TOKEN"),
        data_dir=Path(os.environ.get("BOT_DATA_DIR", ROOT / "data")),
        kb_build=Path(os.environ.get("KB_BUILD_DIR", ROOT / "kb" / "build")),
        llm_model=os.environ.get("CLAUDE_MODEL", "claude-opus-5-5"),
    )
