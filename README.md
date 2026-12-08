# Translate Book

A small local-first web app for personal document translation with an optional literary review and correction pass. It runs on your Mac, serves its interface at 127.0.0.1, and sends prompts only to your local Ollama server.

## What it does

- Accepts PDF, EPUB, DOCX, TXT, and Markdown files.
- Extracts document paragraphs locally. Scanned PDFs without a text layer are not OCR-processed.
- Translates in manageable chunks with TranslateGemma (or another Ollama model).
- Reviews Romanian fluency, idioms, grammar, omissions, and meaning against the source with a second Ollama model.
- Sends only flagged chunks through a limited correction pass, then performs a final review.
- Exports DOCX and TXT, with a small issue report in the job status.
- Detects models already installed in Ollama so model names can be selected in the web UI.

## Requirements

- macOS with Python 3.11 or newer.
- Ollama installed and running at http://127.0.0.1:11434.
- A local translation model and a local review model. TranslateGemma 27B is available in the Ollama library as `translategemma:27b`. Muse Glimmer is supported by Ollama; use the exact model tag shown by `ollama list` (the default in this project matches the local alias previously used on this Mac).
- Enough unified memory for the chosen quantizations. The app deliberately runs the translation and review stages sequentially, then asks Ollama to unload each model before loading the other.

## Setup on macOS

1. Start Ollama and make sure its local API is responding.
2. Pull a translation model if it is not already installed: `ollama pull translategemma:27b`.
3. Install or pull Muse Glimmer using the model tag supported by your Ollama setup. Confirm exact names with `ollama list`.
4. In this repository, create a Python environment: `python3 -m venv .venv`.
5. Activate it: `source .venv/bin/activate`.
6. Install dependencies: `pip install -r requirements.txt`.
7. Copy `.env.example` to `.env` and edit the model names if necessary.
8. Start the app: `python app.py`.
9. Open http://127.0.0.1:8765 in your browser.

You can also run `bash run.command`; it creates the virtual environment, installs dependencies, and starts the server.

## First run

- Press **Verifică Ollama** in the UI to confirm that the local API is reachable and see installed model names.
- Choose your source and target languages, select the translator and reviewer models, upload a document, and start.
- Keep the browser tab open while the local job runs. You can download the DOCX or TXT when it finishes.
- Use **Șterge jobul** to remove the source file, output files, and job data from this app's local data folder.

## Configuration

Environment variables are documented in `.env.example`. The most useful are `OLLAMA_BASE_URL`, `TRANSLATOR_MODEL`, `REVIEWER_MODEL`, `CHUNK_CHARS`, `MAX_UPLOAD_MB`, and `DATA_DIR`.

## Privacy and rights

The web server binds to 127.0.0.1 by default. Uploaded documents, job state, and exports are stored in the local `data/` folder, which is excluded from Git. The app does not upload documents to a cloud service. Model requests go to the Ollama URL configured locally.

Only use documents you wrote, documents in the public domain, or documents you are authorized to translate. Buying or downloading a copy does not automatically grant translation rights. The confirmation checkbox in the UI is a reminder, not a legal verification or permission grant.

## Known limitations

- A PDF must contain selectable text. Scanned pages need OCR in a separate workflow; OCR is intentionally not bundled in this first version.
- Layout, illustrations, page design, footnotes, and complex tables are not reproduced. The app exports clean flowing text in DOCX/TXT.
- Local model quality varies. The reviewer is an aid, not a guarantee of accuracy or literary equivalence. Review flagged passages before relying on them.
- Job state is held in memory while the server is running. Downloaded files remain in `data/` until you delete the job or remove that folder yourself.

## Sources

- Ollama TranslateGemma model page: https://ollama.com/library/translategemma
- Meta Muse Glimmer documentation: https://dev.meta.ai/docs/muse-glimmer
- Ollama API documentation: https://docs.ollama.com/api
