"""الوحدات التي تنتجها المعالجات وتُخزَّن في قاعدة المعرفة."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass
class Chunk:
    """جزء نصي قابل للبحث: قسم من دليل، أو صفحة من مسار إجرائي، أو صف من جدول مرجعي."""

    source: str            # اسم الملف المصدر، نسبةً إلى kb/sources
    kind: str              # manuals | procedures | reference | updates | videos | chats
    title: str
    text: str
    section_path: list[str] = field(default_factory=list)  # تسلسل العناوين حتى هذا الجزء
    role: str | None = None                                 # الدور الذي يخصه الجزء، إن عُرف
    images: list[str] = field(default_factory=list)         # مسارات صور الشاشات نسبةً إلى kb/build/media
    meta: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Table:
    """جدول مرجعي من ملف Excel، يُحمَّل كما هو للاستعلام الدقيق."""

    source: str
    name: str
    columns: list[str]
    rows: list[list[str]]


@dataclass
class HandlerResult:
    chunks: list[Chunk] = field(default_factory=list)
    tables: list[Table] = field(default_factory=list)
    media: dict[str, bytes] = field(default_factory=dict)   # اسم الملف ← محتواه
    records: list[dict] = field(default_factory=list)       # سجلات خام (مثل رسائل المحادثات بعد الإخفاء)
    warnings: list[str] = field(default_factory=list)
