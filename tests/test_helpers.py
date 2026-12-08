from pathlib import Path

from book_translator import (
    Chapter,
    ChapterSplitter,
    CheckpointStore,
    Chunk,
    Chunker,
    GlossaryBuilder,
    HtmlToMarkdownParser,
    OcrBackend,
    SanityChecker,
)


def test_chunker_keeps_all_paragraphs_and_splits_large_chapter():
    chapter = Chapter(
        1,
        "Chapter 1",
        "\n\n".join(["A" * 280, "B" * 280, "C" * 280]),
    )
    chunks = Chunker(max_chars=500).chunk_chapter(chapter)

    assert len(chunks) == 3
    assert [chunk.text for chunk in chunks] == ["A" * 280, "B" * 280, "C" * 280]
    assert [chunk.chunk_idx for chunk in chunks] == [0, 1, 2]


def test_sanity_checker_detects_empty_and_paragraph_collapse():
    checker = SanityChecker()
    chunk = Chunk(1, 0, "prose", "First paragraph.\n\nSecond paragraph.")

    assert checker.check(chunk, "", {}) == ["Traducerea este goală."]
    issues = checker.check(chunk, "First paragraph. Second paragraph.", {})
    assert any("Paragrafe lipite" in issue for issue in issues)


def test_sanity_checker_accepts_romanian_diacritics_and_inflection():
    checker = SanityChecker()
    chunk = Chunk(1, 0, "prose", "Judea was a region.")
    issues = checker.check(chunk, "Iudeei i se spunea astfel.", {"Judea": "Iudeea"})
    assert not any("glosar" in issue.casefold() for issue in issues)


def test_checkpoint_store_resumes_same_model_and_invalidates_changed_model(tmp_path: Path):
    store = CheckpointStore(tmp_path / "progress.db")
    chunk = Chunk(2, 0, "prose", "A short source paragraph.")
    store.save_chunk(
        chunk,
        "Un paragraf sursă scurt.",
        model="gemma4:31b",
        audited=True,
        needs_review=False,
        review_note="",
    )

    cached = store.get_chunk(chunk, "gemma4:31b")
    assert cached is not None
    assert cached.translated_text == "Un paragraf sursă scurt."
    assert cached.audited is True
    assert store.get_chunk(chunk, "another-model") is None
    store.close()


def test_markdown_parser_preserves_paragraphs_and_italics():
    parser = HtmlToMarkdownParser()
    parser.feed(
        "<html><body><p>First <em>italic phrase</em>.</p>"
        "<p>Second paragraph.</p></body></html>"
    )
    result = parser.get_markdown()

    assert "First *italic phrase*." in result
    assert "Second paragraph." in result
    assert "\n\n" in result


def test_chapter_splitter_detects_standard_chapter_headings():
    text = "Opening text.\n\nCHAPTER 1\n\nFirst chapter text.\n\nCHAPTER 2\n\nSecond chapter text."
    chapters = ChapterSplitter()._from_headings(text)

    assert len(chapters) == 3
    assert chapters[1].title_en == "CHAPTER 1"
    assert "First chapter text." in chapters[1].markdown_en


def test_deepseek_ocr_cleanup_removes_grounding_tags_and_repairs_hyphens():
    value = OcrBackend._clean("<|ref|>[[1, 2, 3, 4]] trans-\nlation<|det|>")
    assert value == "translation"


def test_glossary_json_parser_reads_model_output():
    parsed = GlossaryBuilder.parse_dict('{"Judea": "Iudeea", "Roman": "roman"}')
    assert parsed == {"Judea": "Iudeea", "Roman": "roman"}


def test_glossary_json_parser_handles_markdown_fence():
    fenced = chr(96) * 3 + 'json\n{"Rivendell": "Rivendell"}\n' + chr(96) * 3
    assert GlossaryBuilder.parse_dict(fenced) == {"Rivendell": "Rivendell"}
