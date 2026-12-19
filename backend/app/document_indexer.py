from __future__ import annotations

import hashlib
import json
import os
import re
from copy import deepcopy
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from time import monotonic
from typing import Awaitable, Callable

from pypdf import PdfReader

from app.material_metadata import effective_course, effective_course_id
from app.vector_store import delete_document as delete_chroma_document
from app.vector_store import replace_document, status as chroma_status

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
UPLOAD_DIR = Path(__file__).resolve().parents[1] / "uploads"
DEFAULT_INDEX_PATH = DATA_DIR / "rag_index.json"
LEGACY_INDEX_PATH = DATA_DIR / "calculus_chunks.json"
INDEX_PATH = Path(os.getenv("RAG_INDEX_PATH", str(DEFAULT_INDEX_PATH)))
_catalog_lock = Lock()
_catalog_cache = None

Embedder = Callable[[list[str]], Awaitable[list[list[float]]]]


def normalize_text(text: str) -> str:
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def chunk_text(text: str, max_words: int = 180, overlap_words: int = 40) -> list[str]:
    words = text.split()
    if not words:
        return []

    chunks: list[str] = []
    start = 0
    step = max(1, max_words - overlap_words)
    while start < len(words):
        chunk = " ".join(words[start : start + max_words]).strip()
        if len(chunk) > 40:
            chunks.append(chunk)
        start += step
    return chunks


def parse_keywords(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [item.strip().lower() for item in raw.split(",") if item.strip()]


def should_keep_page(text: str, keywords: list[str]) -> bool:
    if not keywords:
        return True
    lower = text.lower()
    return any(keyword in lower for keyword in keywords)


def make_document_id(title: str, file_name: str) -> str:
    digest = hashlib.sha1(f"{title}:{file_name}".encode("utf-8")).hexdigest()[:10]
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", Path(file_name).stem).strip("-").lower()[:40]
    return f"doc-{slug or 'document'}-{digest}"


async def embed_chunks_in_batches(chunks: list[dict], embedder: Embedder) -> list[str]:
    errors: list[str] = []
    batch_size = max(1, int(os.getenv("UPLOAD_EMBED_BATCH_SIZE", os.getenv("OLLAMA_EMBED_BATCH_SIZE", "4"))))
    for start in range(0, len(chunks), batch_size):
        batch = chunks[start : start + batch_size]
        try:
            embeddings = await embedder([chunk["content"] for chunk in batch])
            if len(embeddings) != len(batch):
                raise RuntimeError("Embedding count does not match chunk count")
            for chunk, embedding in zip(batch, embeddings):
                chunk["embedding"] = embedding
        except Exception as exc:
            errors.append(f"batch {start + 1}-{start + len(batch)}: {exc}")
            continue
    return errors


def empty_index() -> dict:
    return {"version": 2, "embeddingModel": None, "chunks": []}


def _normalize_legacy_chunks(raw_chunks: list[dict]) -> dict:
    chunks = []
    for raw in raw_chunks:
        chunks.append(
            {
                "chunkId": str(raw.get("chunkId", "")),
                "documentId": str(raw.get("documentId", "legacy-calculus")),
                "title": str(raw.get("title", "Course Document")),
                "sourcePath": str(raw.get("sourcePath", "")),
                "page": int(raw.get("page", 0)),
                "content": str(raw.get("content", "")),
                "embedding": raw.get("embedding"),
            }
        )
    return {"version": 2, "embeddingModel": None, "chunks": chunks}


def load_index() -> dict:
    if INDEX_PATH.exists():
        raw = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return _normalize_legacy_chunks(raw)
        raw.setdefault("version", 2)
        raw.setdefault("embeddingModel", None)
        raw.setdefault("chunks", [])
        return raw

    if LEGACY_INDEX_PATH.exists():
        raw = json.loads(LEGACY_INDEX_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return _normalize_legacy_chunks(raw)

    return empty_index()


def save_index(index: dict) -> None:
    INDEX_PATH.parent.mkdir(parents=True, exist_ok=True)
    # Readers in another request or process must see a complete JSON snapshot.
    with NamedTemporaryFile(dir=INDEX_PATH.parent, delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        tmp_path.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp_path.replace(INDEX_PATH)
    finally:
        tmp_path.unlink(missing_ok=True)


def extract_pages(file_path: Path) -> tuple[list[dict], list[dict]]:
    suffix = file_path.suffix.lower()
    if suffix == ".pdf":
        return extract_pdf_pages(file_path)
    if suffix in {".txt", ".md"}:
        text = normalize_text(file_path.read_text(encoding="utf-8", errors="ignore"))
        return ([{"page": 1, "text": text}] if text else []), []
    raise ValueError(f"Unsupported document type: {suffix}. Supported: .pdf, .txt, .md")


def extract_pdf_pages(file_path: Path) -> tuple[list[dict], list[dict]]:
    reader = PdfReader(str(file_path))
    pages: list[dict] = []
    skipped: list[dict] = []

    for index, page in enumerate(reader.pages, start=1):
        try:
            text = normalize_text(page.extract_text() or "")
        except Exception as exc:
            skipped.append({"page": index, "error": str(exc)})
            continue
        if text:
            pages.append({"page": index, "text": text})

    return pages, skipped


def _summarize_documents(chunks: list[dict], chroma_documents: list[dict]) -> list[dict]:
    documents: dict[str, dict] = {
        doc["documentId"]: dict(doc) for doc in chroma_documents
    }
    chroma_document_ids = set(documents)

    for chunk in chunks:
        chunk_course = effective_course(chunk.get("title"), chunk.get("course"))
        document_id = chunk.get("documentId") or "unknown"
        if document_id in chroma_document_ids:
            continue
        doc = documents.setdefault(
            document_id,
            {
                "documentId": document_id,
                "course": chunk_course,
                "courseId": effective_course_id(
                    chunk.get("title"), chunk.get("course"), chunk.get("courseId")
                ),
                "title": chunk.get("title") or "Course Document",
                "sourcePath": chunk.get("sourcePath") or "",
                "chunks": 0,
                "embeddedChunks": 0,
                "pages": set(),
            },
        )
        doc["chunks"] += 1
        if chunk.get("embedding"):
            doc["embeddedChunks"] += 1
        if chunk.get("page"):
            doc["pages"].add(chunk.get("page"))

    result = []
    for doc in documents.values():
        pages = sorted(doc.pop("pages", []))
        if pages:
            doc["pageCount"] = len(pages)
            doc["firstPage"] = pages[0]
            doc["lastPage"] = pages[-1]
        result.append(doc)
    return sorted(result, key=lambda item: item["title"])


def _index_signature():
    for path in (INDEX_PATH, LEGACY_INDEX_PATH):
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue
        return path, stat.st_mtime_ns, stat.st_size, stat.st_ino
    return None


def _invalidate_catalog() -> None:
    global _catalog_cache
    with _catalog_lock:
        _catalog_cache = None


def rag_status(course: str | None = None) -> dict:
    global _catalog_cache
    # Share only material metadata, never embeddings or learner-specific responses.
    with _catalog_lock:
        signature = _index_signature()
        if _catalog_cache is None or _catalog_cache[0] != signature or monotonic() >= _catalog_cache[1]:
            index = load_index()
            chunks = index["chunks"]
            chroma = chroma_status()
            vectors = chroma["vectors"]
            embedded = sum(1 for chunk in chunks if chunk.get("embedding"))
            snapshot = {
                "indexPath": str(INDEX_PATH),
                "indexedChunks": vectors or len(chunks),
                "embeddedChunks": vectors or embedded,
                "embeddingModel": index.get("embeddingModel"),
                "retrievalMode": "chroma" if vectors else ("embedding-json" if embedded else "lexical-fallback"),
                "usingFallbackSources": not (vectors or chunks),
                "vectorStore": chroma,
                "documents": _summarize_documents(chunks, chroma["documents"]),
            }
            _catalog_cache = signature, monotonic() + 60, snapshot
        snapshot = _catalog_cache[2]
    result = deepcopy(snapshot)
    if course:
        result["documents"] = [doc for doc in result["documents"] if doc["course"] == course]
    return result


def list_documents(course: str | None = None) -> list[dict]:
    return rag_status(course)["documents"]


def delete_document(document_id: str, delete_file: bool = True) -> dict:
    index = load_index()
    chunks = index.get("chunks", [])
    removed_chunks = [chunk for chunk in chunks if chunk.get("documentId") == document_id]
    kept_chunks = [chunk for chunk in chunks if chunk.get("documentId") != document_id]

    index["chunks"] = kept_chunks
    save_index(index)

    try:
        vector_store = delete_chroma_document(document_id)
    finally:
        _invalidate_catalog()
    deleted_files: list[str] = []

    if delete_file:
        candidate_paths = {
            str(chunk.get("sourcePath") or "")
            for chunk in removed_chunks
            if chunk.get("sourcePath")
        }
        remaining_paths = {
            str(chunk.get("sourcePath") or "")
            for chunk in kept_chunks
            if chunk.get("sourcePath")
        }
        for raw_path in candidate_paths - remaining_paths:
            path = Path(raw_path)
            try:
                resolved = path.resolve()
                upload_root = UPLOAD_DIR.resolve()
                if resolved.exists() and upload_root in resolved.parents:
                    resolved.unlink()
                    deleted_files.append(str(resolved))
            except OSError:
                pass

    return {
        "documentId": document_id,
        "deletedChunks": len(removed_chunks),
        "deletedFiles": deleted_files,
        "vectorStore": vector_store,
    }


async def index_document_file(
    file_path: Path,
    title: str | None = None,
    keywords: list[str] | None = None,
    embedder: Embedder | None = None,
    embedding_model: str | None = None,
    replace_existing_document: bool = True,
    course: str | None = None,
    course_id: str | None = None,
) -> dict:
    title = title or file_path.stem
    keywords = keywords or []
    document_id = make_document_id(title, file_path.name)

    pages, skipped_pages = extract_pages(file_path)
    kept_pages = [page for page in pages if should_keep_page(page["text"], keywords)]

    if not pages:
        raise ValueError(
            "No readable text was found in this file. If this is a scanned PDF, OCR is required before upload."
        )
    if not kept_pages:
        raise ValueError(
            "No pages matched the provided keywords. Remove the keywords or use broader terms from the document."
        )

    chunks: list[dict] = []
    for page in kept_pages:
        for chunk_index, content in enumerate(chunk_text(page["text"]), start=1):
            chunks.append(
                {
                    "chunkId": f"{document_id}-p{page['page']}-c{chunk_index}",
                    "documentId": document_id,
                    "course": course or "",
                    "courseId": course_id or "",
                    "title": title,
                    "sourcePath": str(file_path),
                    "page": page["page"],
                    "content": content,
                    "embedding": None,
                }
            )

    if not chunks:
        raise ValueError("No text chunks were generated from the selected pages.")

    embedding_error = None
    if chunks and embedder is not None:
        errors = await embed_chunks_in_batches(chunks, embedder)
        if errors:
            embedded_count = sum(1 for chunk in chunks if chunk.get("embedding"))
            embedding_error = (
                f"{embedded_count}/{len(chunks)} chunks embedded. "
                f"{len(errors)} embedding batches failed. First error: {errors[0]}"
            )

    index = load_index()
    if replace_existing_document:
        index["chunks"] = [chunk for chunk in index.get("chunks", []) if chunk.get("documentId") != document_id]
    index.setdefault("chunks", []).extend(chunks)
    if embedding_model:
        index["embeddingModel"] = embedding_model
    save_index(index)

    vector_store = None
    if chunks and any(chunk.get("embedding") for chunk in chunks):
        try:
            vector_store = replace_document(document_id, chunks, embedding_model)
        finally:
            _invalidate_catalog()

    return {
        "documentId": document_id,
        "course": course or "",
        "courseId": course_id or "",
        "title": title,
        "sourcePath": str(file_path),
        "pagesScanned": len(pages),
        "pagesKept": len(kept_pages),
        "pagesSkipped": len(skipped_pages),
        "chunksWritten": len(chunks),
        "embeddedChunks": sum(1 for chunk in chunks if chunk.get("embedding")),
        "embeddingModel": embedding_model,
        "embeddingError": embedding_error,
        "skippedPages": skipped_pages[:10],
        "indexPath": str(INDEX_PATH),
        "vectorStore": vector_store or chroma_status(),
    }
