"""Шаг 1. Чтение документа: PDF (обязательно), а также .md, .txt, .docx."""

from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Document:
    path: Path
    name: str            # человекочитаемое название (первый заголовок или имя файла)
    text: str            # полный текст
    pages: list = field(default_factory=list)  # [(номер страницы, начало в text, конец в text)]

    def page_of(self, pos: int):
        for num, start, end in self.pages:
            if start <= pos < end:
                return num
        return None


SUPPORTED = (".pdf", ".md", ".markdown", ".txt", ".docx")


def load(path: str) -> Document:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Файл не найден: {p}")
    ext = p.suffix.lower()
    if ext not in SUPPORTED:
        raise ValueError(f"Формат {ext} не поддерживается. Поддерживаются: {', '.join(SUPPORTED)}")

    pages = []
    if ext == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(str(p))
        parts, pos = [], 0
        for i, page in enumerate(reader.pages, start=1):
            t = (page.extract_text() or "").strip() + "\n"
            parts.append(t)
            pages.append((i, pos, pos + len(t)))
            pos += len(t)
        text = "".join(parts)
    elif ext == ".docx":
        import docx
        d = docx.Document(str(p))
        lines = [para.text for para in d.paragraphs]
        for table in d.tables:
            for row in table.rows:
                lines.append(" | ".join(c.text.strip() for c in row.cells))
        text = "\n".join(lines)
    else:
        text = p.read_text(encoding="utf-8", errors="replace")

    if not text.strip():
        raise ValueError("В документе не найден текст (возможно, это скан без текстового слоя).")

    name = p.stem
    for line in text.splitlines():
        s = line.strip().lstrip("#").strip()
        if len(s) > 3:
            name = s
            break
    return Document(path=p, name=name, text=text, pages=pages)
