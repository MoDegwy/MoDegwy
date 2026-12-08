"""تحميل المستندات إلى قاعدة المعرفة.

الاستخدام:
    python -m app.kb.ingest                # المصادر في kb/sources والمخرجات في kb/build
    python -m app.kb.ingest --force        # إعادة معالجة كل الملفات

يكتشف الملفات الجديدة أو المعدّلة فقط (ببصمة SHA-256)، ويحذف مخرجات الملفات التي أُزيلت.
المخرجات:
    kb/build/manifest.json         سجل الملفات المعالجة
    kb/build/chunks/*.jsonl        الأجزاء النصية القابلة للبحث
    kb/build/records/*.jsonl       سجلات خام (رسائل المحادثات بعد إخفاء البيانات)
    kb/build/reference.sqlite      الجداول المرجعية من ملفات Excel
    kb/build/media/                صور الشاشات والإطارات
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from app.kb.handlers import docx_handler, drawio_handler, pdf_handler, video_handler, whatsapp_handler, xlsx_handler
from app.kb.model import HandlerResult

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SOURCES = ROOT / "kb" / "sources"
DEFAULT_BUILD = ROOT / "kb" / "build"


@dataclass
class Report:
    processed: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)
    warnings: dict[str, list[str]] = field(default_factory=dict)
    counts: dict[str, dict[str, int]] = field(default_factory=dict)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _key(rel: str) -> str:
    return hashlib.sha1(rel.encode("utf-8")).hexdigest()[:16]


def _handle_whatsapp_zip(path: Path, rel: str, kind: str) -> HandlerResult:
    with zipfile.ZipFile(path) as zf, tempfile.TemporaryDirectory() as tmp:
        name = next((n for n in zf.namelist() if n.endswith(".txt")), None)
        if name is None:
            result = HandlerResult()
            result.warnings.append("الملف المضغوط لا يحتوي على ملف محادثة نصي.")
            return result
        target = Path(tmp) / "_chat.txt"
        target.write_bytes(zf.read(name))
        return whatsapp_handler.handle(target, rel, kind)


def pick_handler(path: Path, kind: str):
    ext = path.suffix.lower()
    if ext == ".docx":
        return docx_handler.handle
    if ext in (".xlsx", ".xlsm"):
        return xlsx_handler.handle
    if ext == ".pdf":
        return pdf_handler.handle
    if ext == ".drawio":
        return drawio_handler.handle
    if ext in (".mp4", ".mov", ".mkv", ".webm"):
        return video_handler.handle
    if kind == "chats" and ext == ".txt":
        return whatsapp_handler.handle
    if kind == "chats" and ext == ".zip":
        return _handle_whatsapp_zip
    return None


# ---------------------------------------------------------------- التخزين
def _open_db(build: Path) -> sqlite3.Connection:
    db = sqlite3.connect(build / "reference.sqlite")
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS ref_tables (source TEXT, sheet TEXT, columns TEXT, PRIMARY KEY (source, sheet));
        CREATE TABLE IF NOT EXISTS ref_rows (source TEXT, sheet TEXT, row_idx INTEGER, data TEXT);
        CREATE INDEX IF NOT EXISTS ref_rows_sheet ON ref_rows (source, sheet);
        """
    )
    return db


def _remove_outputs(build: Path, db: sqlite3.Connection, rel: str) -> None:
    key = _key(rel)
    for sub in ("chunks", "records"):
        (build / sub / f"{key}.jsonl").unlink(missing_ok=True)
    db.execute("DELETE FROM ref_tables WHERE source = ?", (rel,))
    db.execute("DELETE FROM ref_rows WHERE source = ?", (rel,))


def _write_jsonl(path: Path, items: list[dict]) -> None:
    if not items:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for item in items:
            f.write(json.dumps(item, ensure_ascii=False) + "\n")


def _store(build: Path, db: sqlite3.Connection, rel: str, result: HandlerResult) -> None:
    key = _key(rel)
    _write_jsonl(build / "chunks" / f"{key}.jsonl", [c.to_dict() for c in result.chunks])
    _write_jsonl(build / "records" / f"{key}.jsonl", result.records)
    for table in result.tables:
        db.execute("INSERT OR REPLACE INTO ref_tables VALUES (?, ?, ?)",
                   (rel, table.name, json.dumps(table.columns, ensure_ascii=False)))
        db.executemany(
            "INSERT INTO ref_rows VALUES (?, ?, ?, ?)",
            [(rel, table.name, i, json.dumps(dict(zip(table.columns, row)), ensure_ascii=False))
             for i, row in enumerate(table.rows)],
        )
    if result.media:
        media_dir = build / "media"
        media_dir.mkdir(parents=True, exist_ok=True)
        for name, blob in result.media.items():
            target = media_dir / name
            if not target.exists():
                target.write_bytes(blob)


# ---------------------------------------------------------------- التشغيل
def run(sources: Path = DEFAULT_SOURCES, build: Path = DEFAULT_BUILD, force: bool = False) -> Report:
    sources, build = Path(sources), Path(build)
    build.mkdir(parents=True, exist_ok=True)
    manifest_path = build / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    report = Report()
    db = _open_db(build)

    present = {}
    for path in sorted(sources.rglob("*")):
        if path.is_file() and not path.name.startswith("."):
            present[path.relative_to(sources).as_posix()] = path

    for rel in sorted(set(manifest) - set(present)):
        _remove_outputs(build, db, rel)
        del manifest[rel]
        report.removed.append(rel)

    for rel, path in present.items():
        kind = rel.split("/", 1)[0] if "/" in rel else "misc"
        handler = pick_handler(path, kind)
        if handler is None:
            report.skipped.append(rel)
            continue
        digest = _sha256(path)
        if not force and manifest.get(rel, {}).get("sha256") == digest:
            report.unchanged.append(rel)
            continue
        try:
            result = handler(path, rel, kind)
        except Exception as exc:  # ملف تالف لا يوقف بقية التحميل
            report.failed[rel] = f"{type(exc).__name__}: {exc}"
            continue
        _remove_outputs(build, db, rel)
        _store(build, db, rel, result)
        counts = {
            "chunks": len(result.chunks),
            "tables": len(result.tables),
            "records": len(result.records),
            "media": len(result.media),
        }
        manifest[rel] = {
            "sha256": digest,
            "kind": kind,
            "ingested_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            **counts,
            "warnings": result.warnings,
        }
        report.processed.append(rel)
        report.counts[rel] = counts
        if result.warnings:
            report.warnings[rel] = result.warnings

    db.commit()
    db.close()
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def iter_chunks(build: Path = DEFAULT_BUILD):
    for path in sorted((Path(build) / "chunks").glob("*.jsonl")):
        with path.open(encoding="utf-8") as f:
            for line in f:
                yield json.loads(line)


def iter_records(build: Path = DEFAULT_BUILD):
    for path in sorted((Path(build) / "records").glob("*.jsonl")):
        with path.open(encoding="utf-8") as f:
            for line in f:
                yield json.loads(line)


def _print_report(report: Report) -> None:
    print(f"عولج: {len(report.processed)} | بلا تغيير: {len(report.unchanged)} | "
          f"أُزيل: {len(report.removed)} | تُجوهل: {len(report.skipped)} | فشل: {len(report.failed)}")
    for rel in report.processed:
        c = report.counts[rel]
        print(f"  + {rel}: {c['chunks']} جزء، {c['tables']} جدول، {c['records']} سجل، {c['media']} وسائط")
    for rel in report.removed:
        print(f"  - {rel}")
    for rel in report.skipped:
        print(f"  ? {rel}: نوع ملف غير مدعوم")
    for rel, err in report.failed.items():
        print(f"  ! {rel}: {err}")
    if report.warnings:
        print("\nيحتاج مراجعة:")
        for rel, items in report.warnings.items():
            for w in items:
                print(f"  * {rel}: {w}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="تحميل المستندات إلى قاعدة المعرفة")
    parser.add_argument("--sources", type=Path, default=DEFAULT_SOURCES)
    parser.add_argument("--build", type=Path, default=DEFAULT_BUILD)
    parser.add_argument("--force", action="store_true", help="إعادة معالجة كل الملفات")
    args = parser.parse_args(argv)
    report = run(args.sources, args.build, force=args.force)
    _print_report(report)
    return 1 if report.failed else 0


if __name__ == "__main__":
    sys.exit(main())
