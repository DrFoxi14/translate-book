#!/usr/bin/env python3
"""Local PDF/EPUB -> Markdown -> OCR -> glossary -> translation -> audit -> EPUB."""
from __future__ import annotations

import argparse
import base64
import hashlib
import html
import io
import json
import logging
import re
import sqlite3
import time
import unicodedata
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Literal

import ebooklib
import fitz
import markdown as md_lib
import requests
from ebooklib import epub

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)-7s | %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger("book_translator")
BlockType = Literal["prose", "verse"]
OcrEngineType = Literal["deepseek", "tesseract", "paddle"]


@dataclass
class Config:
    input_path: Path
    output_epub: Path | None
    workspace_dir: Path
    model: str = "gemma4:31b"
    audit_model: str | None = None
    ollama_url: str = "http://127.0.0.1:11434"
    glossary_path: Path | None = None
    ocr_engine: OcrEngineType = "deepseek"
    ocr_model: str = "deepseek-ocr"
    ocr_lang: str = "eng"
    ocr_dpi: int = 250
    ocr_fallback: bool = True
    min_chars_per_page: int = 40
    chunk_max_chars: int = 2600
    context_paragraphs: int = 3
    temperature: float = 0.45
    audit_temperature: float = 0.25
    num_ctx: int = 8192
    think: bool = False
    audit: bool = False
    audit_think: bool = True
    request_timeout: int = 360
    max_retries: int = 3
    title: str | None = None
    author: str | None = None
    cover_path: Path | None = None
    extract_only: bool = False
    build_glossary: bool = False
    retranslate_chapters: list[int] = field(default_factory=list)


@dataclass
class PageData:
    page_num: int
    text: str
    used_ocr: bool


@dataclass
class Chapter:
    index: int
    title_en: str
    markdown_en: str


@dataclass
class Chunk:
    chapter_idx: int
    chunk_idx: int
    block_type: BlockType
    text: str

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(f"{self.block_type}::{self.text}".encode("utf-8")).hexdigest()


@dataclass
class ChunkRecord:
    translated_text: str
    audited: bool
    needs_review: bool
    review_note: str
    model: str
    audit_model: str


class CheckpointStore:
    """SQLite cache. Model/source changes invalidate the affected translation."""
    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(db_path), timeout=30)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self._init_schema()

    def _init_schema(self) -> None:
        with self.conn:
            self.conn.execute("""
                CREATE TABLE IF NOT EXISTS chapters(
                    chapter_idx INTEGER PRIMARY KEY, title_en TEXT NOT NULL,
                    title_ro TEXT, title_hash TEXT NOT NULL, updated_at REAL NOT NULL
                )""")
            self.conn.execute("""
                CREATE TABLE IF NOT EXISTS chunks(
                    chapter_idx INTEGER NOT NULL, chunk_idx INTEGER NOT NULL,
                    block_type TEXT NOT NULL, source_hash TEXT NOT NULL,
                    source_text TEXT NOT NULL, translated_text TEXT NOT NULL,
                    audited INTEGER NOT NULL DEFAULT 0, needs_review INTEGER NOT NULL DEFAULT 0,
                    review_note TEXT NOT NULL DEFAULT '', model TEXT NOT NULL,
                    audit_model TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL,
                    PRIMARY KEY(chapter_idx, chunk_idx)
                )""")
            cols = {row[1] for row in self.conn.execute("PRAGMA table_info(chunks)")}
            migrations = {
                "audited": "ALTER TABLE chunks ADD COLUMN audited INTEGER NOT NULL DEFAULT 0",
                "needs_review": "ALTER TABLE chunks ADD COLUMN needs_review INTEGER NOT NULL DEFAULT 0",
                "review_note": "ALTER TABLE chunks ADD COLUMN review_note TEXT NOT NULL DEFAULT ''",
                "audit_model": "ALTER TABLE chunks ADD COLUMN audit_model TEXT NOT NULL DEFAULT ''",
            }
            for name, sql in migrations.items():
                if name not in cols:
                    self.conn.execute(sql)

    def get_chapter_title_ro(self, index: int, title_en: str) -> str | None:
        digest = hashlib.sha256(title_en.encode("utf-8")).hexdigest()
        row = self.conn.execute(
            "SELECT title_ro FROM chapters WHERE chapter_idx=? AND title_hash=?",
            (index, digest),
        ).fetchone()
        return row[0] if row and row[0] else None

    def save_chapter_title(self, index: int, title_en: str, title_ro: str) -> None:
        digest = hashlib.sha256(title_en.encode("utf-8")).hexdigest()
        with self.conn:
            self.conn.execute("""
                INSERT INTO chapters VALUES(?,?,?,?,?)
                ON CONFLICT(chapter_idx) DO UPDATE SET
                    title_en=excluded.title_en, title_ro=excluded.title_ro,
                    title_hash=excluded.title_hash, updated_at=excluded.updated_at
            """, (index, title_en, title_ro, digest, time.time()))

    def get_chunk(self, chunk: Chunk, model: str) -> ChunkRecord | None:
        row = self.conn.execute("""
            SELECT translated_text,audited,needs_review,review_note,model,audit_model
            FROM chunks WHERE chapter_idx=? AND chunk_idx=? AND source_hash=?
        """, (chunk.chapter_idx, chunk.chunk_idx, chunk.content_hash)).fetchone()
        if not row or row[4] != model:
            return None
        return ChunkRecord(row[0], bool(row[1]), bool(row[2]), row[3] or "", row[4], row[5] or "")

    def save_chunk(
        self, chunk: Chunk, translated_text: str, model: str,
        audit_model: str = "", audited: bool = False,
        needs_review: bool = False, review_note: str = "",
    ) -> None:
        with self.conn:
            self.conn.execute("""
                INSERT INTO chunks (
                    chapter_idx,chunk_idx,block_type,source_hash,source_text,translated_text,
                    audited,needs_review,review_note,model,audit_model,updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(chapter_idx,chunk_idx) DO UPDATE SET
                    block_type=excluded.block_type, source_hash=excluded.source_hash,
                    source_text=excluded.source_text, translated_text=excluded.translated_text,
                    audited=excluded.audited, needs_review=excluded.needs_review,
                    review_note=excluded.review_note, model=excluded.model,
                    audit_model=excluded.audit_model, updated_at=excluded.updated_at
            """, (
                chunk.chapter_idx, chunk.chunk_idx, chunk.block_type, chunk.content_hash,
                chunk.text, translated_text, int(audited), int(needs_review),
                review_note, model, audit_model, time.time(),
            ))

    def get_flagged_chunks(self) -> list[tuple[int, int, str]]:
        rows = self.conn.execute("""
            SELECT chapter_idx,chunk_idx,review_note FROM chunks
            WHERE needs_review=1 ORDER BY chapter_idx,chunk_idx
        """).fetchall()
        return [(int(row[0]), int(row[1]), str(row[2] or "")) for row in rows]

    def clear_chapter(self, index: int) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM chunks WHERE chapter_idx=?", (index,))
            self.conn.execute("DELETE FROM chapters WHERE chapter_idx=?", (index,))
        log.info("Checkpoint șters pentru capitolul %d.", index)

    def close(self) -> None:
        self.conn.close()


def list_ollama_models(ollama_url: str = "http://127.0.0.1:11434") -> list[str]:
    response = requests.get(f"{ollama_url.rstrip('/')}/api/tags", timeout=10)
    response.raise_for_status()
    return sorted({
        str(item.get("name") or item.get("model") or "").strip()
        for item in response.json().get("models", [])
        if item.get("name") or item.get("model")
    }, key=str.casefold)


class OcrBackend:
    TAG_RE = re.compile(
        r"<\|(?:ref|det|/ref|/det|grounding|/grounding)\|>(?:\[\[.*?\]\])?",
        flags=re.DOTALL,
    )

    def __init__(
        self, engine: OcrEngineType, ollama_url: str, ocr_model: str = "deepseek-ocr",
        lang: str = "eng", timeout: int = 240, allow_fallback: bool = True,
    ) -> None:
        self.engine = engine
        self.ollama_url = ollama_url.rstrip("/")
        self.ocr_model = ocr_model
        self.lang = lang
        self.timeout = timeout
        self.allow_fallback = allow_fallback
        self.session = requests.Session()
        self.paddle_instance: Any = None
        self.used_deepseek = False

    def run(self, png_bytes: bytes) -> str:
        engines = [self.engine]
        if self.allow_fallback and self.engine == "deepseek":
            engines.extend(["tesseract", "paddle"])
        errors: list[str] = []
        for engine in engines:
            try:
                if engine == "deepseek":
                    text = self._deepseek(png_bytes)
                    self.used_deepseek = True
                elif engine == "tesseract":
                    text = self._tesseract(png_bytes)
                else:
                    text = self._paddle(png_bytes)
                if text.strip():
                    if engine != self.engine:
                        log.warning("Fallback OCR reușit cu %s.", engine)
                    return text
                errors.append(f"{engine}: rezultat gol")
            except Exception as exc:
                errors.append(f"{engine}: {exc}")
                log.warning("OCR %s a eșuat: %s", engine, exc)
        raise RuntimeError("Toate variantele OCR au eșuat: " + " | ".join(errors))

    def _deepseek(self, png_bytes: bytes) -> str:
        image_b64 = base64.b64encode(png_bytes).decode("ascii")
        payload = {
            "model": self.ocr_model, "stream": False, "keep_alive": "5m",
            "messages": [{
                "role": "user",
                "content": (
                    "<|grounding|>Convert this scanned book page to clean Markdown. "
                    "Preserve paragraphs, headings, dialogue, punctuation and *italics* "
                    "where visible. Do not invent text. Omit page numbers and running headers. "
                    "Return only the page text."
                ),
                "images": [image_b64],
            }],
            "options": {"temperature": 0.0},
        }
        response = self.session.post(
            f"{self.ollama_url}/api/chat", json=payload, timeout=self.timeout
        )
        response.raise_for_status()
        raw = response.json().get("message", {}).get("content", "")
        cleaned = self.TAG_RE.sub("", raw)
        cleaned = re.sub(r"\[\[\s*\d+\s*,\s*\d+\s*,\s*\d+\s*,\s*\d+\s*\]\]", "", cleaned)
        return self._clean(cleaned)

    def _tesseract(self, png_bytes: bytes) -> str:
        try:
            from PIL import Image
            import pytesseract
        except ImportError as exc:
            raise RuntimeError(
                "Fallback Tesseract necesită pillow, pytesseract și aplicația Tesseract instalată."
            ) from exc
        return self._clean(
            pytesseract.image_to_string(Image.open(io.BytesIO(png_bytes)), lang=self.lang, config="--psm 6")
        )

    def _paddle(self, png_bytes: bytes) -> str:
        try:
            import numpy as np
            from PIL import Image
            from paddleocr import PaddleOCR
        except ImportError as exc:
            raise RuntimeError("Fallback PaddleOCR necesită paddleocr, pillow și numpy.") from exc
        if self.paddle_instance is None:
            self.paddle_instance = PaddleOCR(
                use_angle_cls=True,
                lang="en" if self.lang.startswith("en") else self.lang,
                show_log=False,
            )
        image = Image.open(io.BytesIO(png_bytes)).convert("RGB")
        result = self.paddle_instance.ocr(np.array(image), cls=True)
        lines = [item[1][0].strip() for item in (result[0] if result and result[0] else []) if item[1][0].strip()]
        return self._clean("\n".join(lines))

    def unload(self) -> None:
        if not self.used_deepseek:
            return
        try:
            self.session.post(
                f"{self.ollama_url}/api/generate",
                json={"model": self.ocr_model, "prompt": "", "stream": False, "keep_alive": 0},
                timeout=30,
            )
            log.info("Am cerut Ollama să elibereze modelul OCR %s.", self.ocr_model)
        except requests.RequestException as exc:
            log.warning("Nu am putut elibera modelul OCR: %s", exc)

    @staticmethod
    def _clean(text: str) -> str:
        text = OcrBackend.TAG_RE.sub("", text)
        text = re.sub(r"\[\[\s*\d+\s*,\s*\d+\s*,\s*\d+\s*,\s*\d+\s*\]\]", "", text)
        text = re.sub(r"([A-Za-z])-\n([a-z])", r"\1\2", text)
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        text = re.sub(r"[ \t]+\n", "\n", text)
        return re.sub(r"\n{3,}", "\n\n", text).strip()


class PdfExtractor:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.ocr = OcrBackend(
            config.ocr_engine, config.ollama_url, config.ocr_model,
            config.ocr_lang, config.request_timeout, config.ocr_fallback,
        )

    def extract(self) -> tuple[list[PageData], list[list[Any]], dict[str, str]]:
        doc = fitz.open(str(self.config.input_path))
        toc = doc.get_toc()
        metadata = {
            "title": (doc.metadata.get("title") or "").strip(),
            "author": (doc.metadata.get("author") or "").strip(),
        }
        pages: list[PageData] = []
        ocr_count = 0
        try:
            log.info("Analizez PDF-ul (%d pagini)...", len(doc))
            for number, page in enumerate(doc, start=1):
                native_text = page.get_text("text").strip()
                if len(native_text) >= self.config.min_chars_per_page:
                    pages.append(PageData(number, self._native_markdown(page), False))
                    continue
                if page.get_images(full=False):
                    log.info("Pagina %d: fără text layer util -> DeepSeek OCR.", number)
                    pix = page.get_pixmap(dpi=self.config.ocr_dpi, alpha=False)
                    pages.append(PageData(number, self.ocr.run(pix.tobytes("png")), True))
                    ocr_count += 1
                else:
                    pages.append(PageData(number, self._native_markdown(page), False))
        finally:
            doc.close()
            self.ocr.unload()
        log.info(
            "PDF extras: %d pagini (%d native, %d OCR).",
            len(pages), len(pages) - ocr_count, ocr_count,
        )
        return pages, toc, metadata

    def _native_markdown(self, page: fitz.Page) -> str:
        height = page.rect.height
        top, bottom = height * 0.075, height * 0.925
        page_dict = page.get_text("dict", flags=fitz.TEXT_PRESERVE_WHITESPACE)
        blocks = sorted(page_dict.get("blocks", []), key=lambda b: (round(b["bbox"][1], 1), b["bbox"][0]))
        result: list[str] = []
        for block in blocks:
            if block.get("type") != 0:
                continue
            _, y0, _, y1 = block["bbox"]
            value = self._render_block(block)
            if value and not self._header_footer(value, y0, y1, top, bottom):
                result.append(value)
        return "\n\n".join(result)

    def _render_block(self, block: dict[str, Any]) -> str:
        lines: list[str] = []
        for line in block.get("lines", []):
            runs: list[tuple[bool, bool, str]] = []
            for span in line.get("spans", []):
                text = span.get("text", "")
                if not text:
                    continue
                flags = span.get("flags", 0)
                bold, italic = bool(flags & 16), bool(flags & 2)
                if runs and runs[-1][:2] == (bold, italic):
                    b, i, old = runs[-1]
                    runs[-1] = (b, i, old + text)
                else:
                    runs.append((bold, italic, text))
            parts: list[str] = []
            for bold, italic, text in runs:
                if not text.strip():
                    parts.append(text)
                    continue
                leading = text[:len(text) - len(text.lstrip())]
                trailing = text[len(text.rstrip()):]
                core = text.strip()
                if bold and italic:
                    core = f"***{core}***"
                elif bold:
                    core = f"**{core}**"
                elif italic:
                    core = f"*{core}*"
                parts.append(leading + core + trailing)
            clean = "".join(parts).strip()
            if clean:
                lines.append(clean)
        if not lines:
            return ""
        if self._is_verse(lines):
            return "\n".join(lines)
        joined = lines[0]
        for nxt in lines[1:]:
            if joined.endswith("-") and nxt and nxt[0].islower():
                joined = joined[:-1] + nxt
            else:
                joined += " " + nxt
        return re.sub(r"[ \t]{2,}", " ", joined).strip()

    @staticmethod
    def _header_footer(text: str, y0: float, y1: float, top: float, bottom: float) -> bool:
        plain = re.sub(r"[*_\x60]", "", text).strip()
        if not plain:
            return True
        if not (y1 <= top or y0 >= bottom):
            return False
        return bool(re.fullmatch(r"[\dIVXLCDMivxlcdm]+", plain)) or (len(plain) <= 60 and "\n" not in plain)

    @staticmethod
    def _is_verse(lines: list[str]) -> bool:
        if len(lines) < 3:
            return False
        sizes = [len(re.sub(r"[*_]", "", line)) for line in lines]
        return max(sizes) <= 62 and sum(sizes) / len(sizes) <= 48


class HtmlToMarkdownParser(HTMLParser):
    BLOCKS = {"p", "div", "blockquote", "li", "h1", "h2", "h3", "h4"}
    SKIP = {"head", "style", "script", "title"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.skip_depth = 0
        self.styles: list[tuple[str, bool, bool]] = []
        self.heading_tag: str | None = None
        self.heading_data: list[str] = []
        self.first_heading: str | None = None
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in self.SKIP:
            self.skip_depth += 1
            return
        if self.skip_depth:
            return
        if tag in {"h1", "h2", "h3"} and self.first_heading is None:
            self.heading_tag, self.heading_data = tag, []
        if tag in {"em", "i", "strong", "b"}:
            bold = tag in {"strong", "b"} or (self.styles[-1][1] if self.styles else False)
            italic = tag in {"em", "i"} or (self.styles[-1][2] if self.styles else False)
            self.styles.append((tag, bold, italic))
        elif tag == "br":
            self.parts.append("\n")
        elif tag in self.BLOCKS:
            self.parts.append("\n\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in self.SKIP and self.skip_depth:
            self.skip_depth -= 1
            return
        if self.skip_depth:
            return
        if tag in {"em", "i", "strong", "b"}:
            for index in range(len(self.styles) - 1, -1, -1):
                if self.styles[index][0] == tag:
                    self.styles = self.styles[:index]
                    break
        if tag == self.heading_tag:
            heading = re.sub(r"\s+", " ", "".join(self.heading_data)).strip()
            if heading:
                self.first_heading = heading
            self.heading_tag = None
            self.parts.append("\n\n")
        elif tag in self.BLOCKS:
            self.parts.append("\n\n")

    def handle_data(self, data: str) -> None:
        if self.skip_depth:
            return
        if self.heading_tag:
            self.heading_data.append(data)
            return
        value = re.sub(r"[ \t\r\n]+", " ", data)
        if not value.strip():
            self.parts.append(" ")
            return
        _, bold, italic = self.styles[-1] if self.styles else ("", False, False)
        core = value.strip()
        if bold and italic:
            core = f"***{core}***"
        elif bold:
            core = f"**{core}**"
        elif italic:
            core = f"*{core}*"
        self.parts.append((" " if value.startswith(" ") else "") + core + (" " if value.endswith(" ") else ""))

    def get_markdown(self) -> str:
        raw = "".join(self.parts)
        paragraphs = [re.sub(r"[ \t]{2,}", " ", p).strip() for p in re.split(r"\n{2,}", raw)]
        return "\n\n".join(p for p in paragraphs if p)


class EpubExtractor:
    def __init__(self, path: Path) -> None:
        self.path = path

    def extract(self) -> tuple[list[Chapter], dict[str, str]]:
        book = epub.read_epub(str(self.path))
        title = book.get_metadata("DC", "title")
        author = book.get_metadata("DC", "creator")
        metadata = {
            "title": title[0][0].strip() if title else "",
            "author": author[0][0].strip() if author else "",
        }
        titles = self._toc_titles(book.toc)
        chapters: list[Chapter] = []
        for item_id, _ in book.spine:
            item = book.get_item_with_id(item_id)
            if not item or item.get_type() != ebooklib.ITEM_DOCUMENT:
                continue
            parser = HtmlToMarkdownParser()
            parser.feed(item.get_content().decode("utf-8", errors="replace"))
            body = parser.get_markdown()
            if len(body) < 30:
                continue
            href = item.get_name().split("#")[0]
            chapter_title = titles.get(href) or titles.get(Path(href).name) or parser.first_heading
            chapter_title = chapter_title or f"Chapter {len(chapters) + 1}"
            chapters.append(Chapter(len(chapters) + 1, chapter_title, body))
        if not chapters:
            raise ValueError("Nu am găsit text de capitol în EPUB.")
        log.info("EPUB extras: %d capitole/secțiuni.", len(chapters))
        return chapters, metadata

    def _toc_titles(self, items: Any) -> dict[str, str]:
        result: dict[str, str] = {}
        for entry in items:
            if isinstance(entry, epub.Link):
                href = entry.href.split("#")[0]
                result[href] = entry.title.strip()
                result[Path(href).name] = entry.title.strip()
            elif isinstance(entry, (tuple, list)) and len(entry) >= 2:
                node, children = entry[0], entry[1]
                if hasattr(node, "href") and hasattr(node, "title"):
                    href = node.href.split("#")[0]
                    result[href] = node.title.strip()
                    result[Path(href).name] = node.title.strip()
                result.update(self._toc_titles(children))
        return result


class ChapterSplitter:
    HEADING = re.compile(
        r"^(?:\*{0,3})(CHAPTER\s+(?:[IVXLCDM]+|\d+|[A-Z][a-z]+)(?:[:.\-\s].*)?"
        r"|PROLOGUE|EPILOGUE|PRELUDE|PART\s+(?:[IVXLCDM]+|\d+)(?:[:.\-\s].*)?)(?:\*{0,3})$",
        re.IGNORECASE,
    )

    def split(self, pages: list[PageData], toc: list[list[Any]]) -> list[Chapter]:
        toc_items = [(str(title).strip(), int(page)) for level, title, page in toc if level == 1 and int(page) >= 1]
        if len(toc_items) >= 2:
            return self._from_toc(pages, toc_items)
        text = "\n\n".join(page.text for page in pages if page.text.strip())
        detected = self._from_headings(text)
        if len(detected) >= 2:
            log.info("Capitole detectate după titluri: %d.", len(detected))
            return detected
        log.warning("Fără titluri detectabile; folosesc grupuri de câte 15 pagini.")
        return self._from_page_groups(pages, 15) or [Chapter(1, "Document", text)]

    def _from_toc(self, pages: list[PageData], toc: list[tuple[str, int]]) -> list[Chapter]:
        by_page = {page.page_num: page.text for page in pages}
        last = max(by_page, default=0)
        chapters = []
        for index, (title, first) in enumerate(toc):
            end = toc[index + 1][1] - 1 if index + 1 < len(toc) else last
            body = self._stitch([by_page[p] for p in range(first, max(first, end) + 1) if p in by_page and by_page[p].strip()])
            if body:
                chapters.append(Chapter(len(chapters) + 1, title, body))
        return chapters

    def _from_headings(self, text: str) -> list[Chapter]:
        blocks = [b.strip() for b in re.split(r"\n{2,}", text) if b.strip()]
        chapters, title, body = [], "Front Matter", []
        for block in blocks:
            first = block.splitlines()[0].strip()
            if self.HEADING.match(first):
                if body:
                    chapters.append(Chapter(len(chapters) + 1, title, "\n\n".join(body)))
                    body = []
                lines = [re.sub(r"[*_]", "", line).strip() for line in block.splitlines() if line.strip()]
                title = " — ".join(lines[:2])
                if len(lines) > 2:
                    body.append("\n".join(lines[2:]))
            else:
                body.append(block)
        if body:
            chapters.append(Chapter(len(chapters) + 1, title, "\n\n".join(body)))
        return chapters

    def _from_page_groups(self, pages: list[PageData], size: int) -> list[Chapter]:
        chapters = []
        for start in range(0, len(pages), size):
            group = pages[start:start + size]
            body = self._stitch([p.text for p in group if p.text.strip()])
            if body:
                chapters.append(Chapter(
                    len(chapters) + 1,
                    f"Part {len(chapters) + 1} (Pages {group[0].page_num}-{group[-1].page_num})",
                    body,
                ))
        return chapters

    @staticmethod
    def _stitch(texts: list[str]) -> str:
        if not texts:
            return ""
        merged = texts[0]
        for nxt in texts[1:]:
            previous, following = merged.rstrip(), nxt.lstrip()
            if not previous:
                merged = following
            elif not following:
                continue
            elif previous[-1] not in ".!?\"'”»:" and following[0].islower():
                merged = previous[:-1] + following if previous.endswith("-") else previous + " " + following
            else:
                merged = previous + "\n\n" + following
        return merged

    @staticmethod
    def export_markdown(chapters: list[Chapter], folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        for chapter in chapters:
            slug = re.sub(r"[^a-zA-Z0-9]+", "_", chapter.title_en).strip("_").lower()[:40] or "chapter"
            (folder / f"{chapter.index:03d}_{slug}.md").write_text(
                f"# {chapter.title_en}\n\n{chapter.markdown_en}\n", encoding="utf-8"
            )


class Chunker:
    def __init__(self, max_chars: int = 2600) -> None:
        self.max_chars = max(500, max_chars)

    def chunk_chapter(self, chapter: Chapter) -> list[Chunk]:
        paragraphs = [p.strip() for p in re.split(r"\n{2,}", chapter.markdown_en) if p.strip()]
        chunks: list[Chunk] = []
        buffer: list[str] = []
        length = 0

        def flush() -> None:
            nonlocal buffer, length
            if buffer:
                chunks.append(Chunk(chapter.index, len(chunks), "prose", "\n\n".join(buffer)))
                buffer, length = [], 0

        for paragraph in paragraphs:
            if self._is_verse(paragraph):
                flush()
                chunks.append(Chunk(chapter.index, len(chunks), "verse", paragraph))
            else:
                if buffer and length + len(paragraph) + 2 > self.max_chars:
                    flush()
                buffer.append(paragraph)
                length += len(paragraph) + 2
        flush()
        return chunks

    @staticmethod
    def _is_verse(text: str) -> bool:
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if len(lines) < 3:
            return False
        lengths = [len(re.sub(r"[*_]", "", line)) for line in lines]
        return max(lengths) <= 65 and sum(lengths) / len(lengths) <= 50


class SanityChecker:
    @staticmethod
    def normalize(text: str) -> str:
        value = unicodedata.normalize("NFD", text.casefold())
        return "".join(char for char in value if unicodedata.category(char) != "Mn")

    def check(self, chunk: Chunk, translated: str, glossary: dict[str, str]) -> list[str]:
        issues = []
        source, target = chunk.text.strip(), translated.strip()
        if not target:
            return ["Traducerea este goală."]
        if len(source) >= 160:
            ratio = len(target) / len(source)
            if ratio < 0.70:
                issues.append(f"Traducere suspect de scurtă (raport {ratio:.2f}; posibile omisiuni).")
            elif ratio > 1.70:
                issues.append(f"Traducere suspect de lungă (raport {ratio:.2f}; verifică adaosurile).")
        if chunk.block_type == "prose":
            en_paras = [p for p in re.split(r"\n\s*\n", source) if p.strip()]
            ro_paras = [p for p in re.split(r"\n\s*\n", target) if p.strip()]
            if len(en_paras) >= 2 and len(ro_paras) == 1:
                issues.append(f"Paragrafe lipite: EN={len(en_paras)}, RO=1.")
            elif len(en_paras) >= 2 and abs(len(en_paras) - len(ro_paras)) > 1:
                issues.append(f"Număr diferit de paragrafe (EN={len(en_paras)}, RO={len(ro_paras)}).")

        normalized_target = self.normalize(target)
        missing = []
        for term_en, term_ro in glossary.items():
            if not re.search(rf"(?<!\w){re.escape(term_en)}(?!\w)", source, flags=re.IGNORECASE):
                continue
            for word in re.findall(r"[A-Za-zÀ-ž]+", term_ro):
                norm_word = self.normalize(word)
                if len(norm_word) < 3:
                    continue
                stem_len = len(norm_word) if len(norm_word) <= 4 else max(4, int(len(norm_word) * 0.72))
                if not re.search(rf"(?<!\w){re.escape(norm_word[:stem_len])}", normalized_target):
                    missing.append(f"{term_en} -> {term_ro}")
                    break
        if missing:
            issues.append("Termeni din glosar posibil nerespectați: " + ", ".join(missing[:6]))
        return issues


class OllamaClient:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.session = requests.Session()

    def chat(
        self, system_prompt: str, user_prompt: str, model: str | None = None,
        temperature: float | None = None, think: bool = False, json_mode: bool = False,
    ) -> str:
        payload: dict[str, Any] = {
            "model": model or self.config.model,
            "stream": False,
            "think": think,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "options": {
                "temperature": self.config.temperature if temperature is None else temperature,
                "num_ctx": self.config.num_ctx,
                "repeat_penalty": 1.05,
            },
        }
        if json_mode:
            payload["format"] = "json"
        last_error: Exception | None = None
        for attempt in range(1, self.config.max_retries + 1):
            try:
                response = self.session.post(
                    f"{self.config.ollama_url.rstrip('/')}/api/chat",
                    json=payload,
                    timeout=self.config.request_timeout,
                )
                response.raise_for_status()
                result = response.json()
                content = result.get("message", {}).get("content", "").strip()
                if content:
                    return content
                raise ValueError("Ollama a returnat un răspuns gol.")
            except Exception as exc:
                last_error = exc
                if attempt < self.config.max_retries:
                    delay = min(2 ** attempt, 12)
                    log.warning("Ollama (%d/%d): %s; reîncerc în %ds.", attempt, self.config.max_retries, exc, delay)
                    time.sleep(delay)
        raise RuntimeError(f"Apel Ollama eșuat după {self.config.max_retries} încercări: {last_error}")

    def unload(self, model: str) -> None:
        if not model:
            return
        try:
            self.session.post(
                f"{self.config.ollama_url.rstrip('/')}/api/generate",
                json={"model": model, "prompt": "", "stream": False, "keep_alive": 0},
                timeout=30,
            )
        except requests.RequestException as exc:
            log.warning("Nu am putut elibera modelul %s: %s", model, exc)


class GlossaryBuilder:
    def __init__(self, client: OllamaClient) -> None:
        self.client = client

    def build(self, chapters: list[Chapter], output_path: Path) -> dict[str, str]:
        existing: dict[str, str] = {}
        if output_path.exists():
            try:
                data = json.loads(output_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    existing = {str(k): str(v) for k, v in data.items() if str(k).strip() and str(v).strip()}
            except (OSError, json.JSONDecodeError):
                log.warning("Glosarul existent nu poate fi citit; creez unul nou.")
        found: dict[str, str] = {}
        system_prompt = (
            "Ești redactor literar bilingv engleză-română. Extrage nume de personaje, locuri, "
            "regiuni, instituții, titluri și termeni culturali recurenți care trebuie traduși "
            "consecvent. Folosește echivalentul românesc consacrat când este clar. Exclude cuvintele "
            "obișnuite. Returnează exclusiv JSON plat {\"Termen EN\":\"Echivalent RO\"}."
        )
        for chapter in chapters:
            for offset in range(0, len(chapter.markdown_en), 10000):
                window = chapter.markdown_en[offset:offset + 10000]
                if len(window.strip()) < 120:
                    continue
                log.info("[Glosar] Capitol %d/%d, segment %d.", chapter.index, len(chapters), offset // 10000 + 1)
                raw = self.client.chat(
                    system_prompt,
                    f"Capitol: {chapter.title_en}\n\nText:\n{window}\n\nReturnează JSON EN -> RO.",
                    temperature=0.1,
                    think=False,
                    json_mode=True,
                )
                for key, value in self.parse_dict(raw).items():
                    if key not in found and key not in existing:
                        found[key] = value
        merged = dict(sorted({**found, **existing}.items(), key=lambda item: item[0].casefold()))
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        log.info("Glosar salvat în %s (%d intrări).", output_path, len(merged))
        return merged

    @staticmethod
    def parse_dict(raw: str) -> dict[str, str]:
        text = raw.strip()
        fence = chr(96) * 3
        text = re.sub(r"^" + re.escape(fence) + r"(?:json)?\s*|\s*" + re.escape(fence) + r"$", "", text, flags=re.DOTALL)
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            return {}
        try:
            data = json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            return {}
        if not isinstance(data, dict):
            return {}
        return {str(k).strip(): str(v).strip() for k, v in data.items()
                if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip()}


class BookTranslator:
    def __init__(self, config: Config, client: OllamaClient) -> None:
        self.config, self.client = config, client
        self.checker = SanityChecker()
        self.glossary = self._load_glossary(config.glossary_path)

    @staticmethod
    def _load_glossary(path: Path | None) -> dict[str, str]:
        if not path or not path.exists():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Glosarul trebuie să fie JSON de forma {termen_en: termen_ro}.")
        return {str(k).strip(): str(v).strip() for k, v in data.items() if str(k).strip() and str(v).strip()}

    def _glossary_for(self, text: str) -> dict[str, str]:
        if len(self.glossary) <= 60:
            return self.glossary
        folded = text.casefold()
        return {k: v for k, v in self.glossary.items() if k.casefold() in folded}

    @staticmethod
    def _glossary_prompt(glossary: dict[str, str]) -> str:
        if not glossary:
            return ""
        return "GLOSAR OBLIGATORIU EN -> RO:\n" + "\n".join(f"- {k} -> {v}" for k, v in glossary.items())

    @staticmethod
    def _context_prompt(pairs: list[tuple[str, str]]) -> str:
        if not pairs:
            return ""
        lines = ["CONTEXT ANTERIOR (DOAR PENTRU CONTINUITATE; NU RETRADUCE):"]
        for en, ro in pairs:
            lines += [f"[EN] {en}", f"[RO] {ro}"]
        return "\n".join(lines)

    def translate_title(self, title: str) -> str:
        prompt = "\n\n".join(filter(None, [
            self._glossary_prompt(self._glossary_for(title)),
            f"Titlu original (EN):\n{title}\n\nTitlu în română:",
        ]))
        raw = self.client.chat(
            "Ești traducător literar engleză-română. Tradu numai titlul, natural și fidel. Fără explicații.",
            prompt, temperature=0.2, think=False,
        )
        return raw.splitlines()[0].strip().strip('"“”«»')

    def translate_checked(self, chunk: Chunk, context: list[tuple[str, str]]) -> tuple[str, list[str]]:
        glossary = self._glossary_for(chunk.text)
        if chunk.block_type == "verse":
            system = (
                "Tradu literar engleză-română un text în versuri. Păstrează sensul, muzicalitatea, "
                "rândurile și formatarea Markdown. Nu omite nimic. Returnează numai traducerea."
            )
        else:
            system = (
                "Ești traducător literar engleză-română. Scrie română naturală, expresivă și fluidă; "
                "adaptează topica; evită calcurile și pronumele redundante; păstrează timpurile, "
                "registrul dialogurilor, glosarul, paragrafele și formatarea Markdown. Nu inventa, "
                "nu omite și nu rezuma. Returnează numai traducerea."
            )
        feedback = ""
        best, best_issues = "", ["Nu a fost generată nicio traducere."]
        for attempt in range(1, self.config.max_retries + 1):
            prompt = "\n\n".join(filter(None, [
                self._glossary_prompt(glossary),
                self._context_prompt(context),
                f"FRAGMENT ORIGINAL EN:\n{chunk.text}{feedback}\n\nTRADUCERE RO:",
            ]))
            candidate = self.client.chat(system, prompt, temperature=self.config.temperature, think=self.config.think)
            issues = self.checker.check(chunk, candidate, glossary)
            if not issues:
                return candidate, []
            log.warning("Sanity %d/%d: %s", attempt, self.config.max_retries, " | ".join(issues))
            if not best or len(issues) < len(best_issues):
                best, best_issues = candidate, issues
            feedback = "\n\nCORECTEAZĂ EXACT ACESTE PROBLEME:\n- " + "\n- ".join(issues)
        return best, best_issues

    def audit_checked(
        self, chunk: Chunk, draft: str, context: list[tuple[str, str]]
    ) -> tuple[str, list[str]]:
        glossary = self._glossary_for(chunk.text)
        prompt = "\n\n".join(filter(None, [
            self._glossary_prompt(glossary),
            self._context_prompt(context),
            f"ORIGINAL EN:\n{chunk.text}",
            f"DRAFT RO:\n{draft}",
            "VERSIUNE FINALĂ RO:",
        ]))
        system = (
            "Ești redactor literar și auditor bilingv engleză-română. Compară originalul cu traducerea. "
            "Verifică fidelitatea, omisiunile, adaosurile, idiomurile, gramatica și naturalețea limbii. "
            "Elimină calcurile, păstrează vocea autorului și dialogurile. Respectă glosarul și paragrafele. "
            "Returnează exclusiv textul românesc revizuit, fără comentarii."
        )
        revised = self.client.chat(
            system, prompt, model=self.config.audit_model or self.config.model,
            temperature=self.config.audit_temperature, think=self.config.audit_think,
        )
        revised_issues = self.checker.check(chunk, revised, glossary)
        draft_issues = self.checker.check(chunk, draft, glossary)
        if len(revised_issues) > len(draft_issues):
            log.warning("Auditul a introdus probleme; păstrez draftul. %s", "; ".join(revised_issues))
            return draft, draft_issues
        return revised, revised_issues


class EpubBuilder:
    CSS = """
body { font-family: Georgia, 'Times New Roman', serif; line-height: 1.58; margin: 5% 6%; color: #1a1a1a; }
h1 { text-align: center; font-size: 1.5em; margin: 1.5em 0 1.2em; page-break-before: always; }
p { text-align: justify; text-indent: 1.4em; margin: .45em 0; }
h1 + p { text-indent: 0; }
.verse { margin: 1.1em 1.8em; font-style: italic; text-indent: 0; white-space: pre-line; }
"""

    def build(
        self, path: Path, title: str, author: str,
        chapters: list[tuple[int, str, list[tuple[BlockType, str]]]],
        cover_path: Path | None = None,
    ) -> None:
        book = epub.EpubBook()
        book.set_identifier("urn:uuid:" + hashlib.md5(f"{title}:{author}".encode("utf-8")).hexdigest())
        book.set_title(title)
        book.set_language("ro")
        book.add_author(author)
        if cover_path and cover_path.is_file():
            book.set_cover(cover_path.name, cover_path.read_bytes())
        css = epub.EpubItem(
            uid="style_main", file_name="style/main.css", media_type="text/css", content=self.CSS.encode()
        )
        book.add_item(css)
        spine = []
        for index, chapter_title, blocks in chapters:
            contents = [f"<h1>{html.escape(chapter_title)}</h1>"]
            for block_type, value in blocks:
                rendered = md_lib.markdown(value, extensions=["extra", "sane_lists", "nl2br"])
                contents.append(f'<div class="verse">{rendered}</div>' if block_type == "verse" else rendered)
            item = epub.EpubHtml(title=chapter_title, file_name=f"chapter_{index:03d}.xhtml", lang="ro")
            item.content = (
                "<html><head>" + f"<title>{html.escape(chapter_title)}</title>"
                '<link rel="stylesheet" type="text/css" href="style/main.css" />'
                "</head><body>" + "\n".join(contents) + "</body></html>"
            )
            item.add_item(css)
            book.add_item(item)
            spine.append(item)
        book.toc = tuple(spine)
        book.add_item(epub.EpubNcx())
        book.add_item(epub.EpubNav())
        book.spine = ["nav", *spine]
        path.parent.mkdir(parents=True, exist_ok=True)
        epub.write_epub(str(path), book, {})
        log.info("EPUB exportat: %s (%d capitole).", path, len(spine))


class BookTranslationPipeline:
    def __init__(self, config: Config) -> None:
        self.config = config
        config.workspace_dir.mkdir(parents=True, exist_ok=True)
        self.store = CheckpointStore(config.workspace_dir / "progress.db")
        self.client = OllamaClient(config)
        self.splitter = ChapterSplitter()
        self.chunker = Chunker(config.chunk_max_chars)

    def _load(self) -> tuple[list[Chapter], dict[str, str]]:
        if self.config.input_path.suffix.casefold() == ".epub":
            return EpubExtractor(self.config.input_path).extract()
        if self.config.input_path.suffix.casefold() == ".pdf":
            pages, toc, metadata = PdfExtractor(self.config).extract()
            chapters = self.splitter.split(pages, toc)
            if not chapters:
                raise ValueError("Nu am putut extrage text/capitole din PDF.")
            return chapters, metadata
        raise ValueError("Sunt acceptate doar PDF și EPUB.")

    def run(self) -> None:
        try:
            for index in self.config.retranslate_chapters:
                self.store.clear_chapter(index)
            chapters, metadata = self._load()
            self.splitter.export_markdown(chapters, self.config.workspace_dir / "chapters_en")
            log.info("Markdown sursă exportat.")
            if self.config.build_glossary:
                self.client.unload(self.config.model)
                path = self.config.glossary_path or self.config.workspace_dir / "glossary.json"
                GlossaryBuilder(self.client).build(chapters, path)
                log.info("Verifică glosarul înainte de traducere: %s", path)
                return
            if self.config.extract_only:
                log.info("Extragere completă. Fișierele Markdown sunt în chapters_en/.")
                return
            if not self.config.output_epub:
                raise ValueError("Lipsește calea EPUB de ieșire.")
            translator = BookTranslator(self.config, self.client)
            ro_dir = self.config.workspace_dir / "chapters_ro"
            ro_dir.mkdir(parents=True, exist_ok=True)
            result_chapters: list[tuple[int, str, list[tuple[BlockType, str]]]] = []
            audit_model = self.config.audit_model or self.config.model
            glossary_bytes = (
                self.config.glossary_path.read_bytes()
                if self.config.glossary_path and self.config.glossary_path.is_file()
                else b""
            )
            glossary_fingerprint = hashlib.sha256(glossary_bytes).hexdigest()[:12]
            translation_cache_key = f"{self.config.model}|glossary:{glossary_fingerprint}"

            for chapter in chapters:
                title_ro = self.store.get_chapter_title_ro(chapter.index, chapter.title_en)
                if not title_ro:
                    log.info("[Capitol %d/%d] Titlu: %s", chapter.index, len(chapters), chapter.title_en)
                    title_ro = translator.translate_title(chapter.title_en)
                    self.store.save_chapter_title(chapter.index, chapter.title_en, title_ro)
                chunks = self.chunker.chunk_chapter(chapter)
                context: list[tuple[str, str]] = []
                blocks: list[tuple[BlockType, str]] = []
                for number, chunk in enumerate(chunks, start=1):
                    record = self.store.get_chunk(chunk, translation_cache_key)
                    if record is None:
                        log.info("[Capitol %d/%d | Fragment %d/%d] Traduc...",
                                 chapter.index, len(chapters), number, len(chunks))
                        draft, issues = translator.translate_checked(chunk, context)
                        self.store.save_chunk(
                            chunk, draft, translation_cache_key, audited=False,
                            needs_review=bool(issues), review_note="; ".join(issues),
                        )
                        record = ChunkRecord(draft, False, bool(issues), "; ".join(issues), translation_cache_key, "")
                    target = record.translated_text
                    notes = record.review_note
                    if self.config.audit and (not record.audited or record.audit_model != audit_model):
                        log.info("[Capitol %d/%d | Fragment %d/%d] Audit bilingv...",
                                 chapter.index, len(chapters), number, len(chunks))
                        target, issues = translator.audit_checked(chunk, target, context)
                        notes = "; ".join(issues)
                        self.store.save_chunk(
                            chunk, target, translation_cache_key, audit_model=audit_model,
                            audited=True, needs_review=bool(issues), review_note=notes,
                        )
                    blocks.append((chunk.block_type, target))
                    context = self._update_context(context, chunk.text, target, self.config.context_paragraphs)
                (ro_dir / f"{chapter.index:03d}_ro.md").write_text(
                    f"# {title_ro}\n\n" + "\n\n".join(text for _, text in blocks) + "\n",
                    encoding="utf-8",
                )
                result_chapters.append((chapter.index, title_ro, blocks))

            self._write_report()
            title = self.config.title or metadata.get("title") or self.config.input_path.stem
            author = self.config.author or metadata.get("author") or "Autor necunoscut"
            EpubBuilder().build(self.config.output_epub, title, author, result_chapters, self.config.cover_path)
        finally:
            self.store.close()

    def _write_report(self) -> None:
        flagged = self.store.get_flagged_chunks()
        path = self.config.workspace_dir / "review_report.md"
        lines = ["# Raport de verificare", ""]
        if not flagged:
            lines.append("Nu au rămas avertismente automate.")
        else:
            lines.append("Fragmente care merită verificate manual:")
            lines.extend(
                f"- **Capitol {chapter}, fragment {chunk + 1}:** {note}"
                for chapter, chunk, note in flagged
            )
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        if flagged:
            log.warning("%d fragmente marcate în %s.", len(flagged), path)

    @staticmethod
    def _update_context(
        context: list[tuple[str, str]], source: str, target: str, limit: int
    ) -> list[tuple[str, str]]:
        if limit <= 0:
            return []
        en = [p.strip() for p in re.split(r"\n{2,}", source) if p.strip()]
        ro = [p.strip() for p in re.split(r"\n{2,}", target) if p.strip()]
        if len(en) == len(ro):
            context.extend(zip(en, ro))
        elif en and ro:
            context.append((en[-1], ro[-1]))
        return context[-limit:]


def parse_args() -> Config:
    parser = argparse.ArgumentParser(description="Traducere locală PDF/EPUB cu Ollama, OCR DeepSeek și audit.")
    parser.add_argument("input", type=Path, help="Document PDF sau EPUB.")
    parser.add_argument("-o", "--output", type=Path, default=None, help="EPUB rezultat.")
    parser.add_argument("-w", "--workspace", type=Path, default=Path("workspace_book"))
    parser.add_argument("-g", "--glossary", type=Path, default=None)
    parser.add_argument("-m", "--model", default="gemma4:31b")
    parser.add_argument("--audit-model", default=None)
    parser.add_argument("--ollama-url", default="http://127.0.0.1:11434")
    parser.add_argument("--ocr-engine", choices=["deepseek", "tesseract", "paddle"], default="deepseek")
    parser.add_argument("--ocr-model", default="deepseek-ocr")
    parser.add_argument("--ocr-lang", default="eng")
    parser.add_argument("--ocr-dpi", type=int, default=250)
    parser.add_argument("--no-ocr-fallback", action="store_true")
    parser.add_argument("--min-chars-per-page", type=int, default=40)
    parser.add_argument("--chunk-chars", type=int, default=2600)
    parser.add_argument("--context-paragraphs", type=int, default=3)
    parser.add_argument("--num-ctx", type=int, default=8192)
    parser.add_argument("--temperature", type=float, default=0.45)
    parser.add_argument("--audit-temperature", type=float, default=0.25)
    parser.add_argument("--think", action="store_true")
    parser.add_argument("--audit", action="store_true")
    parser.add_argument("--no-audit-think", action="store_true")
    parser.add_argument("--request-timeout", type=int, default=360)
    parser.add_argument("--max-retries", type=int, default=3)
    parser.add_argument("--title", default=None)
    parser.add_argument("--author", default=None)
    parser.add_argument("--cover", type=Path, default=None)
    parser.add_argument("--extract-only", action="store_true")
    parser.add_argument("--build-glossary", action="store_true")
    parser.add_argument("--retranslate-chapter", type=int, nargs="*", default=[])
    args = parser.parse_args()
    if not args.input.is_file():
        parser.error(f"Fișierul sursă nu există: {args.input}")
    if args.input.suffix.casefold() not in {".pdf", ".epub"}:
        parser.error("Formatul de intrare trebuie să fie PDF sau EPUB.")
    if not args.build_glossary and not args.extract_only and args.output is None:
        parser.error("Pentru traducere specifică -o/--output.")
    if not 100 <= args.ocr_dpi <= 600:
        parser.error("--ocr-dpi trebuie să fie între 100 și 600.")
    return Config(
        input_path=args.input, output_epub=args.output, workspace_dir=args.workspace,
        model=args.model, audit_model=args.audit_model, ollama_url=args.ollama_url,
        glossary_path=args.glossary, ocr_engine=args.ocr_engine, ocr_model=args.ocr_model,
        ocr_lang=args.ocr_lang, ocr_dpi=args.ocr_dpi, ocr_fallback=not args.no_ocr_fallback,
        min_chars_per_page=args.min_chars_per_page, chunk_max_chars=args.chunk_chars,
        context_paragraphs=args.context_paragraphs, temperature=args.temperature,
        audit_temperature=args.audit_temperature, num_ctx=args.num_ctx, think=args.think,
        audit=args.audit, audit_think=not args.no_audit_think,
        request_timeout=args.request_timeout, max_retries=max(1, args.max_retries),
        title=args.title, author=args.author, cover_path=args.cover,
        extract_only=args.extract_only, build_glossary=args.build_glossary,
        retranslate_chapters=args.retranslate_chapter,
    )


def main() -> None:
    BookTranslationPipeline(parse_args()).run()


if __name__ == "__main__":
    main()
