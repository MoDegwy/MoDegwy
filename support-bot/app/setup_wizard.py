"""معالج الإعداد: يكتب ملف .env تلقائيًّا بدل تعديله يدويًّا.

    python -m app.setup_wizard          (يتخطى الإعداد لو كان مكتملًا)
    python -m app.setup_wizard --force  (إعادة الإعداد من الأول)

- يسأل عن توكن البوت ويتحقق منه عند تيليجرام.
- يتحقق من إعدادات BotFather (السماح بالجروبات، وإيقاف وضع الخصوصية).
- يكتشف الجروبات التي أُضيف إليها البوت ويعرف رقم كل جروب وحده (بدون المتصفح).
- يرسل رسالة تأكيد داخل كل جروب، ثم يكتب الأرقام في .env.

رسائل الشاشة بالإنجليزية لأن نافذة الأوامر في ويندوز لا تعرض العربية بشكل صحيح.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import httpx

from app.core.config import ROOT

API = "https://api.telegram.org/bot{token}/{method}"
KEYS = ("TELEGRAM_BOT_TOKEN", "SUPPORT_CHAT_ID", "REVIEWERS_CHAT_ID")


class TelegramError(Exception):
    pass


def call(token: str, method: str, client: httpx.Client | None = None, **params) -> dict | list:
    c = client or httpx.Client(timeout=20)
    try:
        r = c.post(API.format(token=token, method=method), json=params or None)
    except httpx.HTTPError as e:
        raise TelegramError(f"Cannot reach Telegram ({e.__class__.__name__}). Check the internet connection.") from e
    data = r.json()
    if not data.get("ok"):
        if data.get("error_code") == 401:
            raise TelegramError("The token is wrong. Copy it again from BotFather (/mybots > your bot > API Token).")
        raise TelegramError(data.get("description", "Telegram error"))
    return data["result"]


def read_env(path: Path) -> dict[str, str]:
    out = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    return out


def write_env(path: Path, values: dict[str, str], template: Path) -> None:
    """يحدّث القيم المطلوبة ويحافظ على باقي الأسطر والتعليقات."""
    lines = (path if path.exists() else template).read_text(encoding="utf-8-sig").splitlines() \
        if (path.exists() or template.exists()) else []
    done = set()
    for i, line in enumerate(lines):
        k = line.split("=", 1)[0].strip()
        if "=" in line and not line.lstrip().startswith("#") and k in values:
            lines[i] = f"{k}={values[k]}"
            done.add(k)
    lines += [f"{k}={v}" for k, v in values.items() if k not in done]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def find_groups(updates: list[dict]) -> dict[int, str]:
    groups: dict[int, str] = {}
    for u in updates:
        for key in ("message", "edited_message", "my_chat_member", "channel_post"):
            chat = (u.get(key) or {}).get("chat") or {}
            if chat.get("type") in ("group", "supergroup"):
                groups[chat["id"]] = chat.get("title", "")
    # جروب تحوّل إلى supergroup: يُستخدم الرقم الجديد فقط
    for u in updates:
        m = u.get("message") or {}
        if m.get("migrate_to_chat_id"):
            groups.pop(m["chat"]["id"], None)
    return groups


def guess(groups: dict[int, str]) -> tuple[int | None, int | None]:
    rev = [g for g, t in groups.items() if "مراجع" in t or "review" in t.lower()]
    sup = [g for g, t in groups.items() if g not in rev and ("دعم" in t or "support" in t.lower())]
    return (sup[0] if len(sup) == 1 else None), (rev[0] if len(rev) == 1 else None)


def ask(prompt: str) -> str:
    return input(prompt).strip()


def run(force: bool = False, env_path: Path | None = None, client: httpx.Client | None = None) -> int:
    env_path = env_path or ROOT / ".env"
    env = read_env(env_path)
    token = env.get("TELEGRAM_BOT_TOKEN", "")

    if not force and all(env.get(k) for k in KEYS):
        try:
            me = call(token, "getMe", client)
            print(f"[OK] Settings found. Bot: @{me['username']}")
            return 0
        except TelegramError as e:
            print(f"[!] {e}")
            token = ""

    print("\n=== Bot setup ===\n")
    while True:
        if not token:
            token = ask("Paste the bot TOKEN from BotFather, then press Enter:\n> ").removeprefix("bot")
        try:
            me = call(token, "getMe", client)
            break
        except TelegramError as e:
            print(f"[!] {e}\n")
            token = ""
    user = me["username"]
    print(f"\n[OK] Token is correct. Your bot is: @{user}\n")
    if not me.get("can_join_groups", True):
        print("[!] The bot cannot join groups. In BotFather: /mybots > @%s > Bot Settings > "
              "Allow Groups? > Turn groups on\n" % user)
    if not me.get("can_read_all_group_messages"):
        print("[!] Privacy mode is ON. In BotFather send /setprivacy, tap @%s, then tap Disable.\n"
              "    (The bot must read what reviewers and the support team write.)\n" % user)

    print(f"Now, in Telegram:\n  1) Add @{user} to the SUPPORT group and to the REVIEWERS group.\n"
          f"  2) In EACH group send this message:   /start@{user}\n")
    while True:
        ask("When you have done that, press Enter... ")
        try:
            groups = find_groups(call(token, "getUpdates", client))
        except TelegramError as e:
            print(f"[!] {e}")
            continue
        if len(groups) >= 2:
            break
        print(f"[!] Found {len(groups)} group(s), need 2. Make sure the bot is in both groups and "
              f"send /start@{user} again in each one.\n")

    support, reviewers = guess(groups)
    if not (support and reviewers and support != reviewers):
        ids = list(groups)
        for n, gid in enumerate(ids, 1):
            call(token, "sendMessage", client, chat_id=gid, text=f"🔢 رقم هذا الجروب في معالج الإعداد: {n}")
        print("\nI sent a number into each group. Look at the groups in Telegram.")
        while True:
            try:
                s = int(ask("Number of the SUPPORT group: "))
                r = int(ask("Number of the REVIEWERS group: "))
                if s != r and 1 <= s <= len(ids) and 1 <= r <= len(ids):
                    support, reviewers = ids[s - 1], ids[r - 1]
                    break
            except ValueError:
                pass
            print("[!] Please type two different numbers from the list.")

    call(token, "sendMessage", client, chat_id=support,
         text="✅ تم ربط هذا الجروب بالبوت بوصفه «جروب الدعم الفني». ستصل هنا التذاكر وتنبيهات الـ SLA.")
    call(token, "sendMessage", client, chat_id=reviewers,
         text="✅ تم ربط هذا الجروب بالبوت بوصفه «جروب المراجعين». ستصل هنا مسودات الردود للمراجعة.")
    values = {"TELEGRAM_BOT_TOKEN": token, "SUPPORT_CHAT_ID": str(support), "REVIEWERS_CHAT_ID": str(reviewers)}
    if not env.get("ANALYZER_MODE"):
        values["ANALYZER_MODE"] = "local"
    write_env(env_path, values, ROOT / ".env.example")
    print("\n[OK] Saved. A confirmation message was sent into each group - check that they are correct.\n"
          "     To redo the setup later, run:  setup-bot.bat\n")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    try:
        return run(force=ap.parse_args().force)
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
