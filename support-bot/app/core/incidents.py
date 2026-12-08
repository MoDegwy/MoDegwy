"""البلاغات المتكررة والأعطال العامة (المرحلة 3).

- ربط البلاغ الجديد ببلاغ مفتوح مماثل: لا تُفتح تذكرة جديدة، ويُضاف «+1» على التذكرة الأصلية،
  ويُبلَّغ صاحبه بالحل تلقائيًّا عند حل البلاغ الأصلي.
- العطل العام: إذا أبلغ عدد من المستخدمين المختلفين عن نفس المشكلة في وقت قصير، يُنبَّه جروب الدعم،
  ويُرفع التصنيف إلى «مرتفع» (بحسب تعريف العقد)، مع زر لتصنيفه «حرجًا» إن كان توقفًا كاملًا.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from app.core import config, sla
from app.core.store import Ticket
from app.core.textnorm import tokens

if TYPE_CHECKING:
    from app.core.conversation import Engine, Out

log = logging.getLogger(__name__)

OPEN = ("escalated", "in_progress")


def ticket_tokens(t: Ticket) -> set[str]:
    a = t.analysis or {}
    errors = " ".join(m["check"].get("error_text", "") for m in t.media if m.get("check"))
    return set(tokens(" ".join([t.description, a.get("summary_ar", ""), a.get("screen", ""), errors])))


def similarity(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


class Incidents:
    def __init__(self, engine: "Engine"):
        self.e = engine
        self.cfg = config.load("intelligence")

    def _Out(self, *a, **k):
        from app.core.conversation import Out
        return Out(*a, **k)

    # ------------------------------------------------------------ البحث عن بلاغ مماثل
    def find_duplicate(self, t: Ticket) -> Ticket | None:
        d = self.cfg.get("duplicates") or {}
        if (t.responsibility or "unknown") not in (d.get("responsibilities") or []):
            return None
        since = self.e.clock() - timedelta(days=d.get("window_days", 14))
        mine = ticket_tokens(t)
        best, best_score = None, 0.0
        for o in self.e.store.tickets():
            if o.id == t.id or o.status not in OPEN or not o.complete_at:
                continue
            if datetime.fromisoformat(o.complete_at) < since:
                continue
            if o.responsibility != t.responsibility and "unknown" not in (o.responsibility, t.responsibility):
                continue
            score = similarity(mine, ticket_tokens(o))
            if o.category and o.category == t.category:
                score += 0.05
            if score > best_score:
                best, best_score = o, score
        if best and best_score >= d.get("min_similarity", 0.4):
            log.info("بلاغ %s مماثل لـ %s (%.2f)", t.id, best.id, best_score)
            return best
        return None

    # ------------------------------------------------------------ الربط
    def link(self, child: Ticket, parent: Ticket) -> list["Out"]:
        user = self.e.store.get_user(child.tg_id)
        child.status, child.jira_key = "linked", parent.jira_key
        child.complete_at = self.e.clock().isoformat()
        child.analysis["linked_to"] = parent.id
        self.e.store.save_ticket(child)
        fu = parent.analysis.setdefault("followup", {})
        fu.setdefault("linked", []).append(child.id)
        self.e.store.save_ticket(parent)
        self.e.jira.comment(parent.jira_key, [
            f"+1 بلاغ مماثل (رقم {child.id}) من {user.court} – {self.e._profile(user)['role_ar']}، الحساب: {user.username}",
            f"الوصف: {child.description}"])
        for i, m in enumerate(child.media):
            try:
                with open(m["path"], "rb") as fh:
                    self.e.jira.attach(parent.jira_key, f"{child.id}-{i}{m['path'][m['path'].rfind('.'):]}", fh.read(),
                                       m.get("mime") or "application/octet-stream")
            except Exception:  # noqa: BLE001
                log.exception("linked attachment failed")
        status = self.e.followup.status_ar(parent.status)
        out = [self._Out(child.tg_id,
                         f"هذه المشكلة مُبلَّغ عنها بالفعل برقم {parent.jira_key} ({status})، "
                         f"وأُضيف بلاغكم إليها.\nسنبلغكم بالحل فور الانتهاء منه.")]
        if self.e.support_chat_id:
            out.append(self._Out(self.e.support_chat_id,
                                 f"➕ بلاغ مماثل لـ {parent.jira_key} من {user.court} (الإجمالي: "
                                 f"{len(self.reporters(parent))} مستخدمين)."))
        return out + self.check_incident(parent)

    def reporters(self, parent: Ticket) -> set[int]:
        ids = {parent.tg_id}
        for cid in (parent.analysis.get("followup") or {}).get("linked", []):
            c = self.e.store.get_ticket(cid)
            if c:
                ids.add(c.tg_id)
        return ids

    def children(self, parent: Ticket) -> list[Ticket]:
        out = []
        for cid in (parent.analysis.get("followup") or {}).get("linked", []):
            c = self.e.store.get_ticket(cid)
            if c:
                out.append(c)
        return out

    # ------------------------------------------------------------ العطل العام
    def check_incident(self, parent: Ticket) -> list["Out"]:
        ic = self.cfg.get("incident") or {}
        fu = parent.analysis.setdefault("followup", {})
        if fu.get("incident_alerted"):
            return []
        since = self.e.clock() - timedelta(minutes=ic.get("window_minutes", 120))
        recent = {parent.tg_id} if datetime.fromisoformat(parent.complete_at) >= since else set()
        recent |= {c.tg_id for c in self.children(parent)
                   if c.complete_at and datetime.fromisoformat(c.complete_at) >= since}
        if len(recent) < ic.get("min_users", 3):
            return []
        fu["incident_alerted"] = True
        note = ""
        if ic.get("auto_raise_to_high", True) and parent.responsibility == "application_bug" \
                and parent.severity in (None, "individual"):
            note = "\nرُفع التصنيف تلقائيًّا إلى «مرتفع» لأنه يؤثر على عدد كبير من المستخدمين."
            self._set_severity(parent, "high")
        self.e.store.save_ticket(parent)
        self.e.jira.add_label(parent.jira_key, "general-incident")
        self.e.jira.comment(parent.jira_key, [f"عطل عام محتمل: {len(recent)} مستخدمين خلال "
                                              f"{ic.get('window_minutes', 120)} دقيقة." + note])
        if not self.e.support_chat_id:
            return []
        return [self._Out(
            self.e.support_chat_id,
            f"🚨 عطل عام محتمل: {parent.jira_key}\n{len(recent)} مستخدمين مختلفين أبلغوا عن نفس المشكلة "
            f"خلال {ic.get('window_minutes', 120)} دقيقة.\nالملخص: {parent.analysis.get('summary_ar', parent.description)}"
            f"{note}\nبحسب مصفوفة التصعيد: الحالات المتكررة تُبلَّغ لمدير المشروع فورًا.\n"
            "إن كان توقفًا كاملًا للنظام فصنّفه «حرجًا» (يلزم إبلاغ الشركة هاتفيًّا):",
            [[("🔴 تصنيف حرج", f"ic:critical:{parent.id}"), ("🟠 يبقى مرتفعًا", f"ic:high:{parent.id}")]])]

    def _set_severity(self, t: Ticket, severity: str) -> None:
        t.severity = severity
        t.responsibility = "application_bug"
        if t.complete_at:
            t.due_at = sla.due_at(severity, datetime.fromisoformat(t.complete_at), self.e.cal).isoformat()
        fu = t.analysis.setdefault("followup", {})
        fu.pop("sla_warned", None)
        fu.pop("sla_breached", None)

    def on_button(self, member_id: int, data: str, sender: str | None) -> list["Out"]:
        _, severity, tid = data.split(":")
        t = self.e.store.get_ticket(int(tid))
        if not t or t.status not in OPEN or severity not in ("critical", "high"):
            return []
        self._set_severity(t, severity)
        self.e.store.save_ticket(t)
        label = self.e.sla_cfg["severities"][severity]["label_ar"]
        self.e.jira.comment(t.jira_key, [f"صُنّف «{label}» بواسطة {sender} (عطل عام)."])
        due = datetime.fromisoformat(t.due_at)
        msg = f"تم تصنيف {t.jira_key} «{label}». الموعد: {self.e.followup._fmt(due)}"
        if severity == "critical":
            msg = "🚨 أبلغوا الشركة هاتفيًّا الآن ومدير المشروع فورًا 🚨\n" + msg
        return [self._Out(self.e.support_chat_id, msg)]
