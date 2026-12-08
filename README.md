# Translate Book

A small local-first book translator for personal reading workflows. It runs on macOS, uses Ollama for every model call, and includes a minimal Romanian web interface.

## Pipeline

- **PDF / EPUB input.** PDF pages with enough selectable text use PyMuPDF directly. Native text formatting is converted to Markdown, including visible italics and bold. EPUB chapter XHTML is converted to Markdown with Python's standard-library HTML parser.
- **Selective OCR.** A PDF page is sent to DeepSeek-OCR only when it has too little native text and contains an embedded image. OCR is called through the same local Ollama server; no separate Tesseract installation is needed for the default path. OCR output is cleaned of common DeepSeek grounding/detection tags.
- **Optional OCR fallbacks.** If DeepSeek fails, the script can try Tesseract and then PaddleOCR when their optional Python packages and system dependencies are installed. Disable fallback with `--no-ocr-fallback`.
- **Glossary.** `--build-glossary` scans each extracted chapter in windows and generates `glossary.json` with recurring people, places, titles, and terms. Review the JSON before translating.
- **Translation + sanity checks.** Gemma 4 translates chapter chunks. Checks compare approximate source/target length, paragraph counts, and glossary terms. A failed check is sent back to the model as explicit feedback for another attempt.
- **Bilingual audit.** `--audit` asks the audit model to compare English source and Romanian draft. Think is enabled for the audit by default; use `--no-audit-think` to reduce latency. The audit can use a separate model via `--audit-model`.
- **SQLite checkpoints.** The workspace stores translated chunks, audit state, and chapter titles. Running the same CLI command again with the same workspace resumes completed chunks. The web app also keeps a persistent workspace per document filename under `data/workspaces/`.
- **EPUB output.** A clean text-first EPUB is assembled with chapters, a simple stylesheet, and Markdown emphasis. It does not reproduce the source page layout or images.

## Requirements

- macOS and Python 3.11 or newer.
- Ollama 0.13.0 or newer, running at `http://127.0.0.1:11434`.
- Enough unified memory for the chosen models. The default `gemma4:31b` model is roughly 19–20 GB in the Ollama library; DeepSeek-OCR is roughly 6.7 GB. Loading and unloading models may take time.

## Install models

```bash
ollama pull gemma4:31b
ollama pull deepseek-ocr
```

The exact local tags can be checked with `ollama list`. The app's model inputs are editable, and the UI has a button to discover installed Ollama models.

## Run the web interface

```bash
bash run.command
```

Open [http://127.0.0.1:8765](http://127.0.0.1:8765). The interface lets you:

- Upload a PDF or EPUB.
- Choose full translation, glossary generation, or Markdown-only extraction.
- Select the translator, optional audit model, OCR engine, OCR model, context size, and chunk size.
- Generate a glossary first and then select it during translation.
- Watch the job log and download EPUB, glossary JSON, review report, or extracted Markdown.

The web server binds to `127.0.0.1` by default. Uploaded source files and outputs are stored under the local `data/` folder. Model calls are sent only to the configured Ollama URL.

## CLI usage

Install dependencies once:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 1. Extract chapters and build a glossary

```bash
python book_translator.py book.pdf \
  --workspace work_book \
  --glossary work_book/glossary.json \
  --build-glossary
```

This also works with `book.epub`. For scanned PDFs, DeepSeek-OCR is used on image pages that lack useful text-layer content. Inspect and edit the generated glossary JSON before continuing.

### 2. Translate and audit into EPUB

```bash
python book_translator.py book.pdf \
  --output Book_RO.epub \
  --workspace work_book \
  --glossary work_book/glossary.json \
  --model gemma4:31b \
  --audit
```

By default, the audit uses the same model as translation. To choose another local reviewer, add `--audit-model MODEL_TAG`. To turn off audit reasoning for a faster pass, add `--no-audit-think`.

### Other useful options

- `--ocr-engine deepseek|tesseract|paddle` selects the OCR engine.
- `--ocr-model deepseek-ocr` changes the Ollama OCR model tag.
- `--ocr-dpi 250` controls the rendered resolution for scanned PDF pages.
- `--no-ocr-fallback` disables the optional Tesseract/Paddle fallbacks.
- `--extract-only` extracts English chapter Markdown without translating.
- `--retranslate-chapter 2 4` clears the cached translation for selected chapter numbers.
- `--think` enables model reasoning on the initial translation pass.
- `--title` and `--author` override EPUB metadata; `--cover` adds an image cover.

To resume a CLI run, keep using the same `--workspace` directory. The SQLite database is `progress.db`. The app's workspaces live under `data/workspaces/<document-name>-<source-hash>/` and are intentionally not removed when a temporary job is deleted.

## Optional OCR fallback packages

DeepSeek-OCR is the default and does not need Tesseract. If you want the optional fallback engines:

- Tesseract: install the Tesseract application for macOS, then `pip install pillow pytesseract`.
- PaddleOCR: install the compatible PaddleOCR, Pillow, and NumPy packages for your Python/macOS environment.

These fallback engines do not return the same rich Markdown structure as DeepSeek-OCR.

## Limitations

- OCR only runs on PDF pages detected as image-based with insufficient selectable text. Mixed layouts and unusual scans may need manual inspection.
- PDF text extraction and OCR cannot guarantee perfect reading order on complex layouts, footnotes, tables, or multi-column pages.
- The EPUB export is a clean reading copy, not a page-faithful replica of the original PDF.
- Sanity checks and the bilingual audit are aids, not proof of literary accuracy. Review flagged passages and the final text.
- Scanned EPUB pages are unusual; the current EPUB path expects normal text-based chapter content.

## Copyright and privacy

Use only documents you wrote, works in the public domain, or works you are authorized to translate. Purchasing a copy does not automatically grant translation rights. The confirmation checkbox is a reminder, not a rights check or permission grant.

The application binds to localhost and calls the local Ollama service. It does not send documents to a cloud translation API. Local job data is stored in `data/`; remove temporary jobs from the interface. Persistent workspaces and glossaries are kept so interrupted translations can be resumed.
