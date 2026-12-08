"""التقارير والإحصاءات (المرحلة 4).

- compute(): كل المؤشرات لفترة محددة من قاعدة البيانات المحلية.
- text_summary(): ملخص نصي للأمر /stats وللتقرير الأسبوعي.
- render_html(): لوحة إحصاءات HTML مستقلة (بدون مكتبات خارجية) للأمر /dashboard.
- write_csv(): تصدير البلاغات لملف Excel/CSV بدون أي بيانات شخصية.
- Reports.tick(): التقرير الأسبوعي التلقائي إلى جروب الدعم.

لا تحتوي التقارير على أسماء أو معرّفات تيليجرام: فقط المحكمة والمقر والدور.
"""
from __future__ import annotations

import csv
import html
import logging
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from app.core import config, review

if TYPE_CHECKING:
    from app.core.conversation import Engine, Out

log = logging.getLogger(__name__)

CAIRO = ZoneInfo("Africa/Cairo")
COUNCIL = {"data_correction", "permissions", "infrastructure"}
OPEN = {"escalated", "in_progress"}
REVIEWED = {"approved", "edited", "reclassified", "rejected"}
DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
DAYS_AR = ["الإثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد"]
RESP_AR = {"usage_error": "خطأ استخدام", "data_correction": "تصحيح بيانات", "permissions": "صلاحيات",
           "infrastructure": "بنية تحتية", "application_bug": "عطل تطبيق", "unknown": "غير محدد"}
SEV_AR = {"critical": "حرج", "high": "مرتفع", "individual": "فردي"}
ENGINE_AR = {"local": "المحلّل المحلي", "claude": "Claude", "fallback": "تعذّر التحليل"}


def _dt(s: str | None) -> datetime | None:
    if not s:
        return None
    d = datetime.fromisoformat(s)
    return d if d.tzinfo else d.replace(tzinfo=CAIRO)


def _pct(a: float, b: float) -> float | None:
    return a / b if b else None


def _avg(xs: list[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def _role_labels() -> dict[str, str]:
    out = {}
    for grp in config.load("roles").values():
        if isinstance(grp, dict):
            for r in grp.get("roles") or []:
                out[r["key"]] = r["label_ar"]
    return out


# ====================================================================== الحساب
def compute(e: "Engine", days: int) -> dict:
    now = e.clock()
    start = now - timedelta(days=days)
    cfg = config.load("reports")
    roles = _role_labels()
    users: dict[int, object] = {}

    def user(tid: int):
        if tid not in users:
            users[tid] = e.store.get_user(tid)
        return users[tid]

    ts = [t for t in e.store.tickets() if (_dt(t.created_at) or now) >= start]
    sub = [t for t in ts if t.status not in ("collecting", "cancelled")]
    valid = [t for t in sub if t.status != "rejected"]
    linked = [t for t in valid if t.analysis.get("linked_to")]
    escalated = [t for t in valid if t.jira_key and not t.analysis.get("linked_to")]
    auto = [t for t in valid if not t.jira_key and t.status == "resolved"]
    with_bot = [t for t in valid if not t.jira_key and t.status in ("analyzing", "awaiting_review", "awaiting_confirm")]

    # ---------- SLA (بلاغات الشركة فقط) ----------
    sla_rows = {s: {"met": 0, "breached": 0, "open": 0, "at_risk": 0, "hours": []} for s in SEV_AR}
    for t in escalated:
        if not (t.severity and t.due_at and t.complete_at):
            continue
        fu = t.analysis.get("followup") or {}
        row, due, solved = sla_rows[t.severity], _dt(t.due_at), _dt(fu.get("solved_at"))
        if solved:
            row["met" if solved <= due else "breached"] += 1
            row["hours"].append(e.cal.business_hours_between(_dt(t.complete_at), solved))
        elif fu.get("sla_breached") or now > due:
            row["breached"] += 1
        else:
            row["open"] += 1
            row["at_risk"] += 1 if fu.get("sla_warned") else 0
    penalties = config.load("sla")["severities"]
    sla = {
        sev: {**{k: v for k, v in r.items() if k != "hours"}, "avg_hours": _avg(r["hours"]),
              "compliance": _pct(r["met"], r["met"] + r["breached"]),
              "penalty_percent": penalties[sev].get("penalty_percent", 0)}
        for sev, r in sla_rows.items()}
    met = sum(r["met"] for r in sla.values())
    breached = sum(r["breached"] for r in sla.values())

    # ---------- بلاغات المجلس ----------
    council = [t for t in escalated if t.responsibility in COUNCIL]
    c_hours = [e.cal.business_hours_between(_dt(t.complete_at), _dt(t.analysis["followup"]["solved_at"]))
               for t in council if t.complete_at and (t.analysis.get("followup") or {}).get("solved_at")]

    # ---------- التوزيعات ----------
    cats = Counter(t.category or "أخرى" for t in valid)
    resp = Counter(t.responsibility or "unknown" for t in valid)
    sites = Counter(getattr(user(t.tg_id), "site", None) or "غير محدد" for t in valid)
    courts = Counter(getattr(user(t.tg_id), "court", None) or "غير محدد" for t in valid)
    role = Counter(roles.get(getattr(user(t.tg_id), "role", None) or "", "غير محدد") for t in valid)
    engines = Counter(t.analysis.get("engine") or "fallback" for t in valid if t.analysis.get("engine") or
                      t.status != "analyzing")
    daily = Counter(_dt(t.created_at).astimezone(CAIRO).date().isoformat() for t in valid)
    trend = [((start + timedelta(days=i + 1)).astimezone(CAIRO).date().isoformat()) for i in range(days)]

    # ---------- المراجعة ----------
    ds = [d for d in e.store.drafts() if (_dt(d.created_at) or now) >= start]
    rev = [d for d in ds if d.status in REVIEWED]
    rmins = [(_dt(d.reviewed_at) - _dt(d.created_at)).total_seconds() / 60 for d in rev if d.reviewed_at]
    per_cat: dict[str, Counter] = defaultdict(Counter)
    for d in rev:
        per_cat[d.category or "أخرى"][d.status] += 1
    all_stats = e.store.category_stats()
    review_cats = sorted((
        {"category": c, "reviewed": sum(n.values()), "approved": n["approved"], "edited": n["edited"],
         "reclassified": n["reclassified"], "rejected": n["rejected"],
         "approval": _pct(n["approved"], sum(n.values())), "graduated": review.graduated(c, all_stats)}
        for c, n in per_cat.items()), key=lambda r: -r["reviewed"])

    fus = [t.analysis.get("followup") or {} for t in valid]
    claude_calls = engines.get("claude", 0)
    return {
        "days": days, "start": start, "end": now,
        "total": len(sub), "valid": len(valid), "rejected": len(sub) - len(valid),
        "auto": len(auto), "escalated": len(escalated), "linked": len(linked), "with_bot": len(with_bot),
        "auto_rate": _pct(len(auto), len(auto) + len(escalated) + len(linked)),
        "open_escalated": sum(1 for t in escalated if t.status in OPEN),
        "vendor": sum(1 for t in escalated if t.responsibility == "application_bug"),
        "council": len(council), "council_avg_hours": _avg(c_hours), "council_solved": len(c_hours),
        "sla": sla, "sla_met": met, "sla_breached": breached, "sla_compliance": _pct(met, met + breached),
        "reopened": sum(1 for f in fus if f.get("reopened")),
        "incidents": sum(1 for f in fus if f.get("incident_alerted")),
        "categories": cats.most_common(cfg.get("top_categories", 8)),
        "responsibility": [(RESP_AR.get(k, k), n) for k, n in resp.most_common()],
        "sites": sites.most_common(10), "courts": courts.most_common(10), "roles": role.most_common(10),
        "engines": [(ENGINE_AR.get(k, k), n) for k, n in engines.most_common()],
        "claude_calls": claude_calls,
        "claude_cost": claude_calls * cfg.get("claude_cost_per_call_usd", 0.07),
        "daily": [(d, daily.get(d, 0)) for d in trend],
        "reviews": {"total": len(ds), "reviewed": len(rev),
                    "approved": sum(1 for d in rev if d.status == "approved"),
                    "edited": sum(1 for d in rev if d.status == "edited"),
                    "reclassified": sum(1 for d in rev if d.status == "reclassified"),
                    "rejected": sum(1 for d in rev if d.status == "rejected"),
                    "pending": sum(1 for d in ds if d.status == "pending"),
                    "avg_minutes": _avg(rmins), "categories": review_cats},
    }


# ====================================================================== التنسيق
def _p(x: float | None) -> str:
    return "—" if x is None else f"{x:.0%}"


def _h(x: float | None) -> str:
    return "—" if x is None else f"{x:.1f} ساعة عمل"


def _period(m: dict) -> str:
    f = "%Y-%m-%d"
    return f"{m['start'].astimezone(CAIRO).strftime(f)} ← {m['end'].astimezone(CAIRO).strftime(f)}"


def text_summary(m: dict) -> str:
    r = m["reviews"]
    lines = [
        f"📊 تقرير الدعم الفني — آخر {m['days']} يوم",
        f"الفترة: {_period(m)}",
        "",
        f"• البلاغات: {m['total']} (منها {m['rejected']} مرفوض لبيئة الاختبار)",
        f"• حُلّت آليًّا دون تذكرة: {m['auto']} — نسبة الحل الآلي {_p(m['auto_rate'])}",
        f"• صُعّدت بتذكرة: {m['escalated']} (للشركة {m['vendor']}، للمجلس {m['council']})، "
        f"ومرتبطة ببلاغ مماثل: {m['linked']}",
        f"• تذاكر مفتوحة الآن: {m['open_escalated']} — وما زال عند البوت: {m['with_bot']}",
        "",
        f"⏱️ الالتزام بالـ SLA: {_p(m['sla_compliance'])} ({m['sla_met']} في الموعد، {m['sla_breached']} تجاوز)",
    ]
    for sev, s in m["sla"].items():
        if s["met"] + s["breached"] + s["open"]:
            extra = f"، مفتوح {s['open']} (قريب من التجاوز {s['at_risk']})" if s["open"] else ""
            lines.append(f"   – {SEV_AR[sev]}: {_p(s['compliance'])}، متوسط الحل {_h(s['avg_hours'])}{extra}")
    if m["council_solved"]:
        lines.append(f"🏛️ بلاغات المجلس: متوسط الحل {_h(m['council_avg_hours'])}")
    lines += ["", f"🔁 أُعيد فتحها: {m['reopened']} — 🚨 أعطال عامة: {m['incidents']}", "", "🔝 أكثر المشاكل تكرارًا:"]
    lines += [f"   {i}. {c} — {n}" for i, (c, n) in enumerate(m["categories"], 1)] or ["   —"]
    avg_min = "—" if r["avg_minutes"] is None else f"{r['avg_minutes']:.0f} دقيقة"
    lines += ["", f"👥 المراجعة: {r['reviewed']} مسودة روجعت، اعتُمد منها دون تعديل "
                  f"{_p(_pct(r['approved'], r['reviewed']))}، متوسط زمن المراجعة {avg_min}، "
                  f"بانتظار المراجعة {r['pending']}"]
    grads = [c["category"] for c in r["categories"] if c["graduated"]]
    if grads:
        lines.append("   فئات تخطّت حد الاعتماد: " + "، ".join(grads))
    if m["engines"]:
        lines.append("🧠 التحليل: " + "، ".join(f"{k} {n}" for k, n in m["engines"]) +
                     (f" — تكلفة Claude التقديرية {m['claude_cost']:.2f}$" if m["claude_calls"] else ""))
    return "\n".join(lines)


CSS = """
:root{--bg:#f6f7f9;--surface:#fff;--ink:#1f1f1f;--muted:#5f6368;--line:#e3e5e8;--bar:#2370cd;
--good:#0aac23;--warn:#fbb315;--crit:#dc3c3d;--good-ink:#006c10}
@media (prefers-color-scheme:dark){:root{--bg:#111;--surface:#191919;--ink:#ededed;--muted:#a8a8a8;
--line:#333;--bar:#338ced;--good-ink:#53c556}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);direction:rtl;text-align:right;
font-family:"Cairo","Segoe UI",Tahoma,"Noto Sans Arabic",sans-serif;line-height:1.6}
main{max-width:1180px;margin:0 auto;padding:28px 20px 48px}
h1{font-size:26px;margin:0 0 4px}h2{font-size:18px;margin:0 0 14px}.sub{color:var(--muted);margin:0 0 22px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin-bottom:18px}
.tile,.card{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:16px}
.tile .v{font-size:30px;font-weight:700;font-variant-numeric:tabular-nums}.tile .k{color:var(--muted);font-size:14px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(340px,1fr));gap:14px;margin-bottom:14px}
.bars{display:flex;flex-direction:column;gap:2px}
.row{display:grid;grid-template-columns:minmax(110px,38%) 1fr 44px;align-items:center;gap:10px;padding:4px 0;border-radius:6px}
.row:hover{background:var(--line)}.lbl{font-size:14px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.track{height:14px}.fill{height:14px;background:var(--bar);border-radius:4px 0 0 4px;min-width:2px}
.num{font-variant-numeric:tabular-nums;font-size:14px;text-align:left}
.cols{display:flex;align-items:flex-end;gap:2px;height:150px;border-bottom:1px solid var(--line);direction:ltr}
.col{flex:1;background:var(--bar);border-radius:4px 4px 0 0;min-height:1px}.col:hover{opacity:.75}
.axis{display:flex;justify-content:space-between;color:var(--muted);font-size:12px;direction:ltr;margin-top:4px}
table{width:100%;border-collapse:collapse;font-size:14px}th,td{padding:7px 8px;border-bottom:1px solid var(--line)}
th{color:var(--muted);font-weight:600}td.n{font-variant-numeric:tabular-nums}
.st{display:inline-flex;gap:6px;align-items:center;font-weight:600}.dot{width:10px;height:10px;border-radius:50%;display:inline-block}
.empty{color:var(--muted)}footer{color:var(--muted);font-size:12px;margin-top:22px}
"""


def _bars(items: list[tuple[str, int]], unit: str = "بلاغ") -> str:
    if not items:
        return '<p class="empty">لا توجد بيانات في هذه الفترة.</p>'
    mx = max(n for _, n in items) or 1
    rows = "".join(
        f'<div class="row" title="{html.escape(k)}: {n} {unit}"><span class="lbl">{html.escape(k)}</span>'
        f'<span class="track"><span class="fill" style="display:block;width:{n / mx * 100:.1f}%"></span></span>'
        f'<span class="num">{n}</span></div>' for k, n in items)
    return f'<div class="bars">{rows}</div>'


def _status(comp: float | None) -> str:
    if comp is None:
        return '<span class="empty">—</span>'
    color, icon, label = (("var(--good)", "✓", "جيد") if comp >= 0.95 else
                          ("var(--warn)", "!", "يحتاج متابعة") if comp >= 0.8 else ("var(--crit)", "✕", "منخفض"))
    return f'<span class="st"><span class="dot" style="background:{color}"></span>{icon} {comp:.0%} · {label}</span>'


def render_html(m: dict) -> str:
    r = m["reviews"]
    tiles = [("البلاغات", m["total"]), ("نسبة الحل الآلي", _p(m["auto_rate"])),
             ("الالتزام بالـ SLA", _p(m["sla_compliance"])), ("تذاكر مفتوحة", m["open_escalated"]),
             ("أعطال عامة", m["incidents"]), ("اعتماد المراجعين دون تعديل", _p(_pct(r["approved"], r["reviewed"])))]
    tiles_html = "".join(f'<div class="tile"><div class="v">{v}</div><div class="k">{k}</div></div>' for k, v in tiles)

    mx = max((n for _, n in m["daily"]), default=0) or 1
    cols = "".join(f'<div class="col" style="height:{n / mx * 100:.1f}%" title="{d}: {n} بلاغ"></div>'
                   for d, n in m["daily"])
    trend = (f'<div class="cols">{cols}</div><div class="axis"><span>{m["daily"][0][0]}</span>'
             f'<span>{m["daily"][-1][0]}</span></div>') if m["daily"] and any(n for _, n in m["daily"]) else \
        '<p class="empty">لا توجد بلاغات في هذه الفترة.</p>'

    sla_rows = "".join(
        f"<tr><td>{SEV_AR[s]}</td><td class='n'>{v['met']}</td><td class='n'>{v['breached']}</td>"
        f"<td class='n'>{v['open']} ({v['at_risk']})</td><td class='n'>{_h(v['avg_hours'])}</td>"
        f"<td>{_status(v['compliance'])}</td><td class='n'>{v['penalty_percent']}%</td></tr>"
        for s, v in m["sla"].items())
    outcome = [("حُلّت آليًّا", m["auto"]), ("صُعّدت للشركة", m["vendor"]), ("صُعّدت للمجلس", m["council"]),
               ("مرتبطة ببلاغ مماثل", m["linked"]), ("ما زالت عند البوت", m["with_bot"]),
               ("مرفوضة (بيئة اختبار)", m["rejected"])]
    rc = "".join(
        f"<tr><td>{html.escape(c['category'])}</td><td class='n'>{c['reviewed']}</td><td class='n'>{c['approved']}</td>"
        f"<td class='n'>{c['edited']}</td><td class='n'>{c['reclassified']}</td><td class='n'>{c['rejected']}</td>"
        f"<td>{_status(c['approval'])}</td><td>{'✓ تخطّت الحد' if c['graduated'] else '—'}</td></tr>"
        for c in r["categories"]) or "<tr><td colspan='8' class='empty'>لا توجد مراجعات في هذه الفترة.</td></tr>"
    avg_min = "—" if r["avg_minutes"] is None else f"{r['avg_minutes']:.0f} دقيقة"
    engines = _bars(m["engines"], "بلاغ") + (
        f'<p class="sub">تكلفة Claude التقديرية: {m["claude_cost"]:.2f}$ ({m["claude_calls"]} استدعاء)</p>'
        if m["claude_calls"] else "")

    return f"""<!DOCTYPE html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>لوحة إحصاءات الدعم الفني</title><style>{CSS}</style></head><body><main>
<h1>لوحة إحصاءات الدعم الفني — منظومة التقاضي الإلكتروني</h1>
<p class="sub">آخر {m['days']} يوم · {_period(m)}</p>
<section class="tiles">{tiles_html}</section>
<section class="grid">
  <div class="card"><h2>البلاغات يوميًّا</h2>{trend}</div>
  <div class="card"><h2>مصير البلاغات</h2>{_bars(outcome)}</div>
</section>
<section class="card" style="margin-bottom:14px"><h2>الالتزام باتفاقية مستوى الخدمة (بلاغات الشركة)</h2>
<table><thead><tr><th>التصنيف</th><th>في الموعد</th><th>تجاوز</th><th>مفتوح (قريب من التجاوز)</th>
<th>متوسط زمن الحل</th><th>نسبة الالتزام</th><th>الغرامة لكل عطل</th></tr></thead><tbody>{sla_rows}</tbody></table>
<p class="sub" style="margin:10px 0 0">بلاغات المجلس الداخلية: {m['council']} — متوسط الحل {_h(m['council_avg_hours'])}
 · أُعيد فتحها: {m['reopened']}</p></section>
<section class="grid">
  <div class="card"><h2>أكثر المشاكل تكرارًا</h2>{_bars(m['categories'])}</div>
  <div class="card"><h2>جهة المسؤولية</h2>{_bars(m['responsibility'])}</div>
  <div class="card"><h2>حسب المقر</h2>{_bars(m['sites'])}</div>
  <div class="card"><h2>حسب الدور</h2>{_bars(m['roles'])}</div>
  <div class="card"><h2>حسب المحكمة</h2>{_bars(m['courts'])}</div>
  <div class="card"><h2>طريقة التحليل</h2>{engines}</div>
</section>
<section class="card"><h2>مراجعة السادة المستشارين</h2>
<p class="sub">روجعت {r['reviewed']} مسودة · بانتظار المراجعة {r['pending']} · متوسط زمن المراجعة {avg_min}</p>
<table><thead><tr><th>الفئة</th><th>روجعت</th><th>اعتُمدت</th><th>عُدّلت</th><th>أُعيد تصنيفها</th><th>رُفضت</th>
<th>نسبة الاعتماد</th><th>تقليل المراجعة</th></tr></thead><tbody>{rc}</tbody></table></section>
<footer>أُنشئ تلقائيًّا بواسطة بوت الدعم الفني · لا يحتوي على بيانات شخصية</footer>
</main></body></html>"""


CSV_FIELDS = ["رقم البلاغ", "تاريخ الإنشاء", "الحالة", "التذكرة", "الفئة", "جهة المسؤولية", "الخطورة", "المقر",
              "المحكمة", "الدور", "اكتمال البيانات", "موعد SLA", "تاريخ الحل", "تجاوز SLA", "أُعيد فتحه", "طريقة التحليل"]


def write_csv(e: "Engine", days: int, path: Path) -> Path:
    start = e.clock() - timedelta(days=days)
    roles = _role_labels()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(CSV_FIELDS)
        for t in e.store.tickets():
            if (_dt(t.created_at) or start) < start or t.status == "collecting":
                continue
            u, fu = e.store.get_user(t.tg_id), t.analysis.get("followup") or {}
            w.writerow([t.id, t.created_at[:16], t.status, t.jira_key or "", t.category or "",
                        RESP_AR.get(t.responsibility or "unknown", ""), SEV_AR.get(t.severity or "", ""),
                        u.site or "", u.court or "", roles.get(u.role or "", ""), (t.complete_at or "")[:16],
                        (t.due_at or "")[:16], (fu.get("solved_at") or "")[:16],
                        "نعم" if fu.get("sla_breached") else "", fu.get("reopened", 0) or "",
                        ENGINE_AR.get(t.analysis.get("engine") or "", "")])
    return path


# ====================================================================== الأوامر والتقرير الأسبوعي
class Reports:
    def __init__(self, engine: "Engine", out_dir: Path | None = None):
        self.e = engine
        self.cfg = config.load("reports")
        self.out_dir = Path(out_dir) if out_dir else engine.reports_dir

    def _Out(self, *a, **kw) -> "Out":
        from app.core.conversation import Out  # noqa: PLC0415
        return Out(*a, **kw)

    def _days(self, text: str) -> int:
        parts = text.split()
        try:
            return max(1, min(365, int(parts[1])))
        except (IndexError, ValueError):
            return int(self.cfg.get("default_days", 30))

    def files(self, days: int) -> tuple[Path, Path]:
        stamp = self.e.clock().astimezone(CAIRO).strftime("%Y%m%d-%H%M")
        m = compute(self.e, days)
        html_path = self.out_dir / f"dashboard-{days}d-{stamp}.html"
        html_path.parent.mkdir(parents=True, exist_ok=True)
        html_path.write_text(render_html(m), encoding="utf-8")
        return html_path, write_csv(self.e, days, self.out_dir / f"tickets-{days}d-{stamp}.csv")

    def on_command(self, chat_id: int, text: str) -> list["Out"]:
        cmd = text.split()[0].split("@")[0]
        days = self._days(text)
        if cmd == "/stats":
            return [self._Out(chat_id, text_summary(compute(self.e, days)))]
        if cmd == "/dashboard":
            h, c = self.files(days)
            return [self._Out(chat_id, f"📈 لوحة الإحصاءات لآخر {days} يوم (افتحها في المتصفح)، ومعها جدول البلاغات.",
                              attachments=[("document", str(h)), ("document", str(c))])]
        return []

    def tick(self) -> list["Out"]:
        w = self.cfg.get("weekly") or {}
        if not w.get("enabled") or not self.e.support_chat_id:
            return []
        now = self.e.clock().astimezone(CAIRO)
        hh, mm = map(int, str(w.get("time", "16:00")).split(":"))
        if DAYS[now.weekday()] != w.get("day", "wednesday") or (now.hour, now.minute) < (hh, mm):
            return []
        key = now.date().isoformat()
        if self.e.store.get_meta("weekly_report") == key:
            return []
        self.e.store.set_meta("weekly_report", key)
        days = int(w.get("days", 7))
        summary = "🗓️ التقرير الأسبوعي\n" + text_summary(compute(self.e, days))
        atts = []
        if w.get("send_dashboard", True):
            h, c = self.files(days)
            atts = [("document", str(h)), ("document", str(c))]
        out = [self._Out(self.e.support_chat_id, summary, attachments=atts)]
        if w.get("also_to_reviewers") and self.e.reviewers_chat_id:
            out.append(self._Out(self.e.reviewers_chat_id, summary, attachments=atts[:1]))
        return out
