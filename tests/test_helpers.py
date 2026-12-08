from pathlib import Path

from extractors import extract_paragraphs
from translator import _language, _make_chunks, _marked, _parse_marked


def test_language_codes_are_read_from_label():
    assert _language("English (en)", "en") == ("English", "en")
    assert _language("Romanian (ro)", "ro") == ("Romanian", "ro")


def test_language_names_have_common_aliases():
    assert _language("română", "ro") == ("Romanian", "ro")
    assert _language("Deutsch", "en") == ("German", "de")


def test_marked_paragraphs_round_trip():
    items = [(0, "The door was open."), (1, "The room was silent.")]
    rendered = _marked(items)
    translated = rendered.replace("The door was open.", "Ușa era deschisă.")
    translated = translated.replace("The room was silent.", "Camera era tăcută.")
    parsed = _parse_marked(translated, [0, 1])

    assert parsed == {
        0: "Ușa era deschisă.",
        1: "Camera era tăcută.",
    }


def test_plain_paragraph_fallback_keeps_boundaries():
    parsed = _parse_marked("Salut!\n\nCe faci?", [0, 1])
    assert parsed == {0: "Salut!", 1: "Ce faci?"}


def test_chunker_does_not_drop_paragraphs(monkeypatch):
    import translator

    monkeypatch.setattr(translator, "CHUNK_CHARS", 50)
    source = ["A" * 25, "B" * 25, "C" * 25]
    chunks = _make_chunks(source)
    flattened = [item for chunk in chunks for item in chunk]

    assert [index for index, _ in flattened] == [0, 1, 2]
    assert [text for _, text in flattened] == source


def test_plain_text_extraction_preserves_paragraphs(tmp_path: Path):
    source = tmp_path / "sample.txt"
    source.write_text("First paragraph.\n\nSecond paragraph.\n", encoding="utf-8")

    assert extract_paragraphs(source) == ["First paragraph.", "Second paragraph."]
