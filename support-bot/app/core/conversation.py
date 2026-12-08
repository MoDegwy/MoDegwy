"""محرك المحادثة: آلة حالات مستقلة عن تيليجرام.

يستقبل أحداثًا (نص، زر، وسائط) ويعيد قائمة رسائل صادرة (Out) تنفذها طبقة تيليجرام.
بهذا يمكن اختبار المسار كله دون اتصال بتيليجرام.

مسار المستخدم:
  التسجيل: نوع المستخدم ← الدور ← المحكمة ← الحساب (مرة واحدة)
  البلاغ:  الوصف ← صورة الشاشة (إجباري، تُفحص) ← السيناريو ورقم الدعوى (اختياري)
           ← التحليل ← المراجعة (حسب وضع المراجعة) ← الرد ← التأكيد أو التصعيد (Jira + جروب الدعم)
  السؤال:  نص السؤال ← التحليل ← المراجعة ← الرد ← هل أفادك؟
"""
from __future__ import annotations

import logging
import mimetypes
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from app.core import config, review, sla
from app.core.kb_search import KnowledgeBase
from app.core.reference import Reference
from app.core.store import Draft, Store, Ticket, User, now_utc
from app.integrations.jira import IssueRequest, JiraClient
from app.integrations.llm import Analysis, Analyzer

log = logging.getLogger(__name__)

Buttons = list[list[tuple[str, str]]]


@dataclass
class Out:
    chat_id: int
    text: str
    buttons: Buttons | None = None
    attachments: list[tuple[str, str]] = field(default_factory=list)  # (photo|video|document, path)


# --------------------------------------------------------------------- نصوص
T = {
    "welcome": "مرحبًا بكم في الدعم الفني لمنظومة التقاضي الإلكتروني بمجلس الدولة.\n"
               "قبل أول بلاغ نحتاج تسجيل بياناتكم مرة واحدة فقط.\n\nهل أنتم:",
    "ask_role": "اختر الدور على المنظومة:",
    "ask_court": "اكتب اسم المحكمة أو الدائرة (أو جزءًا منه)، مثل: «القضاء الإداري الدائرة الأولى» أو «التأديبية طنطا».",
    "court_none": "لم أجد محكمة مطابقة. برجاء كتابة الاسم بصيغة أخرى.",
    "court_pick": "اختر المحكمة:",
    "ask_username": "اكتب اسم المستخدم (الحساب) الذي تدخل به على المنظومة:",
    "bad_username": "اسم المستخدم غير صحيح. اكتبه كما تكتبه في شاشة الدخول.",
    "registered": "تم تسجيل بياناتكم:\n{profile}\n\nاكتب الآن مشكلتك أو سؤالك، أو اختر من القائمة.",
    "menu": "كيف أساعدكم؟",
    "which": "هل هذا:",
    "ask_desc": "صِف المشكلة باختصار: ماذا كنت تحاول أن تفعل؟ وماذا حدث؟",
    "ask_shot": "أرسل صورة شاشة كاملة وواضحة للمشكلة، يظهر فيها:\n"
                "• الرابط في أعلى الصفحة\n• الدور الحالي\n• رسالة الخطأ إن وُجدت\n\n"
                "(لا تُقبل صورة مصوّرة بالموبايل من بعيد أو مقصوصة)",
    "shot_bad": "الصورة لا تكفي لفحص المشكلة:\n{reasons}\n\nبرجاء إرسال صورة أخرى.",
    "shot_ok": "تم استلام الصورة ✅",
    "shot_need_photo": "برجاء إرسال صورة الشاشة (صورة وليست نصًّا).",
    "ask_scenario": "إن أمكن، اكتب الخطوات التي قمت بها بالترتيب حتى ظهرت المشكلة، ورقم الدعوى إن كانت المشكلة تخص دعوى.",
    "analyzing": "جارٍ فحص البلاغ…",
    "pending_review": "تم استلام بلاغكم، وجارٍ مراجعة الرد. سنوافيكم به في أقرب وقت.",
    "solved_q": "هل تم حل المشكلة؟",
    "thanks": "سعدنا بخدمتكم. يمكنكم كتابة أي مشكلة أخرى في أي وقت.",
    "escalated": "تم تسجيل بلاغكم برقم {key}.\nالجهة المختصة: {who}{due}\nسنبلغكم عند تحديث حالته.",
    "referred": "تمت إحالة بلاغكم إلى المختص، وسنوافيكم بالرد.",
    "cancelled": "تم إلغاء البلاغ الحالي.",
    "open_exists": "لديكم بلاغ قيد المتابعة. أكمل بياناته، أو اضغط إلغاء لبدء بلاغ جديد.",
    "rejected_test": "الصورة من بيئة اختبار أو تدريب، وليست من المنظومة الفعلية. البلاغات تُقبل على بيئة الإنتاج فقط.",
}

RESP_AR = {
    "usage_error": "إرشاد المستخدم", "data_correction": "تصحيح بيانات (أدمن المجلس)",
    "permissions": "صلاحيات (أدمن المجلس)", "infrastructure": "بنية تحتية (المجلس)",
    "application_bug": "عطل في التطبيق (الشركة)", "unknown": "غير محدد",
}
SEV_ICON = {"critical": "🔴", "high": "🟠", "individual": "🟡", None: "🔵"}
WEEKDAY_AR = ["الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد"]


def fmt_time(dt: datetime, cal: sla.Calendar) -> str:
    d = dt.astimezone(cal.tz)
    return f"{WEEKDAY_AR[d.weekday()]} {d:%Y-%m-%d} الساعة {d:%H:%M}"


class Engine:
    def __init__(self, *, store: Store, kb: KnowledgeBase, ref: Reference, analyzer: Analyzer, jira: JiraClient,
                 support_chat_id: int | None, reviewers_chat_id: int | None, reviews_path: Path,
                 kb_build: Path, cal: sla.Calendar | None = None, clock=now_utc, reports_dir: Path | None = None):
        self.store, self.kb, self.ref, self.analyzer, self.jira = store, kb, ref, analyzer, jira
        self.support_chat_id, self.reviewers_chat_id = support_chat_id, reviewers_chat_id
        self.reviews_path = reviews_path
        self.kb_build = Path(kb_build)
        self.reports_dir = Path(reports_dir) if reports_dir else self.kb_build / "reports"
        self.cal = cal or sla.Calendar.from_config()
        self.clock = clock
        self.roles = config.load("roles")
        self.intake = config.load("intake")
        self.routing = config.load("routing")
        self.sla_cfg = config.load("sla")
        from app.core.followup import Followup
        from app.core.incidents import Incidents
        from app.core.learning import Learning
        self.followup = Followup(self)
        self.incidents = Incidents(self)
        self.learning = Learning(self)
        from app.core.reports import Reports
        self.reports = Reports(self)

    # ================================================================ أدوات
    def _role(self, user: User) -> dict:
        for r in self.roles.get(user.kind or "", {}).get("roles", []):
            if r["key"] == user.role:
                return r
        return {"key": user.role, "label_ar": user.role or "", "kb_roles": []}

    def _profile(self, user: User) -> dict:
        return {"kind_ar": self.roles.get(user.kind or "", {}).get("label_ar", ""),
                "role_ar": self._role(user)["label_ar"], "court": user.court, "username": user.username}

    def _profile_text(self, user: User) -> str:
        p = self._profile(user)
        return f"• {p['kind_ar']} – {p['role_ar']}\n• {p['court']}\n• الحساب: {user.username}"

    def _menu(self, chat_id: int, text: str = T["menu"]) -> Out:
        return Out(chat_id, text, [[("📝 الإبلاغ عن مشكلة", "m:problem"), ("❓ سؤال عن طريقة عمل", "m:howto")],
                                   [("📋 بلاغاتي", "m:mine"), ("👤 تعديل بياناتي", "m:profile")]])

    # ================================================================ نقاط الدخول
    def on_start(self, tg_id: int) -> list[Out]:
        user = self.store.get_user(tg_id)
        if user.registered:
            user.state = "idle"
            self.store.save_user(user)
            return [self._menu(tg_id)]
        return self._begin_registration(user)

    def on_text(self, tg_id: int, chat_id: int, text: str, sender: str | None = None) -> list[Out]:
        text = (text or "").strip()
        staff = {c for c in (self.support_chat_id, self.reviewers_chat_id) if c}
        if chat_id in staff and text.split(maxsplit=1)[:1] and \
                text.split(maxsplit=1)[0].split("@")[0] in ("/stats", "/dashboard"):
            return self.reports.on_command(chat_id, text)
        if self.reviewers_chat_id and chat_id == self.reviewers_chat_id:
            return self._reviewer_text(tg_id, text, sender)
        if self.support_chat_id and chat_id == self.support_chat_id:
            if text.split(maxsplit=1)[0].split("@")[0] == "/update":
                parts = text.split(maxsplit=1)
                return self.learning.add_update(parts[1] if len(parts) > 1 else "", sender)
            return self.followup.on_support_text(tg_id, text, sender)
        if chat_id != tg_id:
            return []  # البوت لا يرد على رسائل الجروبات الأخرى
        if text in ("/start", "/menu"):
            return self.on_start(tg_id)
        if text == "/mine":
            return self.followup.my_tickets(tg_id)
        if text == "/cancel":
            return self._cancel(tg_id)
        if text == "/profile":
            return self._begin_registration(self.store.get_user(tg_id))
        user = self.store.get_user(tg_id)
        handler = {
            "reg_court": self._reg_court_text, "reg_username": self._reg_username,
            "ask_desc": self._got_description, "ask_shot": lambda u, t: [Out(u.tg_id, T["shot_need_photo"])],
            "ask_scenario": self._got_scenario, "ask_howto": self._got_howto,
        }.get(user.state)
        if handler:
            return handler(user, text)
        if not user.registered:
            return self._begin_registration(user)
        if self.store.open_ticket_for(tg_id):
            return [Out(tg_id, T["open_exists"], [[("إلغاء البلاغ", "x:cancel")]])]
        # نص حر في الحالة الخاملة: نسأل هل هو مشكلة أم سؤال
        user.state, user.state_data = "which", {"text": text}
        self.store.save_user(user)
        return [Out(tg_id, T["which"], [[("📝 مشكلة أبلّغ عنها", "w:problem"), ("❓ سؤال عن طريقة عمل", "w:howto")]])]

    def on_media(self, tg_id: int, chat_id: int, kind: str, path: str, mime: str | None,
                 caption: str = "") -> list[Out]:
        if chat_id != tg_id:
            return []
        user = self.store.get_user(tg_id)
        if not user.registered:
            return self._begin_registration(user)
        ticket = self.store.open_ticket_for(tg_id)
        if not ticket:
            ticket = self.store.save_ticket(Ticket(id=None, tg_id=tg_id, description=caption))
        mime = mime or mimetypes.guess_type(path)[0] or "application/octet-stream"
        item = {"kind": kind, "path": path, "mime": mime}
        out: list[Out] = []
        if kind == "photo" or (kind == "document" and mime.startswith("image/")):
            check = self._check_screenshot(path, mime)
            item["check"] = check
            ticket.media.append(item)
            if check and check.get("environment") == "test":
                ticket.status = "rejected"
                self.store.save_ticket(ticket)
                user.state = "idle"
                self.store.save_user(user)
                return [Out(tg_id, T["rejected_test"]), self._menu(tg_id)]
            problems = self._screenshot_problems(check)
            attempts = sum(1 for m in ticket.media if "accepted" in m)
            # بعد محاولتين مرفوضتين تُقبل الصورة، ويُترك الحكم للمراجع
            item["accepted"] = not problems or attempts >= 2
            item["problems"] = problems
            if not item["accepted"]:
                self.store.save_ticket(ticket)
                user.state = "ask_shot"
                self.store.save_user(user)
                return [Out(tg_id, T["shot_bad"].format(reasons="\n".join(f"• {p}" for p in problems)))]
            out.append(Out(tg_id, T["shot_ok"]))
        else:
            ticket.media.append(item)
        if caption and caption not in ticket.description:
            ticket.description = (ticket.description + "\n" + caption).strip()
        self.store.save_ticket(ticket)
        return out + self._advance_problem(user, ticket)

    def on_button(self, tg_id: int, chat_id: int, data: str, sender: str | None = None) -> list[Out]:
        if data.startswith("rv:"):
            if not self.reviewers_chat_id or chat_id != self.reviewers_chat_id:
                return []
            return self._review_button(tg_id, data, sender)
        if data.startswith("fq:"):
            if not self.reviewers_chat_id or chat_id != self.reviewers_chat_id:
                return []
            return self.learning.on_button(tg_id, data, sender)
        if data.startswith(("sp:", "ic:", "up:")):
            if not self.support_chat_id or chat_id != self.support_chat_id:
                return []
            if data.startswith("ic:"):
                return self.incidents.on_button(tg_id, data, sender)
            if data.startswith("up:"):
                return self.learning.on_update_button(tg_id, data, sender)
            return self.followup.on_support_button(tg_id, data, sender)
        if chat_id != tg_id:
            return []
        user = self.store.get_user(tg_id)
        kind, _, val = data.partition(":")
        if kind == "k":
            user.kind, user.state = val, "reg_role"
            self.store.save_user(user)
            roles = self.roles[val]["roles"]
            return [Out(tg_id, T["ask_role"], [[(r["label_ar"], f"r:{r['key']}")] for r in roles])]
        if kind == "r":
            user.role, user.state = val, "reg_court"
            self.store.save_user(user)
            return [Out(tg_id, T["ask_court"])]
        if kind == "c":
            if val == "retry":
                return [Out(tg_id, T["ask_court"])]
            options = user.state_data.get("courts") or []
            idx = int(val)
            if idx >= len(options):
                return [Out(tg_id, T["ask_court"])]
            user.court, user.site = options[idx]["label"], options[idx]["site"]
            user.state = "reg_username"
            self.store.save_user(user)
            return [Out(tg_id, T["ask_username"])]
        if kind in ("m", "w"):
            text = user.state_data.get("text", "") if kind == "w" else ""
            if val == "profile":
                return self._begin_registration(user)
            if val == "mine":
                return self.followup.my_tickets(tg_id)
            if val == "problem":
                if self.store.open_ticket_for(tg_id):
                    return [Out(tg_id, T["open_exists"], [[("إلغاء البلاغ", "x:cancel")]])]
                ticket = self.store.save_ticket(Ticket(id=None, tg_id=tg_id, description=text))
                return self._advance_problem(user, ticket)
            if val == "howto":
                if text:
                    return self._got_howto(user, text)
                user.state = "ask_howto"
                self.store.save_user(user)
                return [Out(tg_id, "اكتب سؤالك:")]
        if kind == "s" and val == "skip":
            ticket = self.store.open_ticket_for(tg_id)
            if ticket and user.state == "ask_scenario":
                return self._analyze(user, ticket)
        if kind == "y":
            return self._confirm(user, int(val), solved=True)
        if kind == "n":
            return self._confirm(user, int(val), solved=False)
        if kind == "x":
            return self._cancel(tg_id)
        if kind in ("fy", "fn"):
            return self.followup.on_user_confirm(tg_id, int(val), solved=kind == "fy")
        return []

    # ================================================================ التسجيل
    def _begin_registration(self, user: User) -> list[Out]:
        user.state, user.state_data = "reg_kind", {}
        self.store.save_user(user)
        return [Out(user.tg_id, T["welcome"], [[(self.roles["judge"]["label_ar"], "k:judge"),
                                                 (self.roles["employee"]["label_ar"], "k:employee")]])]

    def _reg_court_text(self, user: User, text: str) -> list[Out]:
        found = self.ref.search_courts(text)
        if not found:
            return [Out(user.tg_id, T["court_none"])]
        user.state_data = {"courts": [{"label": c["label"], "site": c["site"]} for c in found]}
        self.store.save_user(user)
        rows = [[(c["label"][:60], f"c:{i}")] for i, c in enumerate(found)]
        rows.append([("🔎 بحث آخر", "c:retry")])
        return [Out(user.tg_id, T["court_pick"], rows)]

    def _reg_username(self, user: User, text: str) -> list[Out]:
        name = text.strip()
        if not (2 <= len(name) <= 60) or " " in name:
            return [Out(user.tg_id, T["bad_username"])]
        user.username, user.state, user.state_data = name, "idle", {}
        self.store.save_user(user)
        return [self._menu(user.tg_id, T["registered"].format(profile=self._profile_text(user)))]

    # ================================================================ البلاغ
    def _advance_problem(self, user: User, ticket: Ticket) -> list[Out]:
        """يطلب الحقل الإجباري الناقص التالي، أو يبدأ التحليل."""
        if not ticket.description.strip():
            user.state = "ask_desc"
            self.store.save_user(user)
            return [Out(user.tg_id, T["ask_desc"], [[("إلغاء", "x:cancel")]])]
        if not self._has_valid_screenshot(ticket):
            user.state = "ask_shot"
            self.store.save_user(user)
            return [Out(user.tg_id, T["ask_shot"], [[("إلغاء", "x:cancel")]])]
        if ticket.analysis.get("force_escalate"):
            user.state = "idle"
            self.store.save_user(user)
            return self._escalate(ticket)
        if not ticket.scenario and user.state != "ask_scenario":
            user.state = "ask_scenario"
            self.store.save_user(user)
            return [Out(user.tg_id, T["ask_scenario"], [[("تخطّي", "s:skip")]])]
        return self._analyze(user, ticket)

    def _got_description(self, user: User, text: str) -> list[Out]:
        ticket = self.store.open_ticket_for(user.tg_id) or Ticket(id=None, tg_id=user.tg_id)
        ticket.description = text
        ticket = self.store.save_ticket(ticket)
        return self._advance_problem(user, ticket)

    def _got_scenario(self, user: User, text: str) -> list[Out]:
        ticket = self.store.open_ticket_for(user.tg_id)
        if not ticket:
            return self._menu_reset(user)
        ticket.scenario = text
        self.store.save_ticket(ticket)
        return self._analyze(user, ticket)

    def _got_howto(self, user: User, text: str) -> list[Out]:
        ticket = self.store.save_ticket(Ticket(id=None, tg_id=user.tg_id, description=text,
                                               analysis={"mode": "howto"}))
        return self._analyze(user, ticket, howto=True)

    def _check_screenshot(self, path: str, mime: str) -> dict | None:
        try:
            data = Path(path).read_bytes()
            res = self.analyzer.check_screenshot(data, mime if mime in (
                "image/jpeg", "image/png", "image/gif", "image/webp") else "image/jpeg")
        except Exception:  # noqa: BLE001 — الفحص الآلي اختياري؛ عند فشله يتولاه المراجع
            log.exception("screenshot check failed")
            return None
        return res.model_dump() if res else None

    def _screenshot_problems(self, check: dict | None) -> list[str]:
        if not check:
            return []  # لم يُفحص آليًّا: يُقبل ويراجعه الإنسان
        p = []
        if not check.get("is_screenshot"):
            p.append("الصورة ليست لقطة شاشة من المنظومة")
        if not check.get("readable"):
            p.append("الصورة غير واضحة")
        if not check.get("full_screen"):
            p.append("الصورة مقصوصة؛ نحتاج الشاشة كاملة")
        if not check.get("url_bar_visible"):
            p.append("الرابط في أعلى الصفحة غير ظاهر")
        if not check.get("role_visible"):
            p.append("الدور الحالي غير ظاهر")
        return p

    def _has_valid_screenshot(self, ticket: Ticket) -> bool:
        return any((m["kind"] == "photo" or m.get("mime", "").startswith("image/")) and m.get("accepted", True)
                   for m in ticket.media)

    # ================================================================ التحليل والمسودة
    def _analyze(self, user: User, ticket: Ticket, howto: bool = False) -> list[Out]:
        user.state, user.state_data = "idle", {}
        self.store.save_user(user)
        ticket.status = "analyzing"
        self.store.save_ticket(ticket)

        role = self._role(user)
        query = " ".join([ticket.description, ticket.scenario] +
                         [m["check"].get("screen_name", "") + " " + m["check"].get("error_text", "")
                          for m in ticket.media if m.get("check")])
        hits = self.kb.search(query, role.get("kb_roles"), limit=6, kinds={"manuals", "procedures", "reference",
                                                                           "videos", "updates", "faq"})
        examples = [{"question": h.doc.title, "final_text": h.doc.text.split("الرد المعتمد: ", 1)[-1]}
                    for h in self.kb.search(query, None, limit=3, kinds={"review"})]
        sources = [{"kind": h.doc.kind, "title": h.doc.title, "text": h.doc.text, "role": h.doc.role,
                    "source": h.doc.source, "images": h.doc.images, "meta": h.doc.meta} for h in hits]
        report = ticket.description + (f"\n\nالخطوات: {ticket.scenario}" if ticket.scenario else "")
        try:
            a = self.analyzer.analyze(report=report, profile=self._profile(user), sources=sources,
                                      examples=examples, screenshot_checks=[m["check"] for m in ticket.media
                                                                            if m.get("check")])
        except Exception:  # noqa: BLE001
            log.exception("analysis failed")
            a = None
        if a is None:
            a = Analysis(intent="how_to" if howto else "problem", category="أخرى", screen="",
                         responsibility="unknown", severity=None, is_valid_complaint=True,
                         validity_note_ar="تعذّر التحليل الآلي", summary_ar=ticket.description[:80],
                         answer_ar=T["referred"], confidence=0.0, used_sources=[], missing_info=[],
                         needs_escalation=True)
        engine_name = "fallback" if a.validity_note_ar == "تعذّر التحليل الآلي" else \
            (getattr(self.analyzer, "last_engine", None) or getattr(self.analyzer, "name", None))
        ticket.analysis["engine"] = engine_name
        if howto and a.responsibility == "unknown" and not a.needs_escalation:
            a.responsibility = "usage_error"
        if a.responsibility != "application_bug":
            a.severity = None
        ticket.analysis = {**ticket.analysis, **a.model_dump(), "sources": [
            {"title": s["title"], "source": s["source"], "kind": s["kind"]} for s in sources]}
        ticket.category, ticket.responsibility, ticket.severity = a.category, a.responsibility, a.severity
        used = [sources[i - 1] for i in a.used_sources if 0 < i <= len(sources)]
        draft = self.store.save_draft(Draft(
            id=None, ticket_id=ticket.id, text=a.answer_ar, confidence=a.confidence, category=a.category,
            severity=a.severity, sources=[{"title": s["title"], "source": s["source"], "kind": s["kind"],
                                           "images": s["images"][:2],
                                           "video": s["meta"].get("video_file")} for s in used]))
        ticket.case_number = ticket.case_number or _case_number(ticket.description + " " + ticket.scenario)
        if review.needs_review(category=a.category, severity=a.severity, confidence=a.confidence,
                               stats=self.store.category_stats()) and self.reviewers_chat_id:
            ticket.status = "awaiting_review"
            self.store.save_ticket(ticket)
            return [Out(user.tg_id, T["pending_review"]), self._review_card(ticket, draft, user)]
        draft.status = "sent_unreviewed"
        self.store.save_draft(draft)
        out = self._deliver(ticket, draft, draft.text)
        if config.load("review").get("mode") == "audit" and self.reviewers_chat_id:
            out.append(self._review_card(ticket, draft, user, audit=True))
        return out

    def _attachments_for(self, draft: Draft) -> list[tuple[str, str]]:
        media_dir = self.kb_build / "media"
        out: list[tuple[str, str]] = []
        for s in draft.sources:
            for img in s.get("images") or []:
                p = media_dir / img
                if p.exists() and len(out) < 3:
                    out.append(("photo", str(p)))
            v = s.get("video")
            if v and Path(v).exists() and not any(k == "video" for k, _ in out):
                out.append(("video", v))
        return out

    def _deliver(self, ticket: Ticket, draft: Draft, text: str) -> list[Out]:
        """إرسال الرد للمستخدم ثم: سؤال التأكيد، أو التصعيد مباشرة."""
        a = ticket.analysis
        out = [Out(ticket.tg_id, text, attachments=self._attachments_for(draft))]
        resp = ticket.responsibility or "unknown"
        if not a.get("needs_escalation") and (a.get("mode") == "howto" or resp == "usage_error"):
            ticket.status = "awaiting_confirm"
            self.store.save_ticket(ticket)
            out.append(Out(ticket.tg_id, T["solved_q"], [[("✅ نعم", f"y:{ticket.id}"), ("❌ لا", f"n:{ticket.id}")]]))
            return out
        return out + self._escalate(ticket)

    def _confirm(self, user: User, ticket_id: int, solved: bool) -> list[Out]:
        ticket = self.store.get_ticket(ticket_id)
        if not ticket or ticket.tg_id != user.tg_id or ticket.status != "awaiting_confirm":
            return []
        if solved:
            ticket.status = "resolved"
            self.store.save_ticket(ticket)
            return [Out(user.tg_id, T["thanks"])]
        # لم يُحل: إن كان سؤالًا بلا صورة، نطلب الصورة قبل فتح التذكرة
        if not self._has_valid_screenshot(ticket):
            ticket.status = "collecting"
            ticket.analysis["needs_escalation"] = True
            ticket.analysis["force_escalate"] = True
            self.store.save_ticket(ticket)
            user.state = "ask_shot"
            self.store.save_user(user)
            return [Out(user.tg_id, "لفحص المشكلة نحتاج صورة الشاشة.\n" + T["ask_shot"])]
        return self._escalate(ticket)

    # ================================================================ التصعيد
    def _route(self, ticket: Ticket) -> dict:
        """قواعد routing.yaml: أول قاعدة تطابق كل شروط match تُطبَّق على الإعداد الافتراضي."""
        user = self.store.get_user(ticket.tg_id)
        facts = {"responsibility": ticket.responsibility, "severity": ticket.severity, "category": ticket.category,
                 "site": user.site, "court": user.court, "role": user.role, "kind": user.kind}
        r = dict(self.routing.get("default") or {})
        for rule in self.routing.get("rules") or []:
            m = rule.get("match") or {}
            if all(str(facts.get(k)) == str(v) or (isinstance(v, list) and facts.get(k) in v) for k, v in m.items()):
                r.update({k: v for k, v in rule.items() if k != "match"})
                break
        resp = ticket.responsibility or "unknown"
        r["path"] = (self.routing.get("responsibility") or {}).get(resp, {}).get("path", "council")
        r["who_ar"] = (self.routing.get("responsibility") or {}).get(resp, {}).get("note_ar", "فريق الدعم")
        return r

    def _escalate(self, ticket: Ticket) -> list[Out]:
        parent = self.incidents.find_duplicate(ticket)
        if parent:
            return self.incidents.link(ticket, parent)
        user = self.store.get_user(ticket.tg_id)
        route = self._route(ticket)
        now = self.clock()
        ticket.complete_at = now.isoformat()
        due = None
        if ticket.severity and route["path"] == "vendor":
            due = sla.due_at(ticket.severity, now, self.cal)
            ticket.due_at = due.isoformat()
        a = ticket.analysis
        p = self._profile(user)
        sev_label = (self.sla_cfg["severities"].get(ticket.severity) or {}).get("label_ar", "—")
        lines = [
            f"نوع المستخدم: {p['kind_ar']} – {p['role_ar']}",
            f"المحكمة: {user.court}",
            f"الحساب: {user.username}",
            f"الشاشة/الخدمة: {a.get('screen') or '—'}",
            f"الفئة: {ticket.category}",
            f"المسؤولية: {RESP_AR.get(ticket.responsibility or 'unknown')}",
            f"التصنيف (SLA): {sev_label}" + (f" – الموعد: {fmt_time(due, self.cal)}" if due else ""),
            "",
            f"الوصف: {ticket.description}",
            f"السيناريو: {ticket.scenario or '—'}",
            f"رقم الدعوى: {ticket.case_number or '—'}",
            f"رسالة الخطأ: {'؛ '.join(m['check'].get('error_text', '') for m in ticket.media if m.get('check')) or '—'}",
            f"فحص صحة الشكوى: {a.get('validity_note_ar') or '—'}",
            f"المرفقات: {len(ticket.media)}",
            f"بلاغ رقم {ticket.id} عبر بوت تيليجرام",
        ]
        labels = ["telegram-bot", ticket.responsibility or "unknown"] + ([ticket.severity] if ticket.severity else [])
        key = self.jira.create_issue(IssueRequest(
            project=route.get("jira_project") or "SUPPORT", summary=a.get("summary_ar") or ticket.description[:80],
            description_lines=lines, severity=ticket.severity, labels=labels, component=route.get("jira_component")))
        for i, m in enumerate(ticket.media):
            try:
                self.jira.attach(key, f"{ticket.id}-{i}{Path(m['path']).suffix}", Path(m["path"]).read_bytes(),
                                 m.get("mime") or "application/octet-stream")
            except Exception:  # noqa: BLE001 — فشل المرفق لا يوقف التصعيد
                log.exception("attachment failed for %s", key)
        ticket.jira_key, ticket.status = key, "escalated"
        self.store.save_ticket(ticket)

        out = [Out(ticket.tg_id, T["escalated"].format(
            key=key, who=route["who_ar"],
            due=f"\nالموعد المتوقع للحل: {fmt_time(due, self.cal)}" if due else ""))]
        if self.support_chat_id:
            icon = SEV_ICON.get(ticket.severity if route["path"] == "vendor" else None)
            url = self.jira.browse_url(key)
            msg = "\n".join([f"{icon} بلاغ دعم فني – نظام التقاضي الإلكتروني", f"رقم التذكرة: {key}"] + lines
                            + ([f"رابط التذكرة: {url}"] if url else []))
            if route.get("telegram_mention"):
                msg += f"\n@{route['telegram_mention']}"
            if ticket.severity == "critical":
                msg = ("🚨 عطل حرج: يجب إبلاغ الشركة هاتفيًّا الآن، وإبلاغ مدير المشروع فورًا، بحسب العقد 🚨\n\n"
                       + msg)
            out.append(Out(self.support_chat_id, msg, self.followup.support_buttons(ticket)))
        return out

    # ================================================================ المراجعة
    def _review_card(self, ticket: Ticket, draft: Draft, user: User, audit: bool = False) -> Out:
        a = ticket.analysis
        p = self._profile(user)
        srcs = "\n".join(f"  [{i}] {s['title'][:70]}" for i, s in enumerate(draft.sources, 1)) or "  —"
        shots = [m for m in ticket.media if m["kind"] == "photo" or m.get("mime", "").startswith("image/")]
        head = "📋 للتقييم (أُرسل للمستخدم)" if audit else "📝 مسودة رد تنتظر المراجعة"
        text = (f"{head} – مسودة #{draft.id}\n"
                f"المستخدم: {p['kind_ar']} – {p['role_ar']} | {user.court}\n"
                f"الفئة: {draft.category} | المسؤولية: {RESP_AR.get(ticket.responsibility or 'unknown')}"
                f" | الخطورة: {draft.severity or '—'} | الثقة: {draft.confidence:.0%}\n"
                f"صحة الشكوى: {a.get('validity_note_ar', '—')}\n\n"
                f"— رسالة المستخدم —\n{ticket.description}\n"
                + (f"الخطوات: {ticket.scenario}\n" if ticket.scenario else "")
                + f"\n— المسودة —\n{draft.text}\n\n— المصادر —\n{srcs}")
        buttons = [[("✅ اعتماد", f"rv:a:{draft.id}"), ("✏️ تعديل", f"rv:e:{draft.id}")],
                   [("🔁 تصنيف خاطئ", f"rv:c:{draft.id}"), ("🚫 رفض وتصعيد", f"rv:x:{draft.id}")]]
        if audit:
            buttons = [[("👍 صحيح", f"rv:ga:{draft.id}"), ("👎 خطأ", f"rv:gb:{draft.id}")]]
        return Out(self.reviewers_chat_id, text, buttons,
                   attachments=[("photo", m["path"]) for m in shots[:1]])

    def _review_button(self, reviewer_id: int, data: str, sender: str | None) -> list[Out]:
        parts = data.split(":")
        action, draft_id = parts[1], int(parts[2])
        draft = self.store.get_draft(draft_id)
        if not draft:
            return []
        ticket = self.store.get_ticket(draft.ticket_id)
        if action in ("ga", "gb"):  # تقييم بعد الإرسال (وضع audit)
            draft.status = "approved" if action == "ga" else "rejected"
            draft.reviewer, draft.reviewed_at = sender, now_utc().isoformat()
            self.store.save_draft(draft)
            self._record(ticket, draft, draft.text if action == "ga" else None, draft.status, sender)
            return [Out(self.reviewers_chat_id, f"تم تسجيل التقييم للمسودة #{draft.id}.")]
        if draft.status != "pending":
            return [Out(self.reviewers_chat_id, f"المسودة #{draft.id} روجعت بالفعل ({draft.status}).")]
        if action == "a":
            return self._finish_review(ticket, draft, draft.text, "approved", sender)
        if action == "e":
            rev = self.store.get_user(reviewer_id)
            rev.state, rev.state_data = "rv_edit", {"draft": draft.id}
            self.store.save_user(rev)
            return [Out(self.reviewers_chat_id,
                        f"اكتب الرد الصحيح للمسودة #{draft.id} في رسالتك التالية في هذا الجروب.")]
        if action == "x":
            return self._finish_review(ticket, draft, None, "rejected", sender)
        if action == "c":
            rows = [[(v, f"rv:r:{draft.id}:{k}")] for k, v in RESP_AR.items() if k != "unknown"]
            return [Out(self.reviewers_chat_id, f"اختر المسؤولية الصحيحة للمسودة #{draft.id}:", rows)]
        if action == "r":
            resp = parts[3]
            ticket.responsibility = resp
            if resp != "application_bug":
                ticket.severity = draft.severity = None
                self.store.save_ticket(ticket)
                draft.status = "reclassified"
                return self._after_reclassify(ticket, draft, sender)
            self.store.save_ticket(ticket)
            rows = [[(self.sla_cfg["severities"][k]["label_ar"], f"rv:s:{draft.id}:{k}")] for k in
                    ("critical", "high", "individual")]
            return [Out(self.reviewers_chat_id, f"اختر درجة الخطورة للمسودة #{draft.id}:", rows)]
        if action == "s":
            ticket.severity = draft.severity = parts[3]
            self.store.save_ticket(ticket)
            draft.status = "reclassified"
            return self._after_reclassify(ticket, draft, sender)
        return []

    def _after_reclassify(self, ticket: Ticket, draft: Draft, sender: str | None) -> list[Out]:
        """بعد تصحيح التصنيف: المسودة تبقى للاعتماد أو التعديل."""
        draft.status = "pending"
        draft.reviewer = sender
        self.store.save_draft(draft)
        ticket.analysis["reclassified"] = {"responsibility": ticket.responsibility, "severity": ticket.severity}
        self.store.save_ticket(ticket)
        user = self.store.get_user(ticket.tg_id)
        return [Out(self.reviewers_chat_id, f"تم تعديل التصنيف للمسودة #{draft.id}."),
                self._review_card(ticket, draft, user)]

    def _reviewer_text(self, reviewer_id: int, text: str, sender: str | None) -> list[Out]:
        rev = self.store.get_user(reviewer_id)
        if rev.state == "rv_faq_edit":
            return self.learning.on_edit_text(reviewer_id, text, sender)
        if rev.state != "rv_edit":
            return []
        draft = self.store.get_draft(rev.state_data.get("draft", -1))
        rev.state, rev.state_data = "idle", {}
        self.store.save_user(rev)
        if not draft or draft.status != "pending":
            return []
        ticket = self.store.get_ticket(draft.ticket_id)
        return self._finish_review(ticket, draft, text, "edited", sender)

    def _finish_review(self, ticket: Ticket, draft: Draft, final: str | None, outcome: str,
                       sender: str | None) -> list[Out]:
        reclassified = "reclassified" in ticket.analysis
        draft.status = "reclassified" if (reclassified and outcome == "approved") else outcome
        draft.final_text, draft.reviewer, draft.reviewed_at = final, sender, now_utc().isoformat()
        self.store.save_draft(draft)
        self._record(ticket, draft, final, draft.status, sender)
        out = [Out(self.reviewers_chat_id, f"تمت مراجعة المسودة #{draft.id}: {draft.status}.")]
        if outcome != "rejected":
            out += self.learning.from_reviews(ticket.description, final or draft.text, draft.category)
        if outcome == "rejected":
            ticket.analysis["needs_escalation"] = True
            self.store.save_ticket(ticket)
            return out + [Out(ticket.tg_id, T["referred"])] + self._escalate(ticket)
        return out + self._deliver(ticket, draft, final or draft.text)

    def _record(self, ticket: Ticket, draft: Draft, final: str | None, outcome: str, sender: str | None) -> None:
        review.record(self.reviews_path, question=ticket.description, draft=draft.text, final_text=final,
                      outcome=outcome, category=draft.category, severity=draft.severity, reviewer=sender,
                      responsibility=ticket.responsibility)
        try:
            self.kb = KnowledgeBase.load(self.kb_build, self.reviews_path.parent)
        except Exception:  # noqa: BLE001
            log.exception("kb reload failed")

    # ================================================================ أخرى
    def _cancel(self, tg_id: int) -> list[Out]:
        ticket = self.store.open_ticket_for(tg_id)
        if ticket:
            ticket.status = "cancelled"
            self.store.save_ticket(ticket)
        user = self.store.get_user(tg_id)
        return [Out(tg_id, T["cancelled"])] + self._menu_reset(user)

    def _menu_reset(self, user: User) -> list[Out]:
        if not user.registered:
            return self._begin_registration(user)
        user.state, user.state_data = "idle", {}
        self.store.save_user(user)
        return [self._menu(user.tg_id)]


_CASE = re.compile(r"([0-9٠-٩]+)\s*(?:/\s*)?لسن[ةه]\s*([0-9٠-٩]+)\s*([قعف])?")


def _case_number(text: str) -> str:
    m = _CASE.search(text or "")
    return m.group(0).strip() if m else ""
