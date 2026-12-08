from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import threading
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from book_translator import list_ollama_models

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
DATA_DIR = Path(os.getenv("DATA_DIR", str(ROOT / "data"))).expanduser()
GLOSSARY_DIR = DATA_DIR / "glossaries"
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "100"))
OLLAMA_URL = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
HOST = os.getenv("HOST", "127.0.0.1")
PORT = int(os.getenv("PORT", "8765"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
GLOSSARY_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="Translate Book", version="0.2.0")
app.mount("/static", StaticFiles(directory=str(ROOT / "static")), name="static")
JOBS: dict[str, dict[str, Any]] = {}
LOCK = threading.RLock()


def now() -> str:
    return datetime.now().astimezone().strftime("%H:%M:%S")


def safe_stem(filename: str) -> str:
    value = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(filename).stem).strip("-._")
    return (value or "document")[:70]


def log_line(job_id: str, message: str) -> None:
    with LOCK:
        job = JOBS.get(job_id)
        if job:
            job.setdefault("logs", []).append({"time": now(), "message": message.rstrip()})
            job["logs"] = job["logs"][-250:]


def public_job(job: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "job_id", "filename", "mode", "status", "phase", "progress", "message",
        "logs", "error", "created_at", "completed_at", "download_ready",
        "output_epub_name", "glossary_name",
    )
    return {key: job.get(key) for key in keys if key in job}


def _run_cli(
    job_id: str, command: list[str], mode: str, folder: Path,
    workspace: Path, output_epub: Path | None, glossary: Path,
) -> None:
    with LOCK:
        if job_id not in JOBS:
            return
        JOBS[job_id].update(status="running", phase="Pornire", progress=2, message="Pornesc pipeline-ul local.")
    try:
        log_line(job_id, "Rulez pipeline-ul local book_translator.py.")
        process = subprocess.Popen(
            command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
        )
        with LOCK:
            if job_id in JOBS:
                JOBS[job_id]["process"] = process

        assert process.stdout is not None
        for line in process.stdout:
            clean = line.rstrip()
            log_line(job_id, clean)
            with LOCK:
                job = JOBS.get(job_id)
                if job:
                    if "[Glosar]" in clean or "Glosar salvat" in clean:
                        job["phase"] = "Glosar"
                        job["progress"] = max(job["progress"], 20)
                    elif "OCR" in clean or "pagina" in clean.casefold() and "scan" in clean.casefold():
                        job["phase"] = "OCR"
                        job["progress"] = max(job["progress"], 8)
                    elif "Analizez PDF" in clean or "EPUB extras" in clean:
                        job["phase"] = "Extragere"
                        job["progress"] = max(job["progress"], 5)
                    elif "Audit bilingv" in clean:
                        job["phase"] = "Audit"
                        job["progress"] = max(job["progress"], 55)
                    elif "[Capitol " in clean or "Traduc" in clean:
                        job["phase"] = "Traducere"
                        job["progress"] = max(job["progress"], 25)
                    elif "EPUB exportat" in clean:
                        job["phase"] = "Export"
                        job["progress"] = max(job["progress"], 95)
                    if clean:
                        job["message"] = clean[-250:]
                    if job.get("cancel_requested") and process.poll() is None:
                        process.terminate()

        return_code = process.wait()
        with LOCK:
            job = JOBS.get(job_id)
            if not job:
                return
            cancelled = bool(job.get("cancel_requested"))
            job.pop("process", None)

        if cancelled:
            with LOCK:
                JOBS[job_id].update(status="cancelled", phase="Anulat", message="Procesarea a fost oprită.")
            return
        if return_code != 0:
            with LOCK:
                JOBS[job_id].update(
                    status="failed", phase="Eroare", message="Pipeline-ul s-a oprit cu eroare.",
                    error=f"book_translator.py a returnat codul {return_code}. Consultă jurnalul.",
                )
            return

        download_data: dict[str, Any] = {}
        if mode == "translate":
            if not output_epub or not output_epub.is_file():
                raise RuntimeError("EPUB-ul rezultat nu a fost găsit.")
            report = workspace / "review_report.md"
            download_data = {
                "output_epub": str(output_epub),
                "output_epub_name": output_epub.name,
                "report_path": str(report) if report.is_file() else None,
            }
        elif mode == "glossary":
            if not glossary.is_file():
                raise RuntimeError("glossary.json nu a fost găsit.")
            download_data = {"glossary_path": str(glossary), "glossary_name": glossary.name}
        else:
            markdown_dir = workspace / "chapters_en"
            archive = folder / "source-markdown.zip"
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zipped:
                for path in markdown_dir.glob("*.md"):
                    zipped.write(path, arcname=path.name)
            download_data = {"markdown_zip": str(archive)}

        with LOCK:
            JOBS[job_id].update(
                status="completed", phase="Gata", progress=100,
                message="Procesarea s-a încheiat.", completed_at=datetime.now().astimezone().isoformat(),
                download_ready=True, **download_data,
            )
        log_line(job_id, "Job finalizat cu succes.")
    except Exception as exc:
        log_line(job_id, f"Eroare: {exc}")
        with LOCK:
            if job_id in JOBS:
                JOBS[job_id].pop("process", None)
                JOBS[job_id].update(status="failed", phase="Eroare", message="Procesarea a eșuat.", error=str(exc))


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    return HTMLResponse((ROOT / "static" / "index.html").read_text(encoding="utf-8"))


@app.get("/api/models")
def models() -> dict[str, Any]:
    try:
        return {"ok": True, "models": list_ollama_models(OLLAMA_URL), "base_url": OLLAMA_URL}
    except Exception as exc:
        return {"ok": False, "models": [], "base_url": OLLAMA_URL, "error": str(exc)}


@app.get("/api/glossaries")
def glossaries() -> dict[str, Any]:
    return {"glossaries": sorted(path.name for path in GLOSSARY_DIR.glob("*.json"))}


@app.post("/api/jobs")
async def create_job(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    mode: str = Form("translate"),
    model: str = Form("gemma4:31b"),
    audit_model: str = Form(""),
    ocr_engine: str = Form("deepseek"),
    ocr_model: str = Form("deepseek-ocr"),
    ocr_dpi: int = Form(250),
    chunk_chars: int = Form(2600),
    num_ctx: int = Form(8192),
    audit: bool = Form(True),
    audit_think: bool = Form(True),
    think: bool = Form(False),
    glossary_name: str = Form(""),
    title: str = Form(""),
    author: str = Form(""),
    retranslate_chapters: str = Form(""),
    rights_confirmed: bool = Form(False),
) -> dict[str, str]:
    if not rights_confirmed:
        raise HTTPException(400, "Confirmă că ai dreptul să traduci documentul sau că este în domeniul public.")
    if mode not in {"translate", "glossary", "extract"}:
        raise HTTPException(400, "Mod de lucru necunoscut.")
    filename = Path(file.filename or "document").name
    extension = Path(filename).suffix.casefold()
    if extension not in {".pdf", ".epub"}:
        raise HTTPException(400, "Încarcă un PDF sau EPUB.")
    if ocr_engine not in {"deepseek", "tesseract", "paddle"} or not model.strip() or not ocr_model.strip():
        raise HTTPException(400, "Verifică numele modelelor și motorul OCR.")
    if not 100 <= ocr_dpi <= 600 or not 800 <= chunk_chars <= 10000:
        raise HTTPException(400, "Setările OCR/chunk sunt în afara intervalului permis.")
    if not 2048 <= num_ctx <= 262144:
        raise HTTPException(400, "num_ctx trebuie să fie între 2048 și 262144.")

    data = await file.read(MAX_UPLOAD_MB * 1024 * 1024 + 1)
    if not data:
        raise HTTPException(400, "Fișierul este gol.")
    if len(data) > MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(413, f"Limita de încărcare este {MAX_UPLOAD_MB} MB.")

    job_id = uuid4().hex
    folder = DATA_DIR / job_id
    folder.mkdir(parents=True)
    source = folder / ("source" + extension)
    source.write_bytes(data)
    stem = safe_stem(filename)
    source_fingerprint = hashlib.sha256(data).hexdigest()[:12]
    workspace = DATA_DIR / "workspaces" / f"{stem}-{source_fingerprint}"
    workspace.mkdir(parents=True, exist_ok=True)
    glossary = GLOSSARY_DIR / f"{stem}-{source_fingerprint}.glossary.json"

    if mode == "translate" and glossary_name:
        selected = GLOSSARY_DIR / Path(glossary_name).name
        if not selected.is_file() or selected.suffix.casefold() != ".json":
            raise HTTPException(400, "Glosarul selectat nu există.")
        glossary = selected

    output_epub = folder / f"{stem}_RO.epub"
    command = [
        sys.executable, str(ROOT / "book_translator.py"), str(source),
        "--workspace", str(workspace), "--model", model.strip(),
        "--ocr-engine", ocr_engine, "--ocr-model", ocr_model.strip(),
        "--ocr-dpi", str(ocr_dpi), "--chunk-chars", str(chunk_chars),
        "--num-ctx", str(num_ctx), "--ollama-url", OLLAMA_URL,
    ]
    if audit_model.strip():
        command += ["--audit-model", audit_model.strip()]
    if mode == "glossary":
        command += ["--build-glossary", "--glossary", str(glossary)]
    elif mode == "extract":
        command += ["--extract-only"]
    else:
        command += ["--output", str(output_epub), "--glossary", str(glossary)]
        if title.strip():
            command += ["--title", title.strip()]
        if author.strip():
            command += ["--author", author.strip()]
        if audit:
            command.append("--audit")
        if not audit_think:
            command.append("--no-audit-think")
        if think:
            command.append("--think")
        chapter_numbers = re.findall(r"\\d+", retranslate_chapters)
        if chapter_numbers:
            if any(int(number) < 1 or int(number) > 10000 for number in chapter_numbers):
                raise HTTPException(400, "Numerele capitolelor trebuie să fie între 1 și 10000.")
            command += ["--retranslate-chapter", *chapter_numbers]

    with LOCK:
        JOBS[job_id] = {
            "job_id": job_id, "filename": filename, "mode": mode,
            "status": "queued", "phase": "În coadă", "progress": 0,
            "message": "Job adăugat în coadă.",
            "logs": [{"time": now(), "message": "Document primit."}],
            "created_at": datetime.now().astimezone().isoformat(),
            "cancel_requested": False, "download_ready": False, "folder": str(folder),
        }
    background_tasks.add_task(
        _run_cli, job_id, command, mode, folder, workspace, output_epub, glossary
    )
    return {"job_id": job_id}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict[str, Any]:
    with LOCK:
        job = JOBS.get(job_id)
        if not job:
            raise HTTPException(404, "Jobul nu există.")
        return public_job(job)


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str) -> dict[str, str]:
    with LOCK:
        job = JOBS.get(job_id)
        if not job:
            raise HTTPException(404, "Jobul nu există.")
        if job.get("status") not in {"queued", "running"}:
            raise HTTPException(409, "Jobul nu mai poate fi anulat.")
        job["cancel_requested"] = True
        process = job.get("process")
        if process and process.poll() is None:
            process.terminate()
    return {"status": "cancellation_requested"}


@app.get("/api/jobs/{job_id}/download/{kind}")
def download_job_file(job_id: str, kind: str) -> FileResponse:
    with LOCK:
        job = JOBS.get(job_id)
        if not job:
            raise HTTPException(404, "Jobul nu există.")
        if job.get("status") != "completed":
            raise HTTPException(409, "Fișierul nu este gata.")
        paths = {
            "epub": job.get("output_epub"),
            "glossary": job.get("glossary_path"),
            "report": job.get("report_path"),
            "markdown": job.get("markdown_zip"),
        }
        value = paths.get(kind)
    if not value:
        raise HTTPException(404, "Fișierul nu este disponibil pentru acest job.")
    path = Path(value)
    if not path.is_file():
        raise HTTPException(404, "Fișierul exportat nu a fost găsit.")
    media = {
        "epub": "application/epub+zip", "glossary": "application/json",
        "report": "text/markdown; charset=utf-8", "markdown": "application/zip",
    }[kind]
    return FileResponse(path, filename=path.name, media_type=media)


@app.get("/api/glossaries/{name}/download")
def download_glossary(name: str) -> FileResponse:
    path = GLOSSARY_DIR / Path(name).name
    if not path.is_file() or path.suffix.casefold() != ".json":
        raise HTTPException(404, "Glosarul nu există.")
    return FileResponse(path, filename=path.name, media_type="application/json")


@app.delete("/api/jobs/{job_id}")
def delete_job(job_id: str) -> dict[str, str]:
    with LOCK:
        job = JOBS.get(job_id)
        if not job:
            raise HTTPException(404, "Jobul nu există.")
        if job.get("status") in {"queued", "running"}:
            raise HTTPException(409, "Anulează jobul și așteaptă oprirea.")
        folder = Path(job.get("folder", ""))
        JOBS.pop(job_id, None)
    if folder.is_dir() and DATA_DIR in folder.parents:
        shutil.rmtree(folder, ignore_errors=True)
    return {"status": "deleted"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app:app", host=HOST, port=PORT, reload=False)
