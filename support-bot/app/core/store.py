"""تخزين المستخدمين والبلاغات ومسودات الردود (SQLite).

تصميم بسيط قابل للنقل إلى PostgreSQL لاحقًا دون تغيير الواجهة.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class User:
    tg_id: int
    kind: str | None = None          # judge | employee
    role: str | None = None          # مفتاح الدور من roles.yaml
    court: str | None = None         # اسم المحكمة/الدائرة من البيانات الرئيسية
    site: str | None = None          # المقر
    username: str | None = None      # اسم المستخدم على المنظومة
    state: str = "new"
    state_data: dict = field(default_factory=dict)

    @property
    def registered(self) -> bool:
        return bool(self.kind and self.role and self.court and self.username)


@dataclass
class Ticket:
    id: int | None
    tg_id: int
    status: str = "collecting"       # collecting|analyzing|awaiting_review|awaiting_confirm|resolved|escalated|rejected
    description: str = ""
    scenario: str = ""
    case_number: str = ""
    media: list[dict] = field(default_factory=list)       # [{kind, file_id, path, check}]
    analysis: dict = field(default_factory=dict)
    responsibility: str | None = None
    severity: str | None = None
    category: str | None = None
    jira_key: str | None = None
    complete_at: str | None = None   # لحظة اكتمال البيانات = بداية عدّاد SLA
    due_at: str | None = None
    created_at: str = field(default_factory=lambda: now_utc().isoformat())
    updated_at: str = field(default_factory=lambda: now_utc().isoformat())


@dataclass
class Draft:
    id: int | None
    ticket_id: int
    text: str
    confidence: float
    category: str
    severity: str | None
    sources: list[dict] = field(default_factory=list)
    status: str = "pending"          # pending|approved|edited|reclassified|rejected|sent_unreviewed
    final_text: str | None = None
    reviewer: str | None = None
    review_chat_id: int | None = None
    review_msg_id: int | None = None
    created_at: str = field(default_factory=lambda: now_utc().isoformat())
    reviewed_at: str | None = None
    reminded: bool = False


_SCHEMA = """
create table if not exists users (tg_id integer primary key, data text not null);
create table if not exists tickets (id integer primary key autoincrement, tg_id integer not null,
    status text not null, data text not null);
create index if not exists tickets_user on tickets(tg_id, status);
create table if not exists drafts (id integer primary key autoincrement, ticket_id integer not null,
    status text not null, category text, data text not null);
create index if not exists drafts_status on drafts(status);
create table if not exists suggestions (id integer primary key autoincrement, data text not null);
create table if not exists meta (key text primary key, value text);
"""


class Store:
    def __init__(self, path: Path | str):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._lock = threading.Lock()
        self._db.executescript(_SCHEMA)

    # ---------- المستخدمون ----------
    def get_user(self, tg_id: int) -> User:
        row = self._db.execute("select data from users where tg_id=?", (tg_id,)).fetchone()
        return User(**json.loads(row[0])) if row else User(tg_id=tg_id)

    def save_user(self, user: User) -> None:
        with self._lock, self._db:
            self._db.execute("insert or replace into users values (?,?)",
                             (user.tg_id, json.dumps(asdict(user), ensure_ascii=False)))

    # ---------- البلاغات ----------
    def save_ticket(self, t: Ticket) -> Ticket:
        t.updated_at = now_utc().isoformat()
        with self._lock, self._db:
            if t.id is None:
                cur = self._db.execute("insert into tickets (tg_id,status,data) values (?,?,?)", (t.tg_id, t.status, "{}"))
                t.id = cur.lastrowid
            self._db.execute("update tickets set status=?, data=? where id=?",
                             (t.status, json.dumps(asdict(t), ensure_ascii=False), t.id))
        return t

    def get_ticket(self, ticket_id: int) -> Ticket | None:
        row = self._db.execute("select data from tickets where id=?", (ticket_id,)).fetchone()
        return Ticket(**json.loads(row[0])) if row else None

    def open_ticket_for(self, tg_id: int) -> Ticket | None:
        row = self._db.execute(
            "select data from tickets where tg_id=? and status in ('collecting','analyzing','awaiting_review','awaiting_confirm') "
            "order by id desc limit 1", (tg_id,)).fetchone()
        return Ticket(**json.loads(row[0])) if row else None

    def tickets(self, status: str | None = None) -> list[Ticket]:
        q, args = "select data from tickets", ()
        if status:
            q, args = q + " where status=?", (status,)
        return [Ticket(**json.loads(r[0])) for r in self._db.execute(q + " order by id", args)]

    # ---------- المسودات ----------
    def save_draft(self, d: Draft) -> Draft:
        with self._lock, self._db:
            if d.id is None:
                cur = self._db.execute("insert into drafts (ticket_id,status,category,data) values (?,?,?,?)",
                                       (d.ticket_id, d.status, d.category, "{}"))
                d.id = cur.lastrowid
            self._db.execute("update drafts set status=?, category=?, data=? where id=?",
                             (d.status, d.category, json.dumps(asdict(d), ensure_ascii=False), d.id))
        return d

    def get_draft(self, draft_id: int) -> Draft | None:
        row = self._db.execute("select data from drafts where id=?", (draft_id,)).fetchone()
        return Draft(**json.loads(row[0])) if row else None

    def drafts(self, status: str | None = None) -> list[Draft]:
        q, args = "select data from drafts", ()
        if status:
            q, args = q + " where status=?", (status,)
        return [Draft(**json.loads(r[0])) for r in self._db.execute(q + " order by id", args)]

    # ---------- اقتراحات الأسئلة الشائعة ----------
    def save_suggestion(self, sid: int | None, data: dict) -> int:
        with self._lock, self._db:
            if sid is None:
                sid = self._db.execute("insert into suggestions (data) values ('{}')").lastrowid
            self._db.execute("update suggestions set data=? where id=?", (json.dumps(data, ensure_ascii=False), sid))
        return sid

    def get_suggestion(self, sid: int) -> dict | None:
        row = self._db.execute("select data from suggestions where id=?", (sid,)).fetchone()
        return json.loads(row[0]) if row else None

    def suggestions(self) -> list[tuple[int, dict]]:
        return [(i, json.loads(d)) for i, d in self._db.execute("select id, data from suggestions order by id")]

    # ---------- قيم عامة (مثل آخر تقرير أسبوعي أُرسل) ----------
    def get_meta(self, key: str) -> str | None:
        row = self._db.execute("select value from meta where key=?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self._lock, self._db:
            self._db.execute("insert or replace into meta values (?,?)", (key, value))

    def category_stats(self) -> dict[str, dict]:
        """لكل فئة: عدد المسودات المراجَعة، وعدد المعتمدة بدون تعديل."""
        stats: dict[str, dict] = {}
        for cat, status, n in self._db.execute(
                "select category, status, count(*) from drafts where status not in ('pending','sent_unreviewed') "
                "group by category, status"):
            s = stats.setdefault(cat or "", {"reviewed": 0, "approved": 0})
            s["reviewed"] += n
            if status == "approved":
                s["approved"] += n
        return stats
