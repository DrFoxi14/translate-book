# Translate Book

A small local-first book translator for personal reading workflows. It runs on macOS, uses Ollama for every model call, and includes a minimal Romanian web interface.

## Quick start on macOS

Follow these steps the first time you set it up.

### 1. Install the prerequisites

1. Install **Ollama for Mac** from [ollama.com/download/mac](https://ollama.com/download/mac), then open the Ollama app.
2. Install **Python 3.11 or newer** from [python.org/downloads](https://www.python.org/downloads/macos/).
3. Open the **Terminal** app. Check that Python is new enough:

   ```bash
   python3 --version
   ```

   It should show Python 3.11 or newer. The `git` command is also required. If macOS asks to install command-line developer tools when you first use Git, accept the prompt.

Keep Ollama open while using the translator. It runs the AI models locally on your Mac.

### 2. Clone the repository

In Terminal, run these commands:

```bash
cd ~
git clone https://github.com/DrFoxi14/translate-book.git
cd translate-book
```

This creates a `translate-book` folder in your home directory and enters it.

### 3. Download the AI models and start the web app

Make sure the Ollama app is open, then run these commands **from inside the `translate-book` folder**:

```bash
git pull
ollama pull gemma4:26b
ollama pull gemma4:31b
ollama pull deepseek-ocr
bash run.command
```

The model downloads are large and can take a while the first time. They are stored locally by Ollama; you normally do not need to download them again. The first run of `run.command` creates a Python virtual environment (`.venv`) and installs the project's dependencies automatically.

### 4. Open the translator

When the terminal says the server is running, open this address in your browser:

[http://127.0.0.1:8765](http://127.0.0.1:8765)

Upload your PDF or EPUB, choose the translation options, and start the job. The translated reading copy is exported as an EPUB.

To stop the web app, return to Terminal and press **Ctrl + C**. Keep the Ollama app installed; it supplies the local models.

### 5. Start it again another day

After the first setup, you do not need to clone the repository or download the models again. Open Ollama, then run:

```bash
cd ~/translate-book
git pull
bash run.command
```

Then open [http://127.0.0.1:8765](http://127.0.0.1:8765) again. The `git pull` command gets the latest project changes. Your local data, glossaries, and workspaces are kept in the `data/` folder and are not part of Git.

---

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
- Enough unified memory for the chosen models. The Ollama tags used in the CLI example below are approximately 18 GB for `gemma4:26b`, 19–20 GB for `gemma4:31b`, and 6.7 GB for `deepseek-ocr`. Ollama loads models on demand; the translation and audit models do not need to be resident simultaneously.

## Install models

The Quick start above downloads the models used by the recommended CLI workflow. You can also download them manually:

```bash
ollama pull gemma4:26b
ollama pull gemma4:31b
ollama pull deepseek-ocr
```

The exact local tags can be checked with `ollama list`. The app's model inputs are editable, and the UI has a button to discover installed Ollama models.

## Run the web interface

If the repository is already cloned and its models are installed:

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

The following example uses **Gemma 4 26B for translation** and **Gemma 4 31B for the bilingual literary audit**. It first generates a project-specific glossary, then translates and exports the book as an EPUB.

Install dependencies once if you have not already run `bash run.command`:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Run these commands from the repository folder. Replace `cartea.pdf` with the actual PDF filename or path.

### 1. Generate the glossary

```bash
python book_translator.py cartea.pdf \
  -w work_rivers -g work_rivers/glossary.json \
  -m gemma4:26b --build-glossary
```

This extracts the book and builds `work_rivers/glossary.json`. Check the generated glossary before starting the translation. For scanned PDF pages, DeepSeek-OCR is used when the page has insufficient selectable text and contains an embedded image.

### 2. Translate, audit, and export the EPUB

```bash
python book_translator.py cartea.pdf -o Cartea_RO.epub \
  -w work_rivers -g work_rivers/glossary.json \
  -m gemma4:26b --audit --audit-model gemma4:31b --no-audit-think
```

This uses:

- `gemma4:26b` for the first Romanian translation and automatic sanity-check retries.
- `gemma4:31b` for the bilingual audit and literary revision.
- `--no-audit-think` to disable the audit model's extended thinking mode.
- `work_rivers/progress.db` to save completed chunks and audit checkpoints.
- `Cartea_RO.epub` as the final reflowable Romanian reading copy.

**To resume after an interruption**, run the same translation command again with the same input, output, workspace, glossary, and model options. Completed chunks are read from the SQLite checkpoint database instead of being translated again. Keep the `work_rivers` folder; it contains the glossary and progress database.

### Other useful options

- `--ocr-engine deepseek|tesseract|paddle` selects the OCR engine.
- `--ocr-model deepseek-ocr` changes the Ollama OCR model tag.
- `--ocr-dpi 250` controls the rendered resolution for scanned PDF pages.
- `--no-ocr-fallback` disables the optional Tesseract/Paddle fallbacks.
- `--extract-only` extracts English chapter Markdown without translating.
- `--retranslate-chapter 2 4` clears the cached translation for selected chapter numbers.
- `--think` enables model reasoning on the initial translation pass.
- `--title` and `--author` override EPUB metadata; `--cover` adds an image cover.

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
