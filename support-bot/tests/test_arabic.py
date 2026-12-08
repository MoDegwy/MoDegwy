from app.kb.arabic import chars_to_lines, normalize_text, mask_pii


def _chars(word_specs):
    """يبني حروف PDF وهمية: كل حرف بموضعه x0 على نفس السطر، بالترتيب البصري من اليسار لليمين."""
    out = []
    x = 0.0
    for text in word_specs:
        if text == " ":
            x += 8.0
            continue
        out.append({"text": text, "x0": x, "x1": x + 5.0, "top": 100.0, "bottom": 110.0, "size": 10.0})
        x += 5.0
    return out


def test_rtl_line_is_reordered_and_ligature_kept_intact():
    # "الإدارية" كما تخزنها ملفات PDF: بصريًّا من اليسار لليمين، والرابط «لإ» عنصر واحد
    visual = list("ةيراد") + ["لإ"] + ["ا"]
    lines = chars_to_lines(_chars(visual))
    assert lines == ["الإدارية"]


def test_ltr_runs_keep_their_order():
    # "صفحة 23 CMS" بصريًّا: CMS ثم 23 ثم صفحة (معكوسة)
    visual = list("CMS") + [" "] + list("23") + [" "] + list("ةحفص")
    lines = chars_to_lines(_chars(visual))
    assert lines == ["صفحة 23 CMS"]


def test_normalize_removes_bidi_marks_and_presentation_forms():
    assert normalize_text("‎مرحبا‏") == "مرحبا"
    # ﻻ (U+FEFB) شكل عرضي يُفرد إلى «لا»
    assert normalize_text("ﻻ") == "لا"


def test_mask_pii():
    text = "اتصل على 01012345678 والرقم القومي 29801011234567 بخصوص الدعوى رقم 132 لسنة 74 والمستخدم haitham.adel"
    masked = mask_pii(text)
    assert "01012345678" not in masked
    assert "29801011234567" not in masked
    assert "132 لسنة 74" not in masked
    assert "haitham.adel" not in masked
    assert "[هاتف]" in masked and "[رقم_قومي]" in masked and "[رقم_دعوى]" in masked and "[مستخدم]" in masked


def test_mask_pii_arabic_digits_case_number():
    assert "[رقم_دعوى]" in mask_pii("الدعوى رقم ٣٤١٣ لسنة ٧٣")
