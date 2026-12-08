from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable

SUPPORTED_EXTENSIONS = {".pdf", ".epub", ".docx", ".txt", ".md"}


def _clean(value: str) -> str:
    value = value.replace("\x00", "")
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    value = re.sub(r"[ \t]+", " ", value)
    value = re.sub(r"\n{3,}", "\n\n", value)
    return value.strip()


def _split_text(value: str) -> list[str]:
    value = _clean(value)
    if not value:
        return []
    parts = re.split(r"\n\s*\n", value)
    return [part.strip() for part in parts if part and part.strip()]


def extract_paragraphs(path: str | Path) -> list[str]:
    source = Path(path)
    extension = source.suffix.lower()

    if extension not in SUPPORTED_EXTENSIONS:
        raise ValueError(f"Unsupported file type: {extension or 'unknown'}")

    if extension in {".txt", ".md"}:
        return _split_text(source.read_text(encoding="utf-8-sig", errors="replace"))

    if extension == ".pdf":
        return _extract_pdf(source)

    if extension == ".docx":
        return _extract_docx(source)

    if extension == ".epub":
        return _extract_epub(source)

    raise ValueError(f"No extractor is available for {extension}")


def _extract_pdf(path: Path) -> list[str]:
    try:
        import fitz
    except ImportError as exc:
        raise RuntimeError("PyMuPDF is not installed. Run pip install -r requirements.txt.") from exc

    paragraphs: list[str] = []
    with fitz.open(path) as document:
        for page_number, page in enumerate(document, start=1):
            blocks = page.get_text("blocks", sort=True)
            page_has_text = False
            for block in blocks:
                if len(block) < 5:
                    continue
                text = str(block[4]).strip()
                if not text:
                    continue
                # A PDF text block is a useful paragraph boundary. Join visual
                # line wraps inside that block without flattening separate blocks.
                lines = [line.strip() for line in text.splitlines() if line.strip()]
                if not lines:
                    continue
                merged: list[str] = []
                for line in lines:
                    if merged and merged[-1].endswith("-"):
                        merged[-1] = merged[-1][:-1] + line
                    elif merged:
                        merged[-1] += " " + line
                    else:
                        merged.append(line)
                cleaned = _clean(" ".join(merged))
                if cleaned:
                    paragraphs.append(cleaned)
                    page_has_text = True
            if page_has_text and page_number < len(document):
                # Page boundaries are deliberately not inserted into the text;
                # the exported file is a clean reading copy rather than a facsimile.
                pass

    if not paragraphs:
        raise ValueError(
            "No selectable text was found in this PDF. It may be a scanned document; "
            "this first version does not include OCR."
        )
    return paragraphs


def _extract_docx(path: Path) -> list[str]:
    try:
        from docx import Document
    except ImportError as exc:
        raise RuntimeError("python-docx is not installed. Run pip install -r requirements.txt.") from exc

    document = Document(path)
    paragraphs = [p.text.strip() for p in document.paragraphs if p.text and p.text.strip()]

    # Include simple table cells so text is not silently discarded.
    for table in document.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells if cell.text and cell.text.strip()]
            if cells:
                paragraphs.append(" | ".join(cells))

    if not paragraphs:
        raise ValueError("No readable text was found in this DOCX.")
    return paragraphs


def _extract_epub(path: Path) -> list[str]:
    try:
        from ebooklib import epub, ITEM_DOCUMENT
        from bs4 import BeautifulSoup
    except ImportError as exc:
        raise RuntimeError("EPUB dependencies are missing. Run pip install -r requirements.txt.") from exc

    book = epub.read_epub(str(path))
    paragraphs: list[str] = []
    for item in book.get_items_of_type(ITEM_DOCUMENT):
        soup = BeautifulSoup(item.get_content(), "html.parser")
        for element in soup.find_all(["h1", "h2", "h3", "h4", "p", "blockquote"]):
            text = element.get_text(" ", strip=True)
            if text:
                paragraphs.append(_clean(text))

    if not paragraphs:
        raise ValueError("No readable chapter text was found in this EPUB.")
    return paragraphs
