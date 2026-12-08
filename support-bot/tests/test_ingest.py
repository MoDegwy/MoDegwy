import json
import sqlite3

import openpyxl

from app.kb import ingest


def _xlsx(path, value="أ"):
    wb = openpyxl.Workbook()
    wb.active.append(["العمود", "القيمة"])
    wb.active.append(["س", value])
    wb.save(path)


def _setup(tmp_path):
    sources = tmp_path / "sources"
    build = tmp_path / "build"
    (sources / "reference").mkdir(parents=True)
    (sources / "chats").mkdir()
    _xlsx(sources / "reference" / "ref.xlsx")
    (sources / "chats" / "g.txt").write_text(
        "[03/11/2026, 10:00:00 am] م - حلول: رسالة اختبار\n", encoding="utf-8"
    )
    return sources, build


def test_ingest_is_incremental_and_removes_deleted_sources(tmp_path):
    sources, build = _setup(tmp_path)

    first = ingest.run(sources, build)
    assert sorted(first.processed) == ["chats/g.txt", "reference/ref.xlsx"]

    second = ingest.run(sources, build)
    assert second.processed == [] and len(second.unchanged) == 2

    _xlsx(sources / "reference" / "ref.xlsx", value="ب")
    third = ingest.run(sources, build)
    assert third.processed == ["reference/ref.xlsx"]

    (sources / "chats" / "g.txt").unlink()
    fourth = ingest.run(sources, build)
    assert fourth.removed == ["chats/g.txt"]
    manifest = json.loads((build / "manifest.json").read_text(encoding="utf-8"))
    assert "chats/g.txt" not in manifest


def test_ingest_writes_chunks_reference_rows_and_records(tmp_path):
    sources, build = _setup(tmp_path)
    ingest.run(sources, build)

    chunks = list(ingest.iter_chunks(build))
    assert any("القيمة: أ" in c["text"] for c in chunks)

    db = sqlite3.connect(build / "reference.sqlite")
    rows = db.execute("SELECT data FROM ref_rows WHERE source = 'reference/ref.xlsx'").fetchall()
    assert json.loads(rows[0][0]) == {"العمود": "س", "القيمة": "أ"}

    records = list(ingest.iter_records(build))
    assert records[0]["speaker"] == "الشركة"


def test_unknown_extension_is_reported_not_crashing(tmp_path):
    sources, build = _setup(tmp_path)
    (sources / "reference" / "notes.xyz").write_text("x")
    report = ingest.run(sources, build)
    assert "reference/notes.xyz" in report.skipped
