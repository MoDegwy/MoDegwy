"""التعلم المستمر (المرحلة 3).

1. اقتراح إضافة إلى الأسئلة الشائعة (kb/faq.csv) بعد موافقة المستشار في جروب المراجعين:
   - من كل بلاغ أكّد صاحبه أن مشكلته حُلّت.
   - من الردود المعتمدة التي تتكرر لنفس المشكلة.
2. سجل التحديثات (kb/updates.csv): يسجّل فريق الدعم كل تحديث بالأمر /update في جروب الدعم.
   يدخل التحديث قاعدة المعرفة فورًا (فيشرح البوت السلوك الجديد بدل فتح تذكرة)،
   ويقترح البوت البلاغات المفتوحة التي قد يكون التحديث حلّها، لإبلاغ أصحابها.
"""
from __future__ import annotations

import csv
import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING

from app.core import config
from app.core.incidents import similarity, ticket_tokens
from app.core.kb_search import KnowledgeBase
from app.core.store import Ticket, now_utc
from app.core.textnorm import tokens

if TYPE_CHECKING:
    from app.core.conversation import Engine, Out

log = logging.getLogger(__name__)

FAQ_FIELDS = ["الفئة", "الأعراض", "الحل", "جهة التصعيد", "الدور"]
UPDATE_FIELDS = ["التاريخ", "التحديث", "بواسطة"]


class Learning:
    def __init__(self, engine: "Engine"):
        self.e = engine
        self.cfg = config.load("intelligence")
        self.kb_dir = engine.reviews_path.parent
        self.faq_path = self.kb_dir / "faq.csv"
        self.updates_path = self.kb_dir / "updates.csv"

    def _Out(self, *a, **k):
        from app.core.conversation import Out
        return Out(*a, **k)

    def reload_kb(self) -> None:
        try:
            self.e.kb = KnowledgeBase.load(self.e.kb_build, self.kb_dir)
        except Exception:  # noqa: BLE001
            log.exception("kb reload failed")

    # ------------------------------------------------------------ اقتراحات الأسئلة الشائعة
    def _card(self, sid: int, s: dict) -> "Out":
        origin = {"ticket": f"بلاغ {s.get('jira_key') or ''} أكّد صاحبه حلّه",
                  "reviews": f"رد معتمد تكرر {s.get('count', 0)} مرات"}.get(s["origin"], "")
        text = (f"💡 اقتراح إضافة إلى الأسئلة الشائعة #{sid} ({origin})\n"
                f"الفئة: {s['category']}\n\n— الأعراض —\n{s['symptoms']}\n\n— الحل —\n{s['solution']}")
        return self._Out(self.e.reviewers_chat_id, text,
                         [[("➕ إضافة", f"fq:a:{sid}"), ("✏️ تعديل الحل ثم إضافة", f"fq:e:{sid}")],
                          [("تجاهل", f"fq:i:{sid}")]])

    def suggest(self, *, origin: str, category: str, symptoms: str, solution: str, escalation: str = "",
                role: str = "", **extra) -> list["Out"]:
        if not self.e.reviewers_chat_id or not solution:
            return []
        s = {"origin": origin, "category": category or "أخرى", "symptoms": symptoms, "solution": solution,
             "escalation": escalation, "role": role, "status": "pending", "at": now_utc().isoformat(), **extra}
        sid = self.e.store.save_suggestion(None, s)
        return [self._card(sid, s)]

    def from_solved_ticket(self, t: Ticket) -> list["Out"]:
        fu = t.analysis.get("followup") or {}
        from app.core.conversation import RESP_AR
        user = self.e.store.get_user(t.tg_id)
        kb_roles = self.e._role(user).get("kb_roles") or []
        return self.suggest(origin="ticket", category=t.category, symptoms=t.analysis.get("summary_ar") or t.description,
                            solution=fu.get("solution", ""), escalation=RESP_AR.get(t.responsibility or "unknown", ""),
                            role=kb_roles[0] if t.responsibility == "usage_error" and len(kb_roles) == 1 else "",
                            jira_key=t.jira_key)

    def from_reviews(self, question: str, final_text: str, category: str) -> list["Out"]:
        """إذا اعتُمد ردّ لنفس المشكلة عدة مرات، يُقترح تحويله إلى سؤال شائع (مرة واحدة)."""
        cfg = self.cfg.get("faq_from_reviews") or {}
        path = self.e.reviews_path
        if not path.exists() or not final_text:
            return []
        q = set(tokens(question))
        similar = []
        for line in path.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            if r.get("outcome") in ("approved", "edited", "reclassified") and r.get("category") == category \
                    and r.get("final_text") and similarity(q, set(tokens(r.get("question", "")))) >= cfg.get(
                        "min_similarity", 0.5):
                similar.append(r)
        if len(similar) < cfg.get("min_similar", 3):
            return []
        for sid, s in self.e.store.suggestions():
            if s["origin"] == "reviews" and s["category"] == category and similarity(
                    q, set(tokens(s["symptoms"]))) >= cfg.get("min_similarity", 0.5):
                return []  # سبق اقتراحه
        return self.suggest(origin="reviews", category=category, symptoms=question, solution=final_text,
                            count=len(similar))

    def on_button(self, reviewer_id: int, data: str, sender: str | None) -> list["Out"]:
        _, action, sid = data.split(":")
        sid = int(sid)
        s = self.e.store.get_suggestion(sid)
        chat = self.e.reviewers_chat_id
        if not s or s["status"] != "pending":
            return [self._Out(chat, f"الاقتراح #{sid} عولج بالفعل.")]
        if action == "i":
            s["status"], s["by"] = "ignored", sender
            self.e.store.save_suggestion(sid, s)
            return [self._Out(chat, f"تم تجاهل الاقتراح #{sid}.")]
        if action == "e":
            rev = self.e.store.get_user(reviewer_id)
            rev.state, rev.state_data = "rv_faq_edit", {"suggestion": sid}
            self.e.store.save_user(rev)
            return [self._Out(chat, f"اكتب نص الحل الصحيح للاقتراح #{sid} في رسالتك التالية.")]
        if action == "a":
            return self._add(sid, s, sender)
        return []

    def on_edit_text(self, reviewer_id: int, text: str, sender: str | None) -> list["Out"]:
        rev = self.e.store.get_user(reviewer_id)
        sid = rev.state_data.get("suggestion")
        rev.state, rev.state_data = "idle", {}
        self.e.store.save_user(rev)
        s = self.e.store.get_suggestion(sid) if sid else None
        if not s or s["status"] != "pending":
            return []
        s["solution"] = text
        return self._add(sid, s, sender)

    def _add(self, sid: int, s: dict, sender: str | None) -> list["Out"]:
        new = not self.faq_path.exists() or self.faq_path.stat().st_size == 0
        self.faq_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.faq_path, "a", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            if new:
                w.writerow(FAQ_FIELDS)
            w.writerow([s["category"], s["symptoms"], s["solution"], s.get("escalation", ""), s.get("role", "")])
        s["status"], s["by"] = "added", sender
        self.e.store.save_suggestion(sid, s)
        self.reload_kb()
        return [self._Out(self.e.reviewers_chat_id, f"✅ أُضيف الاقتراح #{sid} إلى الأسئلة الشائعة.")]

    # ------------------------------------------------------------ سجل التحديثات
    def add_update(self, text: str, sender: str | None) -> list["Out"]:
        text = text.strip()
        chat = self.e.support_chat_id
        if len(text) < 10:
            return [self._Out(chat, "اكتب وصف التحديث بعد الأمر، مثل:\n/update تم إصلاح ترتيب الدعاوى في طباعة الرول")]
        new = not self.updates_path.exists() or self.updates_path.stat().st_size == 0
        with open(self.updates_path, "a", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            if new:
                w.writerow(UPDATE_FIELDS)
            w.writerow([self.e.clock().date().isoformat(), text, sender or ""])
        self.reload_kb()
        # البلاغات المفتوحة التي قد يكون التحديث حلّها
        ut = set(tokens(text))
        candidates = []
        for t in self.e.store.tickets():
            if t.status in ("escalated", "in_progress"):
                score = similarity(ut, ticket_tokens(t))
                if score >= 0.15:
                    candidates.append((score, t))
        candidates.sort(key=lambda x: x[0], reverse=True)
        out = [self._Out(chat, "📌 سُجّل التحديث في قاعدة المعرفة.")]
        for _, t in candidates[:5]:
            n = len(self.e.incidents.reporters(t))
            out.append(self._Out(chat, f"قد يكون هذا التحديث حلّ البلاغ {t.jira_key} ({n} مستخدم):\n"
                                       f"{t.analysis.get('summary_ar') or t.description[:100]}",
                                 [[("📣 إبلاغ أصحابه بالحل", f"up:{t.id}")]]))
        if candidates:
            # نحفظ نص آخر تحديث لاستخدامه عند الضغط على الزر
            for _, t in candidates[:5]:
                t.analysis.setdefault("followup", {})["candidate_update"] = text
                self.e.store.save_ticket(t)
        return out

    def on_update_button(self, member_id: int, data: str, sender: str | None) -> list["Out"]:
        t = self.e.store.get_ticket(int(data.split(":")[1]))
        if not t or t.status not in ("escalated", "in_progress"):
            return []
        text = (t.analysis.get("followup") or {}).get("candidate_update")
        if not text:
            return []
        self.e.jira.comment(t.jira_key, [f"حُلّ بالتحديث (بواسطة {sender}):", text])
        return [self._Out(self.e.support_chat_id, f"✅ أُبلغ أصحاب البلاغ {t.jira_key} بالتحديث.")] + \
            self.e.followup._solved(t, f"تم تنزيل تحديث على المنظومة:\n{text}", source="update", by=sender)
