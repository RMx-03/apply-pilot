"""Document discovery and text extraction pipeline for inputs/ (PDF, DOCX, MD, TXT)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from kb import KB_ROOT, SYNC_STATE_PATH

SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".md", ".txt", ".markdown"}

INPUT_CATEGORIES = {
    "resumes": "resume",
    "project-documents": "project_document",
    "progress-reports": "progress_report",
    "supporting-documents": "supporting_document",
}


@dataclass
class ExtractedDocument:
    doc_id: str
    relative_path: str
    category: str
    file_type: str
    sha256: str
    size_bytes: int
    page_count: int
    ocr_used: bool
    extracted_at: str
    text: str
    extraction_notes: list[str]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _extract_pdf(path: Path) -> tuple[str, int, bool, list[str]]:
    notes: list[str] = []
    pages_text: list[str] = []
    page_count = 0
    ocr_used = False

    try:
        import pdfplumber

        with pdfplumber.open(str(path)) as pdf:
            page_count = len(pdf.pages)
            for idx, page in enumerate(pdf.pages, start=1):
                txt = (page.extract_text() or "").strip()
                pages_text.append(f"--- Page {idx} ---\n{txt}")
    except Exception as exc:
        notes.append(f"pdfplumber fallback ({exc})")
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        page_count = len(reader.pages)
        for idx, page in enumerate(reader.pages, start=1):
            txt = (page.extract_text() or "").strip()
            pages_text.append(f"--- Page {idx} ---\n{txt}")

    combined = "\n\n".join(pages_text).strip()
    non_header_chars = sum(
        len(line.strip())
        for line in combined.splitlines()
        if not line.startswith("--- Page ")
    )
    if page_count > 0 and non_header_chars < page_count * 40:
        # Attempt optional OCR if pytesseract + pdf2image are installed
        try:
            import pytesseract  # type: ignore
            from pdf2image import convert_from_path  # type: ignore

            images = convert_from_path(str(path))
            ocr_pages = [
                f"--- Page {i} (OCR) ---\n{pytesseract.image_to_string(img).strip()}"
                for i, img in enumerate(images, start=1)
            ]
            combined = "\n\n".join(ocr_pages).strip()
            ocr_used = True
            notes.append("Scanned PDF detected; extracted via pytesseract OCR.")
        except Exception:
            notes.append(
                "Low text density detected (possible scanned PDF); OCR optional dependencies not installed."
            )

    return combined, page_count, ocr_used, notes


def _extract_docx(path: Path) -> tuple[str, int, bool, list[str]]:
    import docx

    document = docx.Document(str(path))
    parts: list[str] = []
    for para in document.paragraphs:
        if para.text.strip():
            parts.append(para.text.strip())
    for table in document.tables:
        for row in table.rows:
            cells = [c.text.strip().replace("\n", " ") for c in row.cells]
            if any(cells):
                parts.append(" | ".join(cells))
    return "\n".join(parts), 1, False, []


def _extract_text(path: Path) -> tuple[str, int, bool, list[str]]:
    text = path.read_text(encoding="utf-8", errors="replace")
    return text, 1, False, []


def extract_document(path: Path, kb_root: Path = KB_ROOT) -> ExtractedDocument:
    rel = path.resolve().relative_to(kb_root.resolve()).as_posix()
    parts = Path(rel).parts
    category = "supporting_document"
    if len(parts) >= 2 and parts[0] == "inputs":
        category = INPUT_CATEGORIES.get(parts[1], "supporting_document")

    ext = path.suffix.lower()
    if ext == ".pdf":
        text, pages, ocr_used, notes = _extract_pdf(path)
    elif ext == ".docx":
        text, pages, ocr_used, notes = _extract_docx(path)
    else:
        text, pages, ocr_used, notes = _extract_text(path)

    digest = sha256_file(path)
    doc_id = f"doc-{hashlib.sha1(rel.encode('utf-8')).hexdigest()[:10]}"
    return ExtractedDocument(
        doc_id=doc_id,
        relative_path=rel,
        category=category,
        file_type=ext.lstrip("."),
        sha256=digest,
        size_bytes=path.stat().st_size,
        page_count=pages,
        ocr_used=ocr_used,
        extracted_at=datetime.now(timezone.utc).isoformat(),
        text=text,
        extraction_notes=notes,
    )


def load_sync_state(state_path: Path = SYNC_STATE_PATH) -> dict[str, Any]:
    if state_path.exists():
        return json.loads(state_path.read_text(encoding="utf-8"))
    return {"documents": {}, "github_repos": {}, "history": []}


def save_sync_state(state: dict[str, Any], state_path: Path = SYNC_STATE_PATH) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")


def sync_inputs(
    kb_root: Path = KB_ROOT,
    state_path: Path | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Incrementally scan inputs/ and extract only new or modified documents."""
    state_file = state_path or (kb_root / "index" / "sync_state.json")
    state = load_sync_state(state_file)
    prev_docs: dict[str, Any] = state.setdefault("documents", {})
    inputs_dir = kb_root / "inputs"

    discovered: dict[str, Path] = {}
    if inputs_dir.exists():
        for p in sorted(inputs_dir.rglob("*")):
            if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS:
                if p.name.lower() == "readme.md":
                    continue
                rel = p.resolve().relative_to(kb_root.resolve()).as_posix()
                discovered[rel] = p

    added, modified, unchanged, removed = [], [], [], []
    extracted_dir = kb_root / "index" / "extracted_docs"
    extracted_dir.mkdir(parents=True, exist_ok=True)

    for rel, path in discovered.items():
        digest = sha256_file(path)
        prev = prev_docs.get(rel)
        if not force and prev and prev.get("sha256") == digest:
            unchanged.append(rel)
            continue

        doc = extract_document(path, kb_root=kb_root)
        out_json = extracted_dir / f"{doc.doc_id}.json"
        out_json.write_text(json.dumps(asdict(doc), indent=2), encoding="utf-8")

        record = {
            "doc_id": doc.doc_id,
            "sha256": doc.sha256,
            "category": doc.category,
            "file_type": doc.file_type,
            "page_count": doc.page_count,
            "size_bytes": doc.size_bytes,
            "extracted_at": doc.extracted_at,
            "extracted_file": out_json.relative_to(kb_root).as_posix(),
            "previous_hashes": (
                (prev.get("previous_hashes", []) + [prev["sha256"]])
                if prev and prev.get("sha256") != digest
                else (prev.get("previous_hashes", []) if prev else [])
            ),
        }
        prev_docs[rel] = record
        if prev is None:
            added.append(rel)
        else:
            modified.append(rel)

    for rel in list(prev_docs.keys()):
        if rel not in discovered:
            removed.append(rel)
            prev_docs[rel]["status"] = "removed_from_inputs"

    summary = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "added": added,
        "modified": modified,
        "unchanged": unchanged,
        "removed": removed,
    }
    state.setdefault("history", []).append({"type": "sync_inputs", **summary})
    save_sync_state(state, state_file)
    return summary
