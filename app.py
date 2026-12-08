from __future__ import annotations

import json
import os
import re
import shutil
import threading
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from docx import Document

from extractors import SUPPORTED_EXTENSIONS, extract_paragraphs
from translator import JobCancelled, list_local_models, translate_document

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

DATA_DIR = Path(os.getenv("DATA_DIR", str(ROOT / "data"))).expanduser()
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "100"))
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024
HOST = os.getenv("HOST", "127.0.0.1")
PORT = int(os.getenv("PORT", "8765"))

DATA_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="Translate Book", version="0.1.0")
app.mount("/static", StaticFiles(directory=str(ROOT / "static")), name="static")

JOBS: dict[str, dict[str, Any]] = {}
JOBS_LOCK = threading.RLock()


def _now() -> str:
    return datetime.now().astimezone().strftime("%H:%M:%S")


def _log(job_id: str, message: str) -> None:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is not None:
            job.setdefault("logs", []).append({"time": _now(), "message": str(message)})
            job["logs"] = job["logs"][-100:]


def _progress(job_id: str, phase: str, done: int, total: int, message: str) -> None:
    total = max(1, total)
    ratio = max(0.0, min(1.0, done / total))
    phase_ranges = {
        "Traducere": (0, 48),
        "Verificare": (48, 72),
        "Corectare": (72, 90),
    }
    start, end = phase_ranges.get(phase, (90, 98))
    percent = int(start + (end - start) * ratio)
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is not None:
            job.update({
                "phase": phase,
                "phase_done": done,
                "phase_total": total,
                "progress": max(job.get("progress", 0), min(percent, 98)),
                "message": message,
            })


def _cancelled(job_id: str) -> bool:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        return bool(job and job.get("cancel_requested"))


def _safe_stem(filename: str) -> str:
    stem = Path(filename).stem
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip("-._")
    return (stem or "document")[:70]


def _public_job(job: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "job_id", "filename", "status", "phase", "phase_done", "phase_total",
        "progress", "message", "logs", "error", "created_at", "completed_at",
        "issue_counts", "revisions_done", "chunks", "paragraph_count",
        "structure_warnings", "download_ready",
    )
    return {key: job.get(key) for key in keys if key in job}


def _run_job(
    job_id: str,
    source_path: str,
    original_filename: str,
    source_language: str,
    target_language: str,
    translator_model: str,
    reviewer_model: str,
    max_revisions: int,
) -> None:
    with JOBS_LOCK:
        if job_id not in JOBS:
            return
        JOBS[job_id].update({
            "status": "running",
            "phase": "Pregătire",
            "progress": 1,
            "message": "Citesc documentul...",
        })

    try:
        _log(job_id, f"Fișier primit: {original_filename}")
        paragraphs = extract_paragraphs(source_path)
        if len(paragraphs) > 50000:
            raise ValueError("Documentul are peste 50.000 de paragrafe. Împarte-l în volume mai mici.")
        _log(job_id, f"Extrase {len(paragraphs)} paragrafe. Încep traducerea locală.")

        result = translate_document(
            paragraphs,
            translator_model=translator_model,
            reviewer_model=reviewer_model,
            source_language=source_language,
            target_language=target_language,
            max_revisions=max_revisions,
            progress=lambda phase, done, total, message: _progress(job_id, phase, done, total, message),
            log=lambda message: _log(job_id, message),
            cancelled=lambda: _cancelled(job_id),
        )

        if _cancelled(job_id):
            raise JobCancelled("Job anulat de utilizator.")

        output_folder = Path(source_path).parent
        stem = _safe_stem(original_filename)
        docx_path = output_folder / f"{stem}-translated.docx"
        txt_path = output_folder / f"{stem}-translated.txt"
        report_path = output_folder / "review-report.json"

        translated_paragraphs = result["paragraphs"]
        text_output = "\n\n".join(translated_paragraphs).strip() + "\n"
        txt_path.write_text(text_output, encoding="utf-8")

        document = Document()
        for paragraph in translated_paragraphs:
            document.add_paragraph(paragraph)
        document.save(docx_path)

        report_path.write_text(
            json.dumps({
                "issue_counts": result["issue_counts"],
                "issues": result["issues"],
                "revisions_done": result["revisions_done"],
                "chunks": result["chunks"],
                "paragraph_count": result["paragraph_count"],
                "structure_warnings": result["structure_warnings"],
            }, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        issue_counts = result["issue_counts"]
        _log(
            job_id,
            "Proces terminat. Probleme rămase: "
            f"{issue_counts['high']} critice, {issue_counts['medium']} medii, {issue_counts['low']} minore."
        )
        with JOBS_LOCK:
            if job_id in JOBS:
                JOBS[job_id].update({
                    "status": "completed",
                    "phase": "Gata",
                    "progress": 100,
                    "message": "Traducerea a fost exportată.",
                    "completed_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                    "docx_path": str(docx_path),
                    "txt_path": str(txt_path),
                    "report_path": str(report_path),
                    "download_ready": True,
                    "issue_counts": issue_counts,
                    "revisions_done": result["revisions_done"],
                    "chunks": result["chunks"],
                    "paragraph_count": result["paragraph_count"],
                    "structure_warnings": result["structure_warnings"],
                    "issues": result["issues"],
                })
    except JobCancelled as exc:
        _log(job_id, str(exc))
        with JOBS_LOCK:
            if job_id in JOBS:
                JOBS[job_id].update({"status": "cancelled", "phase": "Anulat", "message": str(exc)})
    except Exception as exc:
        _log(job_id, f"Eroare: {exc}")
        with JOBS_LOCK:
            if job_id in JOBS:
                JOBS[job_id].update({
                    "status": "failed",
                    "phase": "Eroare",
                    "message": "Procesarea a eșuat.",
                    "error": str(exc),
                })


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    return HTMLResponse(html)


@app.get("/api/health")
def health() -> dict[str, Any]:
    models = list_local_models()
    return {
        "app": "Translate Book",
        "ollama_ok": models["ok"],
        "ollama_url": models["base_url"],
        "model_count": len(models["models"]),
        "error": models.get("error"),
    }


@app.get("/api/models")
def models() -> dict[str, Any]:
    return list_local_models()


@app.post("/api/jobs")
async def create_job(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    source_language: str = Form("English (en)"),
    target_language: str = Form("Romanian (ro)"),
    translator_model: str = Form("translategemma:27b"),
    reviewer_model: str = Form("muse-glimmer:30b-mlx"),
    max_revisions: int = Form(1),
    rights_confirmed: bool = Form(False),
) -> dict[str, str]:
    if not rights_confirmed:
        raise HTTPException(
            status_code=400,
            detail="Confirmă că ai dreptul să traduci documentul sau că acesta este în domeniul public.",
        )

    filename = Path(file.filename or "document").name
    extension = Path(filename).suffix.lower()
    if extension not in SUPPORTED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail="Format nesuportat. Folosește PDF, EPUB, DOCX, TXT sau MD.",
        )

    if not translator_model.strip() or not reviewer_model.strip():
        raise HTTPException(status_code=400, detail="Completează ambele modele Ollama.")

    if translator_model.strip() == reviewer_model.strip():
        raise HTTPException(
            status_code=400,
            detail="Alege modele diferite pentru traducere și verificare.",
        )

    if max_revisions not in (0, 1, 2):
        raise HTTPException(status_code=400, detail="Numărul de corectări trebuie să fie 0, 1 sau 2.")

    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if not content:
        raise HTTPException(status_code=400, detail="Fișierul este gol.")
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"Fișier prea mare. Limita configurată este {MAX_UPLOAD_MB} MB.",
        )

    job_id = uuid4().hex
    job_folder = DATA_DIR / job_id
    job_folder.mkdir(parents=True, exist_ok=False)
    source_path = job_folder / ("source" + extension)
    source_path.write_bytes(content)

    with JOBS_LOCK:
        JOBS[job_id] = {
            "job_id": job_id,
            "filename": filename,
            "status": "queued",
            "phase": "În coadă",
            "phase_done": 0,
            "phase_total": 1,
            "progress": 0,
            "message": "Job adăugat în coadă.",
            "logs": [{"time": _now(), "message": "Job creat."}],
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "cancel_requested": False,
            "download_ready": False,
            "folder": str(job_folder),
        }

    background_tasks.add_task(
        _run_job,
        job_id,
        str(source_path),
        filename,
        source_language.strip(),
        target_language.strip(),
        translator_model.strip(),
        reviewer_model.strip(),
        max_revisions,
    )
    return {"job_id": job_id}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict[str, Any]:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Jobul nu există.")
        response = _public_job(job)
        if job.get("status") == "completed":
            response["issues"] = job.get("issues", [])
        return response


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str) -> dict[str, str]:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Jobul nu există.")
        if job.get("status") not in {"queued", "running"}:
            raise HTTPException(status_code=409, detail="Jobul nu mai poate fi anulat.")
        job["cancel_requested"] = True
    return {"status": "cancellation_requested"}


@app.get("/api/jobs/{job_id}/download/{kind}")
def download_job_file(job_id: str, kind: str) -> FileResponse:
    if kind not in {"docx", "txt", "report"}:
        raise HTTPException(status_code=404, detail="Tip de fișier necunoscut.")
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Jobul nu există.")
        if job.get("status") != "completed":
            raise HTTPException(status_code=409, detail="Fișierul nu este încă pregătit.")
        path_key = {"docx": "docx_path", "txt": "txt_path", "report": "report_path"}[kind]
        path = Path(job[path_key])
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Fișierul exportat nu a fost găsit.")
    media = {
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "txt": "text/plain; charset=utf-8",
        "report": "application/json",
    }[kind]
    return FileResponse(path, filename=path.name, media_type=media)


@app.delete("/api/jobs/{job_id}")
def delete_job(job_id: str) -> dict[str, str]:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Jobul nu există.")
        if job.get("status") in {"queued", "running"}:
            raise HTTPException(status_code=409, detail="Anulează jobul și așteaptă oprirea înainte de ștergere.")
        folder = Path(job.get("folder", ""))
        JOBS.pop(job_id, None)
    if folder.exists() and folder.is_dir() and DATA_DIR in folder.parents:
        shutil.rmtree(folder, ignore_errors=True)
    return {"status": "deleted"}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host=HOST, port=PORT, reload=False)
