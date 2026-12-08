"""إنشاء لوحة الإحصاءات وجدول البلاغات من سطر الأوامر:

    python -m app.report --days 30

تُحفظ الملفات في data/reports/ (لا تُرفع إلى Git).
"""
from __future__ import annotations

import argparse

from app.core import config
from app.core.reports import compute, text_summary
from app.main import build_engine


def main() -> None:
    ap = argparse.ArgumentParser(description="تقرير الدعم الفني")
    ap.add_argument("--days", type=int, default=config.load("reports").get("default_days", 30))
    args = ap.parse_args()
    eng = build_engine()
    print(text_summary(compute(eng, args.days)))
    html_path, csv_path = eng.reports.files(args.days)
    print(f"\nاللوحة: {html_path}\nالجدول: {csv_path}")


if __name__ == "__main__":
    main()
