"""متابعة البلاغات بعد التصعيد (المرحلة 2).

1. تحديث حالة التذكرة للمستخدم: من Jira (استطلاع دوري) أو من أزرار جروب الدعم.
   - بدء العمل ← إشعار للمستخدم.
   - تعليق يبدأ بـ «للمستخدم:» ← يُرسل للمستخدم (غيره ملاحظات داخلية).
   - الإغلاق ← يُرسل الحل، ويُسأل المستخدم: هل حُلّت فعلًا؟ «لا» تعيد فتح البلاغ وتنبّه جروب الدعم.
2. مراقبة الـ SLA: تنبيه عند انقضاء 75% من الزمن، وتنبيه تجاوز مع المستوى التالي في مصفوفة التصعيد.
3. تذكير المراجعين بالمسودات المتأخرة.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from app.core import config, sla
from app.core.store import Ticket, now_utc

if TYPE_CHECKING:
    from app.core.conversation import Engine, Out

log = logging.getLogger(__name__)

ACTIVE = ("escalated", "in_progress")


class Followup:
    def __init__(self, engine: "Engine", solutions_path: Path | None = None):
        self.e = engine
        self.cfg = config.load("followup")
        self.solutions_path = solutions_path or engine.reviews_path.parent / "solutions.jsonl"

    # ------------------------------------------------------------ أدوات
    def _Out(self, *a, **k):
        from app.core.conversation import Out
        return Out(*a, **k)

    def _fu(self, t: Ticket) -> dict:
        return t.analysis.setdefault("followup", {})

    def status_ar(self, status: str) -> str:
        return (self.cfg.get("status_ar") or {}).get(status, status)

    def _confirm_buttons(self, t: Ticket):
        return [[("✅ نعم، تم الحل", f"fy:{t.id}"), ("❌ لا، المشكلة مستمرة", f"fn:{t.id}")]]

    def support_buttons(self, t: Ticket):
        return [[("🔧 جارٍ العمل", f"sp:w:{t.id}"), ("✅ تم الحل", f"sp:d:{t.id}")]]

    # ------------------------------------------------------------ الدورة الدورية
    def tick(self) -> list["Out"]:
        out: list = []
        for fn in (self.sync_jira, self.check_sla, self.remind_reviewers, self.e.reports.tick):
            try:
                out += fn()
            except Exception:  # noqa: BLE001 — فشل جزء لا يوقف البقية
                log.exception("followup %s failed", fn.__name__)
        return out

    # ------------------------------------------------------------ Jira
    def sync_jira(self) -> list["Out"]:
        if not self.e.jira.enabled:
            return []
        prefix = self.cfg.get("user_comment_prefix") or "للمستخدم:"
        out: list = []
        for t in self.e.store.tickets():
            if t.status not in ACTIVE or not t.jira_key or t.jira_key.startswith("LOCAL-"):
                continue
            info = self.e.jira.get_issue(t.jira_key)
            if not info:
                continue
            fu = self._fu(t)
            seen = set(fu.get("seen_comments") or [])
            public = [c for c in info["comments"] if c["text"].strip().startswith(prefix)]
            new_public = [c for c in public if c["id"] not in seen]
            fu["seen_comments"] = sorted(seen | {c["id"] for c in info["comments"]})
            fu["jira_status"] = info["status"]
            cat = info["category"]
            if cat == "done":
                solution = public[-1]["text"].strip()[len(prefix):].strip() if public else ""
                out += self._solved(t, solution or f"تم إغلاق البلاغ ({info.get('resolution') or info['status']}).",
                                    source="jira")
                continue
            if cat == "indeterminate" and t.status == "escalated":
                t.status = "in_progress"
                out.append(self._Out(t.tg_id, f"🔧 بدأ العمل على بلاغكم {t.jira_key} ({info['status']})."))
            for c in new_public:
                out.append(self._Out(t.tg_id, f"💬 تحديث على بلاغكم {t.jira_key}:\n{c['text'][len(prefix):].strip()}"))
            self.e.store.save_ticket(t)
        return out

    # ------------------------------------------------------------ أزرار جروب الدعم
    def on_support_button(self, member_id: int, data: str, sender: str | None) -> list["Out"]:
        _, action, tid = data.split(":")
        t = self.e.store.get_ticket(int(tid))
        chat = self.e.support_chat_id
        if not t or t.status not in ACTIVE:
            return [self._Out(chat, f"البلاغ {t.jira_key if t else tid} ليس مفتوحًا.")]
        if action == "w":
            if t.status == "escalated":
                t.status = "in_progress"
                self._fu(t)["owner"] = sender
                self.e.store.save_ticket(t)
                self.e.jira.comment(t.jira_key, [f"بدأ العمل عليه بواسطة {sender} (من تيليجرام)."])
                return [self._Out(chat, f"🔧 {t.jira_key}: يعمل عليه {sender}.", self.support_buttons(t)),
                        self._Out(t.tg_id, f"🔧 بدأ العمل على بلاغكم {t.jira_key}.")]
            return [self._Out(chat, f"{t.jira_key} قيد العمل بالفعل.")]
        if action == "d":
            m = self.e.store.get_user(member_id)
            m.state, m.state_data = "sp_done", {"ticket": t.id}
            self.e.store.save_user(m)
            return [self._Out(chat, f"اكتب الحل لصاحب البلاغ {t.jira_key} في رسالتك التالية في هذا الجروب.")]
        return []

    def on_support_text(self, member_id: int, text: str, sender: str | None) -> list["Out"]:
        m = self.e.store.get_user(member_id)
        if m.state != "sp_done":
            return []
        t = self.e.store.get_ticket(m.state_data.get("ticket", -1))
        m.state, m.state_data = "idle", {}
        self.e.store.save_user(m)
        if not t or t.status not in ACTIVE:
            return []
        self.e.jira.comment(t.jira_key, [f"تم الحل بواسطة {sender} (من تيليجرام):", text])
        return [self._Out(self.e.support_chat_id, f"✅ {t.jira_key}: أُرسل الحل للمستخدم، وننتظر تأكيده.")] + \
            self._solved(t, text, source="telegram", by=sender)

    # ------------------------------------------------------------ الحل والتأكيد
    def _solved(self, t: Ticket, solution: str, source: str, by: str | None = None) -> list["Out"]:
        t.status = "solved"
        fu = self._fu(t)
        fu.update({"solution": solution, "solved_at": self.e.clock().isoformat(), "solved_via": source,
                   "solved_by": by})
        self.e.store.save_ticket(t)
        out = [self._Out(t.tg_id, f"✅ بلاغكم {t.jira_key}:\n{solution}\n\nهل تم حل المشكلة فعلًا؟",
                         self._confirm_buttons(t))]
        # البلاغات المماثلة المرتبطة: يُبلَّغ أصحابها بنفس الحل
        for c in self.e.incidents.children(t):
            if c.status == "linked":
                c.status = "solved"
                self._fu(c).update({"solution": solution, "solved_at": fu["solved_at"], "solved_via": "parent"})
                self.e.store.save_ticket(c)
                out.append(self._Out(c.tg_id, f"✅ البلاغ المماثل {t.jira_key} الذي أُضيف إليه بلاغكم:\n{solution}"
                                              "\n\nهل تم حل المشكلة لديكم؟", self._confirm_buttons(c)))
        return out

    def on_user_confirm(self, tg_id: int, tid: int, solved: bool) -> list["Out"]:
        t = self.e.store.get_ticket(tid)
        if not t or t.tg_id != tg_id or t.status != "solved":
            return []
        fu = self._fu(t)
        parent_id = t.analysis.get("linked_to")
        if solved:
            t.status = "resolved"
            self.e.store.save_ticket(t)
            if parent_id:
                return [self._Out(tg_id, "سعدنا بخدمتكم. تم إغلاق البلاغ.")]
            self._suggest_solution(t)
            return [self._Out(tg_id, "سعدنا بخدمتكم. تم إغلاق البلاغ.")] + self.e.learning.from_solved_ticket(t)
        if parent_id:
            # بلاغ مرتبط لم يُحل عند صاحبه: يُعاد فتح البلاغ الأصلي ويبقى المرتبط معلّقًا عليه
            t.status = "linked"
            self.e.store.save_ticket(t)
            parent = self.e.store.get_ticket(parent_id)
            if parent and parent.status in ("solved", "resolved"):
                parent.status = "escalated"
                pfu = self._fu(parent)
                pfu["reopened"] = pfu.get("reopened", 0) + 1
                self.e.store.save_ticket(parent)
                self.e.jira.add_label(parent.jira_key, "reopened-by-user")
            self.e.jira.comment(t.jira_key, [f"أفاد صاحب البلاغ المرتبط رقم {t.id} بأن المشكلة مستمرة لديه."])
            out = [self._Out(tg_id, f"تمت إعادة فتح البلاغ {t.jira_key}، وأُبلغ فريق الدعم.")]
            if self.e.support_chat_id and parent:
                out.append(self._Out(self.e.support_chat_id,
                                     f"⚠️ {t.jira_key}: صاحب بلاغ مرتبط أفاد بأن المشكلة مستمرة لديه.",
                                     self.support_buttons(parent)))
            return out
        # إعادة فتح: لا يتغير موعد الـ SLA الأصلي
        t.status = "escalated"
        fu["reopened"] = fu.get("reopened", 0) + 1
        self.e.store.save_ticket(t)
        self.e.jira.comment(t.jira_key, ["أفاد المستخدم بأن المشكلة لم تُحل بعد إغلاق البلاغ. أُعيد فتحه."])
        self.e.jira.add_label(t.jira_key, "reopened-by-user")
        out = [self._Out(tg_id, f"تمت إعادة فتح البلاغ {t.jira_key}، وأُبلغ فريق الدعم.")]
        if self.e.support_chat_id:
            out.append(self._Out(self.e.support_chat_id,
                                 f"⚠️ أُعيد فتح {t.jira_key}: أفاد المستخدم بأن المشكلة مستمرة "
                                 f"(مرة رقم {fu['reopened']}).\nالحل السابق: {fu.get('solution', '—')}",
                                 self.support_buttons(t)))
        return out

    def _suggest_solution(self, t: Ticket) -> None:
        """الحلول المؤكَّدة تُقترح للإضافة إلى faq.csv بعد موافقة المستشار (لا تدخل البحث تلقائيًّا)."""
        fu = self._fu(t)
        self.solutions_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.solutions_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": now_utc().isoformat(), "ticket": t.id, "jira_key": t.jira_key,
                                 "category": t.category, "responsibility": t.responsibility,
                                 "symptoms": t.description, "solution": fu.get("solution"),
                                 "reopened": fu.get("reopened", 0)}, ensure_ascii=False) + "\n")

    # ------------------------------------------------------------ SLA
    def check_sla(self) -> list["Out"]:
        if not self.e.support_chat_id:
            return []
        now = self.e.clock()
        matrix = self.e.sla_cfg.get("escalation_matrix") or []
        top = matrix[-1]["who_ar"] if matrix else "الإدارة"
        target_days = self.cfg.get("council_target_business_days")
        out: list = []
        for t in self.e.store.tickets():
            if t.status not in ACTIVE or not t.complete_at:
                continue
            fu = self._fu(t)
            started = datetime.fromisoformat(t.complete_at)
            if t.due_at and t.severity:
                st = sla.status(t.severity, started, now, self.e.cal)
                due = datetime.fromisoformat(t.due_at)
                label = self.e.sla_cfg["severities"][t.severity]["label_ar"]
                if st["breached"] and not fu.get("sla_breached"):
                    fu["sla_breached"] = fu["sla_warned"] = True
                    out.append(self._Out(self.e.support_chat_id,
                                         f"⛔ تجاوز زمن الـ SLA: {t.jira_key} ({label})\n"
                                         f"كان الموعد: {self._fmt(due)}\n"
                                         f"بحسب مصفوفة التصعيد: يُرفع الأمر إلى {top}.\n"
                                         f"قد تُستحق غرامة {self.e.sla_cfg['severities'][t.severity].get('penalty_percent', 0)}%.",
                                         self.support_buttons(t)))
                    self.e.jira.comment(t.jira_key, [f"تجاوز زمن الـ SLA ({label}). الموعد كان {self._fmt(due)}."])
                    self.e.jira.add_label(t.jira_key, "sla-breached")
                elif st["warn"] and not fu.get("sla_warned"):
                    fu["sla_warned"] = True
                    left = st["total_hours"] - st["used_hours"]
                    out.append(self._Out(self.e.support_chat_id,
                                         f"⏳ اقتراب تجاوز الـ SLA: {t.jira_key} ({label})\n"
                                         f"انقضى {st['fraction']:.0%} من الزمن، والمتبقي {left:.1f} ساعة عمل.\n"
                                         f"الموعد: {self._fmt(due)}", self.support_buttons(t)))
                else:
                    continue
                self.e.store.save_ticket(t)
            elif target_days and not fu.get("target_warned"):
                used = self.e.cal.business_hours_between(started, now)
                if used >= target_days * self.e.cal.hours_per_day:
                    fu["target_warned"] = True
                    self.e.store.save_ticket(t)
                    out.append(self._Out(self.e.support_chat_id,
                                         f"⏳ البلاغ {t.jira_key} مفتوح منذ أكثر من {target_days} أيام عمل "
                                         f"({t.responsibility}).", self.support_buttons(t)))
        return out

    def _fmt(self, dt: datetime) -> str:
        from app.core.conversation import fmt_time
        return fmt_time(dt, self.e.cal)

    # ------------------------------------------------------------ تذكير المراجعين
    def remind_reviewers(self) -> list["Out"]:
        if not self.e.reviewers_chat_id:
            return []
        minutes = config.load("review").get("reminder_after_minutes") or 30
        now = self.e.clock()
        late = []
        for d in self.e.store.drafts("pending"):
            if d.reminded:
                continue
            created = datetime.fromisoformat(d.created_at)
            if self.e.cal.business_hours_between(created, now) * 60 >= minutes:
                d.reminded = True
                self.e.store.save_draft(d)
                late.append(d.id)
        if not late:
            return []
        return [self._Out(self.e.reviewers_chat_id,
                          f"⏰ مسودات تنتظر المراجعة منذ أكثر من {minutes} دقيقة عمل: "
                          + "، ".join(f"#{i}" for i in late)
                          + "\nأصحابها ينتظرون الرد.")]

    # ------------------------------------------------------------ بلاغاتي
    def my_tickets(self, tg_id: int, limit: int = 5) -> list["Out"]:
        ts = [t for t in self.e.store.tickets() if t.tg_id == tg_id and t.status != "cancelled"][-limit:]
        if not ts:
            return [self._Out(tg_id, "لا توجد بلاغات سابقة.")]
        lines = []
        for t in reversed(ts):
            line = f"• {t.jira_key or f'#{t.id}'} – {self.status_ar(t.status)}\n  {t.description[:70]}"
            if t.due_at and t.status in ACTIVE:
                line += f"\n  الموعد المتوقع: {self._fmt(datetime.fromisoformat(t.due_at))}"
            lines.append(line)
        out = [self._Out(tg_id, "بلاغاتكم الأخيرة:\n\n" + "\n\n".join(lines))]
        for t in ts:
            if t.status == "solved":
                out.append(self._Out(tg_id, f"بلاغ {t.jira_key}: هل تم حل المشكلة؟", self._confirm_buttons(t)))
        return out
