"""حساب مواعيد الـ SLA بساعات العمل (السبت–الأربعاء 9–17، دون العطلات)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.core import config

_DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


@dataclass(frozen=True)
class Calendar:
    workdays: frozenset[int]
    start: time
    end: time
    tz: ZoneInfo
    holidays: frozenset[date]

    @classmethod
    def from_config(cls, sla: dict | None = None, holidays: dict | None = None) -> "Calendar":
        sla = sla if sla is not None else config.load("sla")
        wh = sla["working_hours"]
        if holidays is None:
            holidays = config.load("holidays")
        days: set[date] = set()
        for d in (holidays.get("holidays") or {}):  # المفاتيح تواريخ، والقيم أسماء العطلات
            days.add(d if isinstance(d, date) else date.fromisoformat(str(d)))
        return cls(
            workdays=frozenset(_DAYS.index(d) for d in wh["days"]),
            start=time.fromisoformat(wh["start"]),
            end=time.fromisoformat(wh["end"]),
            tz=ZoneInfo(wh["timezone"]),
            holidays=frozenset(days),
        )

    @property
    def hours_per_day(self) -> float:
        return (datetime.combine(date.min, self.end) - datetime.combine(date.min, self.start)).seconds / 3600

    def is_workday(self, d: date) -> bool:
        return d.weekday() in self.workdays and d not in self.holidays

    def is_working_time(self, t: datetime) -> bool:
        t = t.astimezone(self.tz)
        return self.is_workday(t.date()) and self.start <= t.time() < self.end

    def _next_open(self, t: datetime) -> datetime:
        """أقرب لحظة عمل عند t أو بعدها."""
        t = t.astimezone(self.tz)
        while True:
            if self.is_workday(t.date()):
                day_start = datetime.combine(t.date(), self.start, self.tz)
                day_end = datetime.combine(t.date(), self.end, self.tz)
                if t < day_start:
                    return day_start
                if t < day_end:
                    return t
            t = datetime.combine(t.date() + timedelta(days=1), time.min, self.tz)

    def add_business_hours(self, start: datetime, hours: float) -> datetime:
        remaining = timedelta(hours=hours)
        t = self._next_open(start)
        while True:
            day_end = datetime.combine(t.date(), self.end, self.tz)
            available = day_end - t
            if remaining <= available:
                return t + remaining
            remaining -= available
            t = self._next_open(day_end)

    def business_hours_between(self, a: datetime, b: datetime) -> float:
        if b <= a:
            return 0.0
        total = timedelta()
        t = self._next_open(a)
        b = b.astimezone(self.tz)
        while t < b:
            day_end = datetime.combine(t.date(), self.end, self.tz)
            total += min(day_end, b) - t
            t = self._next_open(day_end)
        return total.total_seconds() / 3600


def resolution_hours(severity: str, sla: dict | None = None, cal: Calendar | None = None) -> float:
    """زمن الإصلاح بساعات العمل؛ للفردي يُستخدم الحد الأقصى (5 أيام)."""
    sla = sla if sla is not None else config.load("sla")
    cal = cal or Calendar.from_config(sla)
    s = sla["severities"][severity]
    if "resolution_hours" in s:
        return float(s["resolution_hours"])
    days = s.get("resolution_business_days") or s.get("resolution_business_days_max")
    return float(days) * cal.hours_per_day


def due_at(severity: str, started: datetime, cal: Calendar | None = None) -> datetime:
    cal = cal or Calendar.from_config()
    return cal.add_business_hours(started, resolution_hours(severity, cal=cal))


def status(severity: str, started: datetime, now: datetime, cal: Calendar | None = None) -> dict:
    """نسبة الزمن المنقضي، وهل يجب التنبيه أو التصعيد."""
    cal = cal or Calendar.from_config()
    sla = config.load("sla")
    total = resolution_hours(severity, sla, cal)
    used = cal.business_hours_between(started, now)
    frac = used / total if total else 1.0
    return {
        "used_hours": round(used, 2),
        "total_hours": total,
        "fraction": round(frac, 3),
        "warn": frac >= sla.get("warn_at_fraction", 0.75),
        "breached": frac >= 1.0,
    }
