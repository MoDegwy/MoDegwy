"""طبقة تيليجرام: تحوّل التحديثات إلى أحداث لمحرك المحادثة، وتنفّذ الرسائل الصادرة.

- الوسائط (صور، فيديو، ملفات) تُنزَّل إلى data/media/<tg_id>/ لتُرفق بتذكرة Jira.
- المحرك متزامن (قد ينتظر ردّ Claude)، فيُشغَّل في خيط منفصل كي لا يتعطل البوت.
- يعمل بالاستطلاع (polling) افتراضيًّا، فلا يحتاج رابطًا عامًّا؛ مناسب للسحابة والخادم الداخلي.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto, Update
from telegram.constants import ChatType
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

from app.core.conversation import Engine, Out

log = logging.getLogger(__name__)

MAX_DOWNLOAD = 20 * 1024 * 1024   # حد تنزيل الملفات عبر Bot API
_LOCK = asyncio.Lock()            # تسلسل معالجة الأحداث: البساطة أولى من التوازي في هذا الحجم


def _markup(buttons) -> InlineKeyboardMarkup | None:
    if not buttons:
        return None
    return InlineKeyboardMarkup([[InlineKeyboardButton(t, callback_data=d) for t, d in row] for row in buttons])


def _chunks(text: str, size: int = 4000) -> list[str]:
    out = []
    while len(text) > size:
        cut = text.rfind("\n", 0, size)
        cut = cut if cut > size // 2 else size
        out.append(text[:cut])
        text = text[cut:]
    return out + [text]


async def send_outs(bot, outs: list[Out]) -> None:
    for o in outs:
        try:
            photos = [p for k, p in o.attachments if k == "photo"]
            videos = [p for k, p in o.attachments if k == "video"]
            docs = [p for k, p in o.attachments if k == "document"]
            parts = _chunks(o.text)
            for i, part in enumerate(parts):
                last = i == len(parts) - 1
                await bot.send_message(o.chat_id, part, reply_markup=_markup(o.buttons) if last and not photos else None)
            if len(photos) == 1:
                with open(photos[0], "rb") as fh:
                    await bot.send_photo(o.chat_id, fh, reply_markup=_markup(o.buttons))
            elif photos:
                files = [open(p, "rb") for p in photos]
                try:
                    await bot.send_media_group(o.chat_id, [InputMediaPhoto(f) for f in files])
                finally:
                    for f in files:
                        f.close()
                if o.buttons:
                    await bot.send_message(o.chat_id, "⬆️", reply_markup=_markup(o.buttons))
            for v in videos:
                if Path(v).stat().st_size <= 50 * 1024 * 1024:
                    with open(v, "rb") as fh:
                        await bot.send_video(o.chat_id, fh, caption="فيديو الشرح")
            for d in docs:
                with open(d, "rb") as fh:
                    await bot.send_document(o.chat_id, fh, filename=Path(d).name)
        except Exception:  # noqa: BLE001 — رسالة فاشلة لا توقف البقية
            log.exception("send failed to %s", o.chat_id)


class TelegramBot:
    def __init__(self, engine: Engine, token: str, media_dir: Path):
        self.engine = engine
        self.media_dir = Path(media_dir)
        self.app = Application.builder().token(token).post_init(self._post_init).build()
        self.app.add_handler(CommandHandler("chatid", self.on_chatid))
        self.app.add_handler(CommandHandler(["update", "stats", "dashboard"], self.on_update_cmd))
        self.app.add_handler(CommandHandler(["start", "menu", "cancel", "profile", "mine"], self.on_command))
        self.app.add_handler(CallbackQueryHandler(self.on_button))
        self.app.add_handler(MessageHandler(filters.PHOTO | filters.VIDEO | filters.Document.ALL, self.on_media))
        self.app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self.on_text))

    async def _run(self, fn, *args) -> None:
        async with _LOCK:
            outs = await asyncio.to_thread(fn, *args)
        await send_outs(self.app.bot, outs)

    @staticmethod
    def _sender(update: Update) -> str | None:
        u = update.effective_user
        return (u.username or u.full_name) if u else None

    async def on_command(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if update.effective_chat.type != ChatType.PRIVATE:
            return
        cmd = update.message.text.split()[0].split("@")[0]
        uid = update.effective_user.id
        fn = self.engine.on_start if cmd in ("/start", "/menu") else None
        if fn:
            await self._run(fn, uid)
        else:
            await self._run(self.engine.on_text, uid, update.effective_chat.id, cmd)

    async def on_chatid(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        """لإعداد البوت: يعرض معرّف الجروب لنسخه إلى SUPPORT_CHAT_ID أو REVIEWERS_CHAT_ID."""
        await update.message.reply_text(f"معرّف هذه المحادثة: {update.effective_chat.id}")

    async def on_update_cmd(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        """أوامر جروبات الفريق: /update (سجل التحديثات)، و/stats و/dashboard (الإحصاءات)."""
        parts = (update.message.text or "").split(maxsplit=1)
        cmd = parts[0].split("@")[0]
        text = f"{cmd} " + (parts[1] if len(parts) > 1 else "")
        await self._run(self.engine.on_text, update.effective_user.id, update.effective_chat.id, text,
                        self._sender(update))

    async def on_text(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        await self._run(self.engine.on_text, update.effective_user.id, update.effective_chat.id,
                        update.message.text, self._sender(update))

    async def on_button(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        q = update.callback_query
        await q.answer()
        try:
            await q.edit_message_reply_markup(None)  # منع الضغط المكرر
        except Exception:  # noqa: BLE001
            pass
        await self._run(self.engine.on_button, q.from_user.id, q.message.chat.id, q.data, self._sender(update))

    async def on_media(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.message
        if msg.chat.type != ChatType.PRIVATE:
            return
        uid = update.effective_user.id
        if msg.photo:
            obj, kind, mime, ext = msg.photo[-1], "photo", "image/jpeg", ".jpg"
        elif msg.video:
            obj, kind, mime = msg.video, "video", msg.video.mime_type or "video/mp4"
            ext = Path(msg.video.file_name or "v.mp4").suffix or ".mp4"
        else:
            obj, kind, mime = msg.document, "document", msg.document.mime_type
            ext = Path(msg.document.file_name or "file").suffix
        if (obj.file_size or 0) > MAX_DOWNLOAD:
            await msg.reply_text("الملف أكبر من 20 ميجابايت. برجاء إرسال مقطع أقصر أو صورة شاشة.")
            return
        dest = self.media_dir / str(uid) / f"{obj.file_unique_id}{ext}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        f = await obj.get_file()
        await f.download_to_drive(dest)
        await self._run(self.engine.on_media, uid, msg.chat.id, kind, str(dest), mime, msg.caption or "")

    async def _post_init(self, app: Application) -> None:
        app.create_task(self._followup_loop())

    async def _followup_loop(self) -> None:
        """متابعة دورية: حالة تذاكر Jira، ومواعيد الـ SLA، وتذكير المراجعين."""
        minutes = self.engine.followup.cfg.get("poll_minutes") or 5
        while True:
            await asyncio.sleep(minutes * 60)
            try:
                await self._run(self.engine.followup.tick)
            except Exception:  # noqa: BLE001
                log.exception("followup tick failed")

    def run(self) -> None:
        self.app.run_polling(allowed_updates=Update.ALL_TYPES)
