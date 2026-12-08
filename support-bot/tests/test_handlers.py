import base64
import io
import urllib.parse
import zlib
from pathlib import Path

import openpyxl
from docx import Document
from docx.shared import Inches

from app.kb.handlers import docx_handler, drawio_handler, whatsapp_handler, xlsx_handler

# صورة PNG بحجم 1×1
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


def _make_manual(tmp_path: Path) -> Path:
    doc = Document()
    doc.add_paragraph("الفهرس", style="Heading 1")
    doc.add_paragraph("( موظف الإيداع)", style="Heading 1")
    doc.add_paragraph("ايداع دعوي اصلية", style="Heading 2")
    doc.add_paragraph("يقوم موظف الايداع بالدخول الى النظام.")
    doc.add_picture(io.BytesIO(_PNG), width=Inches(1))
    doc.add_paragraph("ثم الضغط على زر الحفظ.")
    doc.add_paragraph("( موظف الرسوم)", style="Heading 1")
    doc.add_paragraph("تعريف الرسوم", style="Heading 2")
    doc.add_paragraph("يقوم موظف الرسوم بتعريف بنود الرسوم.")
    doc.add_paragraph("مراجعة الطعن الإستئنافي", style="Heading 3")  # موضوع وليس دورًا
    doc.add_paragraph("يراجع الموظف بيانات الطعن.")
    path = tmp_path / "manual.docx"
    doc.save(path)
    return path


def test_docx_splits_by_heading_with_role_and_images(tmp_path):
    result = docx_handler.handle(_make_manual(tmp_path), "manuals/manual.docx", "manuals")
    by_title = {c.title: c for c in result.chunks}

    filing = by_title["ايداع دعوي اصلية"]
    assert filing.role == "موظف الإيداع"
    assert "الدخول الى النظام" in filing.text and "زر الحفظ" in filing.text
    assert len(filing.images) == 1 and filing.images[0] in result.media

    fees = by_title["تعريف الرسوم"]
    assert fees.role == "موظف الرسوم"
    assert fees.images == []
    assert by_title["مراجعة الطعن الإستئنافي"].role == "موظف الرسوم"
    # الفهرس وعناوين الأدوار بلا محتوى لا تصبح أجزاء فارغة
    assert all(c.text.strip() for c in result.chunks)


def test_xlsx_loads_tables_and_row_chunks(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "شاشة الاستعلامات"
    ws.append(["القسم", "م", "الخاصية", "الأدوار المتاحة لها"])
    ws.append(["الاستعلام عن الدعاوى", 1, "البحث برقم الدعوى", "جميع الأدوار"])
    ws.append([None, 2, "البحث برقم القيد المؤقت", "موظف الإيداع"])  # خلية مدمجة: القسم يُستكمل من الصف السابق
    path = tmp_path / "ref.xlsx"
    wb.save(path)

    result = xlsx_handler.handle(path, "reference/ref.xlsx", "reference")
    table = result.tables[0]
    assert table.name == "شاشة الاستعلامات"
    assert table.columns == ["القسم", "م", "الخاصية", "الأدوار المتاحة لها"]
    assert table.rows[1][0] == "الاستعلام عن الدعاوى"
    assert len(result.chunks) == 2
    assert "الخاصية: البحث برقم القيد المؤقت" in result.chunks[1].text


def _compressed_diagram(xml: str) -> str:
    raw = urllib.parse.quote(xml, safe="")
    comp = zlib.compressobj(9, zlib.DEFLATED, -15)
    return base64.b64encode(comp.compress(raw.encode()) + comp.flush()).decode()


def test_drawio_compressed_page_to_ordered_steps(tmp_path):
    model = (
        '<mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/>'
        '<mxCell id="a" value="الإيداع" vertex="1" parent="1"/>'
        '<mxCell id="b" value="&lt;b&gt;تقدير الرسوم&lt;/b&gt;" vertex="1" parent="1"/>'
        '<mxCell id="c" value="التوزيع على الدائرة" vertex="1" parent="1"/>'
        '<mxCell id="e1" edge="1" source="a" target="b" parent="1"/>'
        '<mxCell id="e2" edge="1" source="b" target="c" value="بعد السداد" parent="1"/>'
        "</root></mxGraphModel>"
    )
    xml = f'<mxfile><diagram name="الإدارية 1- دورة العمل">{_compressed_diagram(model)}</diagram></mxfile>'
    path = tmp_path / "cycles.drawio"
    path.write_text(xml, encoding="utf-8")

    result = drawio_handler.handle(path, "procedures/cycles.drawio", "procedures")
    chunk = result.chunks[0]
    assert chunk.title == "الإدارية 1- دورة العمل"
    assert "الإيداع ← تقدير الرسوم" in chunk.text
    assert "تقدير الرسوم ← التوزيع على الدائرة (بعد السداد)" in chunk.text
    assert "<b>" not in chunk.text


def test_whatsapp_parses_masks_and_labels_speakers(tmp_path):
    chat = (
        "[02/11/2026, 4:48:04 pm] دعم فني: ‎You created the group: دعم فني\n"
        "[03/11/2026, 10:00:00 am] بشمهندسة نهال صلاح - حلول: محتاجه اسم المستخدم ورقم الدعوى\n"
        "[03/11/2026, 10:05:00 am] استاذ سامي - مجلس: الدعوى رقم 417 لسنة 74 والمستخدم s.ahmed\n"
        "السطر الثاني من نفس الرسالة\n"
        "‎[03/11/2026, 10:06:00 am] استاذ سامي - مجلس: ‎image omitted\n"
    )
    path = tmp_path / "_chat.txt"
    path.write_text(chat, encoding="utf-8")

    result = whatsapp_handler.handle(path, "chats/group.txt", "chats")
    msgs = result.records
    assert len(msgs) == 3                      # رسالة النظام عن إنشاء الجروب تُستبعد
    assert msgs[0]["speaker"] == "الشركة"
    assert msgs[1]["speaker"] == "مستخدم"
    assert "417" not in msgs[1]["text"] and "s.ahmed" not in msgs[1]["text"]
    assert "السطر الثاني" in msgs[1]["text"]
    assert msgs[2]["media"] == "image"
    # لا يحتفظ السجل باسم المرسل
    assert all("نهال" not in str(m) and "سامي" not in str(m) for m in msgs)
    assert result.chunks == []                 # المحادثات لا تدخل قاعدة المعرفة مباشرة
