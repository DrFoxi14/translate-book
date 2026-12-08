from __future__ import annotations

import json
import os
import re
from typing import Callable, Any

import httpx
from dotenv import load_dotenv

load_dotenv()

OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
CHUNK_CHARS = int(os.getenv("CHUNK_CHARS", "3600"))
OLLAMA_NUM_CTX = int(os.getenv("OLLAMA_NUM_CTX", "16384"))

ProgressCallback = Callable[[str, int, int, str], None]
LogCallback = Callable[[str], None]
CancelCheck = Callable[[], bool]

MARKER_RE = re.compile(r"\[\[P(\d{5})\]\]")


class JobCancelled(Exception):
    pass


def list_local_models() -> dict[str, Any]:
    try:
        response = httpx.get(f"{OLLAMA_BASE_URL}/api/tags", timeout=8.0)
        response.raise_for_status()
        raw_models = response.json().get("models", [])
        models = sorted(
            {str(item.get("name") or item.get("model") or "").strip()
             for item in raw_models if item.get("name") or item.get("model")},
            key=str.casefold,
        )
        return {"ok": True, "models": models, "base_url": OLLAMA_BASE_URL}
    except Exception as exc:
        return {
            "ok": False,
            "models": [],
            "base_url": OLLAMA_BASE_URL,
            "error": f"Nu pot contacta Ollama la {OLLAMA_BASE_URL}: {exc}",
        }


def _chat(model: str, prompt: str, *, keep_alive: str = "10m", json_mode: bool = False) -> str:
    model = (model or "").strip()
    if not model:
        raise RuntimeError("Numele modelului Ollama este gol.")

    payload: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "keep_alive": keep_alive,
        "options": {
            "temperature": 0.1,
            "num_ctx": OLLAMA_NUM_CTX,
        },
    }
    if json_mode:
        payload["format"] = "json"

    try:
        response = httpx.post(
            f"{OLLAMA_BASE_URL}/api/chat",
            json=payload,
            timeout=httpx.Timeout(900.0, connect=15.0),
        )
        if json_mode and response.status_code >= 400:
            # Some model/runtime combinations do not accept JSON mode. Retry
            # without the constraint; the parser below still validates output.
            payload.pop("format", None)
            response = httpx.post(
                f"{OLLAMA_BASE_URL}/api/chat",
                json=payload,
                timeout=httpx.Timeout(900.0, connect=15.0),
            )
        response.raise_for_status()
        data = response.json()
        content = data.get("message", {}).get("content", "")
        if not isinstance(content, str) or not content.strip():
            raise RuntimeError(f"Modelul {model} a întors un răspuns gol.")
        return content.strip()
    except httpx.ConnectError as exc:
        raise RuntimeError(
            f"Ollama nu răspunde la {OLLAMA_BASE_URL}. Pornește aplicația Ollama și încearcă din nou."
        ) from exc
    except httpx.TimeoutException as exc:
        raise RuntimeError(f"Modelul {model} a depășit timpul de așteptare.") from exc
    except httpx.HTTPStatusError as exc:
        detail = exc.response.text[:700]
        raise RuntimeError(f"Ollama a respins cererea pentru {model}: {detail}") from exc
    except (ValueError, KeyError) as exc:
        raise RuntimeError(f"Răspuns Ollama invalid pentru modelul {model}.") from exc


def _unload(model: str, log: LogCallback) -> None:
    if not model:
        return
    try:
        httpx.post(
            f"{OLLAMA_BASE_URL}/api/generate",
            json={"model": model, "prompt": "", "stream": False, "keep_alive": 0},
            timeout=30.0,
        )
        log(f"Memoria modelului {model} a fost eliberată (cerere trimisă către Ollama).")
    except Exception as exc:
        log(f"Notă: nu am putut confirma eliberarea memoriei pentru {model}: {exc}")


def _language(label: str, fallback_code: str) -> tuple[str, str]:
    value = (label or "").strip()
    match = re.search(r"\(([A-Za-z][A-Za-z0-9-]*)\)\s*$", value)
    if match:
        return value[:match.start()].strip() or value, match.group(1).lower()

    known = {
        "english": ("English", "en"),
        "romanian": ("Romanian", "ro"),
        "română": ("Romanian", "ro"),
        "german": ("German", "de"),
        "deutsch": ("German", "de"),
        "french": ("French", "fr"),
        "français": ("French", "fr"),
        "spanish": ("Spanish", "es"),
        "italian": ("Italian", "it"),
    }
    found = known.get(value.casefold())
    if found:
        return found
    return value or fallback_code, fallback_code


def _make_chunks(paragraphs: list[str]) -> list[list[tuple[int, str]]]:
    chunks: list[list[tuple[int, str]]] = []
    current: list[tuple[int, str]] = []
    current_size = 0

    for index, paragraph in enumerate(paragraphs):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        extra = len(paragraph) + 32
        if current and current_size + extra > max(800, CHUNK_CHARS):
            chunks.append(current)
            current = []
            current_size = 0
        current.append((index, paragraph))
        current_size += extra

    if current:
        chunks.append(current)
    return chunks


def _marked(items: list[tuple[int, str]], values: dict[int, str] | None = None) -> str:
    blocks: list[str] = []
    for index, original in items:
        content = values.get(index, original) if values is not None else original
        blocks.append(f"[[P{index + 1:05d}]]\n{content}")
    return "\n\n".join(blocks)


def _parse_marked(text: str, expected_indexes: list[int]) -> dict[int, str] | None:
    matches = list(MARKER_RE.finditer(text))
    expected = [index + 1 for index in expected_indexes]
    found = [int(match.group(1)) for match in matches]

    if found == expected and matches:
        result: dict[int, str] = {}
        for position, match in enumerate(matches):
            end = matches[position + 1].start() if position + 1 < len(matches) else len(text)
            result[expected_indexes[position]] = text[match.end():end].strip()
        if all(result.get(index) for index in expected_indexes):
            return result

    # Fallback for models that preserve blank-line paragraph boundaries but
    # omit the explicit markers.
    clean = MARKER_RE.sub("", text).strip()
    pieces = [piece.strip() for piece in re.split(r"\n\s*\n", clean) if piece.strip()]
    if len(pieces) == len(expected_indexes):
        return dict(zip(expected_indexes, pieces))
    if len(expected_indexes) == 1 and clean:
        return {expected_indexes[0]: clean}
    return None


def _extract_json(text: str) -> dict[str, Any] | None:
    candidate = text.strip()
    try:
        parsed = json.loads(candidate)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        pass

    start = candidate.find("{")
    end = candidate.rfind("}")
    if start >= 0 and end > start:
        try:
            parsed = json.loads(candidate[start:end + 1])
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            return None
    return None


def _translation_prompt(
    source_name: str,
    source_code: str,
    target_name: str,
    target_code: str,
    marked_source: str,
    prior_context: str,
) -> str:
    context_block = ""
    if prior_context.strip():
        context_block = (
            "CONTINUITY CONTEXT (already translated; use only for names, voice, and continuity; "
            "do not translate it again):\n" + prior_context[-1200:] + "\n\n"
        )

    return (
        f"You are a professional {source_name} ({source_code}) to {target_name} ({target_code}) "
        f"literary translator. Convey the complete meaning, nuance, tone, and narrative voice of "
        f"the source while writing fluent, natural {target_name}. Avoid word-for-word calques when "
        f"a natural literary expression exists. Do not invent details, omit content, summarize, or "
        f"add explanations. Preserve paragraph boundaries and copy every marker such as [[P00001]] "
        f"exactly, in the same order. Return only the translation.\n\n"
        f"{context_block}"
        f"Please translate the following {source_name} text into {target_name}:\n\n"
        f"{marked_source}"
    )


def _review_prompt(source_name: str, target_name: str, source: str, translation: str) -> str:
    return (
        "You are a careful bilingual literary editor. Compare the source and its translation. "
        "Review meaning, omissions, additions, idioms, grammar, punctuation, natural phrasing, "
        "dialogue, and consistency. Do not demand changes merely because you prefer another "
        "equally valid stylistic choice. Flag only concrete problems. Suggestions must preserve "
        "the author's meaning and narrative voice.\n\n"
        f"Source language: {source_name}\nTarget language: {target_name}\n\n"
        "SOURCE:\n"
        f"{source}\n\n"
        "TRANSLATION:\n"
        f"{translation}\n\n"
        "Return a JSON object only, with this exact top-level shape:\n"
        '{"issues":[{"paragraph":1,"severity":"high|medium|low","category":"meaning|omission|grammar|idiom|style|terminology|punctuation","reason":"brief explanation in Romanian","suggestion":"a better complete wording for the affected paragraph in the target language"}]}\n'
        "The paragraph number is the one-based paragraph number in this chunk, identified by its marker. "
        "Include at most 6 issues. If there are no concrete problems, return {\"issues\":[]}."
    )


def _correction_prompt(
    source_name: str,
    target_name: str,
    source: str,
    translation: str,
    issues: list[dict[str, Any]],
) -> str:
    findings = json.dumps(issues, ensure_ascii=False, indent=2)
    return (
        f"You are revising a {target_name} literary translation from {source_name}. "
        "The source text is authoritative. Make the smallest changes needed to fix the editor's "
        "specific findings. Do not rewrite paragraphs that are already good, do not summarize, "
        "and do not add or remove story details. Preserve every paragraph marker exactly and in "
        "the same order. Return only the complete revised translation.\n\n"
        f"SOURCE:\n{source}\n\n"
        f"CURRENT TRANSLATION:\n{translation}\n\n"
        f"EDITOR FINDINGS:\n{findings}\n\n"
        "Return the entire revised translation, not a list of edits."
    )


def translate_document(
    paragraphs: list[str],
    *,
    translator_model: str,
    reviewer_model: str,
    source_language: str = "English (en)",
    target_language: str = "Romanian (ro)",
    max_revisions: int = 1,
    progress: ProgressCallback | None = None,
    log: LogCallback | None = None,
    cancelled: CancelCheck | None = None,
) -> dict[str, Any]:
    progress = progress or (lambda phase, done, total, message: None)
    log = log or (lambda message: None)
    cancelled = cancelled or (lambda: False)

    source_name, source_code = _language(source_language, "en")
    target_name, target_code = _language(target_language, "ro")
    chunks = _make_chunks(paragraphs)
    if not chunks:
        raise ValueError("Documentul nu conține paragrafe care pot fi traduse.")

    work: list[dict[str, Any]] = [
        {"items": chunk, "current": "", "translations": {}, "issues": []}
        for chunk in chunks
    ]

    log(f"Document împărțit în {len(chunks)} fragmente și {len(paragraphs)} paragrafe.")
    log(f"Traducător: {translator_model}. Verificator: {reviewer_model}.")

    # Stage 1: translate all chunks. Keep only the translator loaded during this stage.
    for number, item in enumerate(work, start=1):
        if cancelled():
            raise JobCancelled("Job anulat de utilizator.")
        source_marked = _marked(item["items"])
        previous = ""
        if number > 1:
            previous = " ".join(
                work[number - 2]["translations"].get(index, "")
                for index, _ in work[number - 2]["items"]
            )[-1200:]

        prompt = _translation_prompt(
            source_name, source_code, target_name, target_code, source_marked, previous
        )
        output = _chat(translator_model, prompt, keep_alive="10m")
        indexes = [index for index, _ in item["items"]]
        parsed = _parse_marked(output, indexes)
        if parsed is None:
            log(
                f"Atenție: TranslateGemma nu a păstrat structura paragrafelor în fragmentul {number}. "
                "Textul integral a fost păstrat, dar unele paragrafe pot necesita verificare."
            )
            item["current"] = output
            item["translations"] = {indexes[0]: output}
        else:
            item["current"] = output
            item["translations"] = parsed

        progress("Traducere", number, len(work), f"Tradus fragmentul {number} din {len(work)}.")
    _unload(translator_model, log)

    # Stage 2: audit and, where useful, a bounded correction loop.
    final_issues: list[dict[str, Any]] = []
    revisions_done = 0

    for audit_round in range(max_revisions + 1):
        all_issues: list[dict[str, Any]] = []
        log(f"Verificare literară: turul {audit_round + 1}.")
        for number, item in enumerate(work, start=1):
            if cancelled():
                raise JobCancelled("Job anulat de utilizator.")
            source_marked = _marked(item["items"])
            prompt = _review_prompt(source_name, target_name, source_marked, item["current"])
            review_text = _chat(reviewer_model, prompt, keep_alive="10m", json_mode=True)
            data = _extract_json(review_text)
            if data is None or not isinstance(data.get("issues", []), list):
                item["issues"] = []
                log(f"Atenție: răspunsul auditorului din fragmentul {number} nu a putut fi citit ca JSON.")
            else:
                local_issues: list[dict[str, Any]] = []
                for raw_issue in data.get("issues", [])[:6]:
                    if not isinstance(raw_issue, dict):
                        continue
                    paragraph_number = raw_issue.get("paragraph", 1)
                    try:
                        paragraph_number = int(paragraph_number)
                    except (TypeError, ValueError):
                        paragraph_number = 1
                    if paragraph_number < 1 or paragraph_number > len(item["items"]):
                        continue
                    paragraph_id = item["items"][paragraph_number - 1][0]
                    issue = {
                        "paragraph": paragraph_id + 1,
                        "severity": str(raw_issue.get("severity", "medium")).lower(),
                        "category": str(raw_issue.get("category", "style")),
                        "reason": str(raw_issue.get("reason", ""))[:700],
                        "suggestion": str(raw_issue.get("suggestion", ""))[:1600],
                        "chunk": number,
                    }
                    if issue["severity"] not in {"high", "medium", "low"}:
                        issue["severity"] = "medium"
                    local_issues.append(issue)
                    all_issues.append(issue)
                item["issues"] = local_issues

            progress("Verificare", number, len(work), f"Verificat fragmentul {number} din {len(work)}.")
        _unload(reviewer_model, log)

        # Only medium/high-severity findings are auto-corrected. Low-severity
        # stylistic alternatives remain visible for human judgment.
        correctable = [
            (number, item) for number, item in enumerate(work, start=1)
            if any(issue["severity"] in {"high", "medium"} for issue in item["issues"])
        ]
        if not correctable or audit_round >= max_revisions:
            final_issues = all_issues
            break

        revisions_done += 1
        log(f"Corectare automată: {len(correctable)} fragmente au probleme de severitate medie/mare.")
        for number, item in correctable:
            if cancelled():
                raise JobCancelled("Job anulat de utilizator.")
            source_marked = _marked(item["items"])
            prompt = _correction_prompt(
                source_name, target_name, source_marked, item["current"], item["issues"]
            )
            output = _chat(translator_model, prompt, keep_alive="10m")
            indexes = [index for index, _ in item["items"]]
            parsed = _parse_marked(output, indexes)
            item["current"] = output
            if parsed is not None:
                item["translations"] = parsed
            else:
                log(
                    f"Atenție: structura nu a putut fi reconstruită după corectarea fragmentului {number}; "
                    "rezultatul integral rămâne disponibil pentru verificare."
                )
                item["translations"] = {indexes[0]: output}
            progress("Corectare", number, len(correctable), f"Corectat fragmentul {number}.")
        _unload(translator_model, log)

    final_paragraphs = list(paragraphs)
    structure_warnings = 0
    for item in work:
        for index, _original in item["items"]:
            translated = item["translations"].get(index)
            if translated:
                final_paragraphs[index] = translated.strip()
            elif len(item["items"]) > 1 and item["current"]:
                # Preserve the source rather than silently dropping a paragraph
                # when a model fails to return usable paragraph boundaries.
                structure_warnings += 1

    remaining_high = sum(1 for issue in final_issues if issue["severity"] == "high")
    remaining_medium = sum(1 for issue in final_issues if issue["severity"] == "medium")
    remaining_low = sum(1 for issue in final_issues if issue["severity"] == "low")

    return {
        "paragraphs": final_paragraphs,
        "issues": final_issues,
        "revisions_done": revisions_done,
        "chunks": len(chunks),
        "paragraph_count": len(paragraphs),
        "structure_warnings": structure_warnings,
        "issue_counts": {
            "high": remaining_high,
            "medium": remaining_medium,
            "low": remaining_low,
        },
    }
