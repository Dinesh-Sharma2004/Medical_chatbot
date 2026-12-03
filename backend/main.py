# main.py — Docker-Ready FastAPI Backend (Groq + FAISS RAG)

import os
from pathlib import Path
from pydantic import BaseModel, Field
from . import library, auth_core, providers
import uuid
import json
import logging
import asyncio
import threading
import re
import queue
import time
from time import perf_counter
from typing import Dict, Any, List, Optional

from fastapi import FastAPI, UploadFile, File, HTTPException, Form, Request, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse, Response
from dotenv import load_dotenv

try:
    from .telemetry import (
        CONTENT_TYPE_LATEST,
        INFLIGHT_REQUESTS,
        REQUEST_COUNT,
        REQUEST_LATENCY,
        generate_latest,
    )
except ImportError:
    from telemetry import (
        CONTENT_TYPE_LATEST,
        INFLIGHT_REQUESTS,
        REQUEST_COUNT,
        REQUEST_LATENCY,
        generate_latest,
    )

try:
    from . import rag_chain as rc
    from . import job_store
    from .auth_core import init_auth_db, require_user, router as auth_router
    from .queueing import INGEST_QUEUE_REQUIRED, enqueue_ingest, queue_status
except ImportError:
    import rag_chain as rc
    import job_store
    from auth_core import init_auth_db, require_user, router as auth_router
    from queueing import INGEST_QUEUE_REQUIRED, enqueue_ingest, queue_status


load_dotenv(override=False)
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s"
)

logging.getLogger("httpx").setLevel(logging.WARNING)

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BACKEND_DIR, "data")
os.makedirs(DATA_DIR, exist_ok=True)
ASK_TIMEOUT_SECONDS = max(30.0, float(os.getenv("ASK_TIMEOUT_SECONDS", "90")))

DEFAULT_FRONTEND_DIST = os.path.normpath(
    os.path.join(BACKEND_DIR, "..", "frontend", "dist")
)
FRONTEND_DIST = os.getenv("FRONTEND_DIST", DEFAULT_FRONTEND_DIST)

app = FastAPI(title="MediBot Backend (Groq RAG)", version="4.0.0")
init_auth_db()
app.include_router(auth_router)


@app.get("/_frontend_info", include_in_schema=False)
def frontend_info():
    return {"frontend_dist": FRONTEND_DIST, "exists": os.path.isdir(FRONTEND_DIST)}


# ======================================================
# CORS
# ======================================================
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        v.strip()
        for v in os.getenv(
            "CORS_ORIGINS", "http://localhost:8080,http://localhost:5173"
        ).split(",")
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def metrics_middleware(request: Request, call_next):
    if request.url.path == "/metrics":
        return await call_next(request)

    INFLIGHT_REQUESTS.inc()
    started = perf_counter()
    response = None
    try:
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response
    finally:
        route = request.scope.get("route")
        path = getattr(route, "path", "unmatched")
        status = getattr(response, "status_code", 500)
        REQUEST_COUNT.labels(request.method, path, str(status)).inc()
        REQUEST_LATENCY.labels(request.method, path).observe(perf_counter() - started)
        INFLIGHT_REQUESTS.dec()


# ======================================================
# UPLOAD JOB STATE
# ======================================================
CHUNK_BYTES = 1024 * 1024


# ======================================================
# HEALTH
# ======================================================
@app.get("/api/live")
def live():
    return {"alive": True}


@app.get("/api/health")
def health():
    st = rc.status()
    queue_info = queue_status()
    try:
        auth_core._one("SELECT 1 AS healthy")
        db_ready = True
    except Exception:
        logging.exception("Database health check failed")
        db_ready = False
    from importlib.util import find_spec
    rerank_ready = not rc.CROSS_ENCODER_ENABLED or find_spec("sentence_transformers") is not None
    ready = rerank_ready and db_ready and (not INGEST_QUEUE_REQUIRED or queue_info["ready"])
    return {
        "status": "ok" if ready else "degraded",
        "database_ready": db_ready,
        "embedding_model_loaded": st["embeddings"],
        "reranking_dependency": "available" if rerank_ready else "Install backend/requirements-rerank.txt",
        "vector_ready": bool(st.get("vectorstore")),
        "llm_ready": any(
            m["availability"] == "configured" for m in providers.catalogue()
        ),
        "queue_ready": queue_info["ready"],
        "detail": {**st, "queue": queue_info},
    }


@app.get("/api/ready")
def readiness():
    info = health()
    return JSONResponse(info, status_code=200 if info["status"] == "ok" else 503)


@app.get("/metrics", include_in_schema=False)
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


# ======================================================
# UPLOAD → INGEST
# ======================================================
def _safe_filename(filename: str) -> str:
    name = os.path.basename(filename or "uploaded.pdf").replace("\x00", "")
    return re.sub(r"[^A-Za-z0-9._() -]+", "_", name).strip() or "uploaded.pdf"


async def _save_upload_file(file: UploadFile, dest: str) -> int:
    size = 0
    with open(dest, "xb") as out:
        while chunk := await file.read(CHUNK_BYTES):
            if size == 0 and b"%PDF-" not in chunk[:1024]:
                raise HTTPException(400, "Missing PDF signature")
            size += len(chunk)
            if size > library.limits()["file"]:
                raise HTTPException(413, "PDF exceeds file size limit")
            out.write(chunk)
    if not size:
        raise HTTPException(400, "Empty PDF")
    return size


def _dispatch_ingest_job(job_id, paths):
    if enqueue_ingest(job_id, paths):
        return
    if INGEST_QUEUE_REQUIRED:
        raise HTTPException(503, "Ingestion queue unavailable")
    from .ingest_worker import run_ingest_job

    threading.Thread(target=run_ingest_job, args=(job_id, paths), daemon=True).start()


def public_job(job):
    result = {k: v for k, v in job.items() if k not in {"files", "owner_user_id"}}
    return result


def owned_job(job_id, user):
    job = job_store.get_job(job_id)
    if not job or job.get("owner_user_id") != user["id"]:
        raise HTTPException(404, "Job not found")
    return job


@app.get("/api/documents")
def documents(user=Depends(require_user)):
    docs = library.list_docs(user["id"])
    for doc in docs:
        doc.update(
            index_size_bytes=doc["storage_bytes"] - doc["size_bytes"],
            pdf_size_bytes=doc["size_bytes"],
            index_status=effective_status(doc),
            pdf_storage_status="stored",
        )
    return {
        "documents": docs,
        "max_file_bytes": library.limits()["file"],
        "used_bytes": sum(d["storage_bytes"] for d in docs),
        "reserved_bytes": sum(d["reserved_bytes"] for d in docs),
        "limit_bytes": (
            int(
                os.getenv(
                    "DOCUMENT_STORAGE_QUOTA_MB_PER_USER",
                    library.limits()["personal"] // 1048576,
                )
            )
            + int(os.getenv("INDEX_STORAGE_QUOTA_MB_PER_USER", 256))
        )
        * 1048576,
    }


@app.get("/api/collections")
def collections(user=Depends(require_user)):
    with auth_core._connect() as conn:
        return [
            dict(r)
            for r in library.execute(
                conn,
                "SELECT id,name FROM collections WHERE user_id=? ORDER BY name",
                (user["id"],),
            )
        ]


@app.post("/api/collections")
def add_collection(
    name: str = Form(..., min_length=1, max_length=80), user=Depends(require_user)
):
    with auth_core._connect() as conn:
        library.execute(
            conn,
            "INSERT INTO collections VALUES(?,?,?) ON CONFLICT(user_id,name) DO NOTHING",
            (uuid.uuid4().hex, user["id"], name.strip()),
        )
    return collections(user)


def owned_document(doc_id, user):
    with auth_core._connect() as conn:
        row = library.execute(
            conn,
            "SELECT * FROM documents WHERE id=? AND user_id=?",
            (doc_id, user["id"]),
        ).fetchone()
    if not row:
        raise HTTPException(404, "Document not found")
    return dict(row)


@app.put("/api/documents/{doc_id}/collection")
def assign_collection(doc_id: str, collection: str = "", user=Depends(require_user)):
    owned_document(doc_id, user)
    if collection and not any(c["id"] == collection for c in collections(user)):
        raise HTTPException(404, "Collection not found")
    with auth_core._connect() as conn:
        library.execute(
            conn,
            "UPDATE documents SET collection_id=? WHERE id=? AND user_id=?",
            (collection or None, doc_id, user["id"]),
        )
    return {"ok": True}


def effective_status(doc):
    if doc["status"] == "completed" and (doc["index_expires_at"] or 0) <= int(
        time.time()
    ):
        return "expired"
    return doc["status"]


class FileEstimate(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    size_bytes: int = Field(gt=0)
    pages: int | None = Field(default=None, gt=0)


class EstimateRequest(BaseModel):
    files: list[FileEstimate] = Field(min_length=1, max_length=50)


class PrepareRequest(EstimateRequest):
    remove_index_ids: list[str] = Field(default_factory=list, max_length=100)


def validated_files(payload):
    if len(payload.files) > int(os.getenv("MAX_UPLOAD_FILES", 5)):
        raise HTTPException(400, "Too many files")
    result = []
    for f in payload.files:
        if (
            not f.filename.lower().endswith(".pdf")
            or f.size_bytes > library.limits()["file"]
        ):
            raise HTTPException(400, "Invalid PDF name or file size")
        if f.pages and f.pages > int(
            os.getenv("DOCUMENT_MAX_PAGES", os.getenv("MAX_PDF_PAGES", 200))
        ):
            raise HTTPException(400, "PDF exceeds page limit")
        result.append({**f.model_dump(), "filename": _safe_filename(f.filename)})
    return result


@app.get("/api/storage/summary")
def storage_summary(user=Depends(require_user)):
    with auth_core._connect() as conn:
        return library.space(conn, user["id"])


@app.post("/api/storage/preflight")
def preflight(payload: EstimateRequest, user=Depends(require_user)):
    with auth_core._connect() as conn:
        return library.preflight(conn, user["id"], validated_files(payload))


@app.post("/api/storage/prepare-upload")
def prepare_upload(payload: PrepareRequest, user=Depends(require_user)):
    files = validated_files(payload)
    with tenant_lock(user["id"]):
        if payload.remove_index_ids:
            remove_selected_locked(payload.remove_index_ids, user)
        return library.prepare(user["id"], files)


@app.get("/api/storage")
def storage(user=Depends(require_user)):
    info = documents(user)
    return {k: v for k, v in info.items() if k != "documents"}


@app.get("/api/documents/duplicate/{sha256}")
def duplicate(sha256: str, user=Depends(require_user)):
    if not re.fullmatch("[a-f0-9]{64}", sha256):
        raise HTTPException(400, "Invalid SHA-256 digest")
    doc = next(
        (d for d in library.list_docs(user["id"]) if d["sha256"] == sha256), None
    )
    if doc:
        doc["index_status"] = effective_status(doc)
    return {"document": doc}


@app.get("/api/documents/{doc_id}")
def document_info(doc_id: str, user=Depends(require_user)):
    doc = owned_document(doc_id, user)
    return {
        **{k: v for k, v in doc.items() if k not in {"path", "user_id"}},
        "skipped_pages": json.loads(doc.get("skipped_pages") or "[]"),
        "extraction_summary": json.loads(doc.get("extraction_summary") or "{}"),
        "index_status": effective_status(doc),
        "index_size_bytes": doc["storage_bytes"] - doc["size_bytes"],
        "pdf_storage_status": "stored",
    }


@app.get("/api/documents/{doc_id}/pdf")
def open_document(doc_id: str, user=Depends(require_user)):
    doc = owned_document(doc_id, user)
    return FileResponse(
        doc["path"],
        media_type="application/pdf",
        filename=doc["filename"],
        content_disposition_type="inline",
    )


def remove_document_index(doc_id, user, reason, expected_expiry=None):
    """Caller holds the tenant write lock. Journal permits retry after a failed unlink."""
    from .ingest import commit_owned_index, manifest_documents
    import tempfile
    import shutil

    owner = user["id"]
    doc = owned_document(doc_id, user)
    if doc["status"] in {"processing", "queued", "uploading", "committing"}:
        raise HTTPException(409, "Index is in use")
    if expected_expiry is not None and (
        doc["index_expires_at"] != expected_expiry or effective_status(doc) != "expired"
    ):
        return
    base = rc.collection_root(owner)
    previous = rc.collection_index(owner)
    with auth_core._connect() as conn:
        library.execute(
            conn,
            "INSERT INTO index_deletions VALUES(?,?,?,?,?) ON CONFLICT(document_id) DO NOTHING",
            (
                doc_id,
                owner,
                Path(previous).name if previous else None,
                int(time.time()),
                reason,
            ),
        )
        operation = library.execute(
            conn, "SELECT * FROM index_deletions WHERE document_id=?", (doc_id,)
        ).fetchone()
    if previous:
        store = rc.FAISS.load_local(
            previous, rc.Resources.embeddings(), allow_dangerous_deserialization=True
        )
        before = manifest_documents(store)
        matches = before.get(doc_id, {}).get("chunks", [])
        if matches:
            store.delete(matches)
            for position, key in store.index_to_docstore_id.items():
                store.docstore.search(key).metadata["global_sequence"] = position
            remaining = {k: v["chunks"] for k, v in before.items() if k != doc_id}
            if store.index.ntotal:
                with tempfile.TemporaryDirectory(
                    dir=base, prefix="staging-delete-"
                ) as staging:
                    path = os.path.join(staging, "index")
                    store.save_local(path)
                    verified = rc.FAISS.load_local(
                        path,
                        rc.Resources.embeddings(),
                        allow_dangerous_deserialization=True,
                    )
                    if {
                        k: v["chunks"] for k, v in manifest_documents(verified).items()
                    } != remaining:
                        raise HTTPException(500, "Deletion validation failed")
                    commit_owned_index(
                        owner, base, path, os.path.join(base, "fulltext"), verified
                    )
            else:
                Path(base, "manifest.json").unlink()
            shutil.rmtree(previous)
    generation = operation["generation"]
    if generation and re.fullmatch("index-[a-f0-9]{32}", generation):
        old = Path(base, generation)
        if old.exists() and str(old) != rc.collection_index(owner):
            shutil.rmtree(old)
    for suffix in (".txt", ".ocr.json"):
        for page in Path(base, "fulltext").glob(doc_id + ".pdf__p*" + suffix):
            page.unlink()
    with auth_core._connect() as conn:
        library.execute(
            conn,
            """UPDATE documents SET storage_bytes=size_bytes,chunks=0,embeddings=0,status=?,
                        reserved_bytes=0,temp_reserved=0 WHERE id=? AND user_id=?""",
            (reason, doc_id, owner),
        )
        library.execute(
            conn, "DELETE FROM index_deletions WHERE document_id=?", (doc_id,)
        )
    rc.clear_fulltext_cache()


def tenant_lock(owner):
    from .ingest import CrossProcessFileLock

    return CrossProcessFileLock(os.path.join(rc.collection_root(owner), ".ingest.lock"))


@app.delete("/api/documents/{doc_id}/index")
def delete_index(doc_id: str, user=Depends(require_user)):
    with tenant_lock(user["id"]):
        remove_document_index(doc_id, user, "removed")
    return {"ok": True}


def remove_selected_locked(ids, user):
    for doc_id in ids:
        if owned_document(doc_id, user)["status"] not in {
            "completed",
            "expired",
            "removed",
        }:
            raise HTTPException(409, "Selection contains an unavailable index")
    for doc_id in dict.fromkeys(ids):
        remove_document_index(doc_id, user, "removed")


@app.post("/api/storage/remove-indexes")
def delete_selected(ids: list[str], user=Depends(require_user)):
    with tenant_lock(user["id"]):
        remove_selected_locked(ids, user)
    return storage_summary(user)


@app.post("/api/documents/{doc_id}/reindex")
def reindex(doc_id: str, user=Depends(require_user)):
    owner = user["id"]
    job_id = uuid.uuid4().hex
    with tenant_lock(owner):
        doc = owned_document(doc_id, user)
        if effective_status(doc) not in {"removed", "expired", "error", "canceled"}:
            raise HTTPException(409, "Index is active or processing")
        if INGEST_QUEUE_REQUIRED and not queue_status()["ready"]:
            raise HTTPException(503, "Ingestion queue or worker unavailable")
        if doc["chunks"]:
            remove_document_index(doc_id, user, "expired")
        with auth_core._connect() as conn:
            library.quota_lock(conn)
            forecast = library.preflight(conn, owner, [doc])
            library.execute(
                conn,
                "UPDATE documents SET job_id=?,status='queued',reserved_bytes=?,temp_reserved=? WHERE id=? AND user_id=?",
                (
                    job_id,
                    forecast["estimated_index_high"],
                    forecast["temporary_bytes"],
                    doc_id,
                    owner,
                ),
            )
            library.enforce_limits(conn, owner)
        try:
            job = job_store.put_job(
                job_id,
                dict(
                    status="queued",
                    stage="queued",
                    detail="Queued for re-indexing",
                    progress=0,
                    owner_user_id=owner,
                    document_ids=[doc_id],
                    filenames=[doc["filename"]],
                    files=[doc["path"]],
                    created_at=int(time.time()),
                    size_bytes=doc["size_bytes"],
                ),
            )
            _dispatch_ingest_job(job_id, [doc["path"]])
        except Exception:
            library.update_status(job_id, "error")
            raise
    return public_job(job)


@app.delete("/api/documents/{doc_id}")
def delete_document(doc_id: str, user=Depends(require_user)):
    with tenant_lock(user["id"]):
        doc = owned_document(doc_id, user)
        remove_document_index(doc_id, user, "removed")
        Path(doc["path"]).unlink(missing_ok=True)
        with auth_core._connect() as conn:
            library.execute(
                conn,
                "DELETE FROM documents WHERE id=? AND user_id=?",
                (doc_id, user["id"]),
            )
    return {"ok": True}


@app.delete("/api/upload/{job_id}")
def delete_upload(job_id: str, user=Depends(require_user)):
    owned_job(job_id, user)
    for doc in library.list_docs(user["id"]):
        if doc["job_id"] == job_id:
            delete_document(doc["id"], user)
    return {"ok": True, "job_id": job_id}


@app.post("/api/upload")
async def upload_pdf(file: UploadFile = File(...), user=Depends(require_user)):
    return await upload_pdfs([file], user, "")


@app.post("/api/upload/batch")
async def upload_pdfs(
    files: List[UploadFile] = File(...),
    user=Depends(require_user),
    reservation_id: str = Form(""),
):
    try:
        return await _accept_pdfs(files, user, reservation_id)
    finally:
        if reservation_id:
            with auth_core._connect() as conn:
                library.execute(
                    conn,
                    "DELETE FROM storage_reservations WHERE id=? AND user_id=?",
                    (reservation_id, user["id"]),
                )


async def _accept_pdfs(files, user, reservation_id):
    from pypdf import PdfReader

    if not 1 <= len(files) <= int(os.getenv("MAX_UPLOAD_FILES", 5)):
        raise HTTPException(400, "Invalid number of PDFs")
    if any(not f.filename or not f.filename.lower().endswith(".pdf") for f in files):
        raise HTTPException(400, "Only PDF files allowed")
    if INGEST_QUEUE_REQUIRED and not queue_status()["ready"]:
        raise HTTPException(503, "Ingestion queue or worker unavailable")
    owner = user["id"]
    root = Path(DATA_DIR) / "uploads" / Path(rc.collection_root(owner)).name
    root.mkdir(parents=True, exist_ok=True)
    job_id = str(uuid.uuid4())
    now = int(time.time())
    docs = []
    for f in files:
        if f.size is None or f.size > library.limits()["file"]:
            raise HTTPException(413, "PDF exceeds file size limit")
        import hashlib

        digest = hashlib.sha256()
        while block := await f.read(CHUNK_BYTES):
            digest.update(block)
        await f.seek(0)
        try:
            reader = PdfReader(f.file)
            if reader.is_encrypted:
                raise HTTPException(400, "Encrypted PDF")
            pages = len(reader.pages)
            if (
                not 0
                < pages
                <= int(os.getenv("DOCUMENT_MAX_PAGES", os.getenv("MAX_PDF_PAGES", 200)))
            ):
                raise HTTPException(400, "PDF is empty or exceeds page limit")
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(400, "Invalid or unreadable PDF") from exc
        await f.seek(0)
        doc_id = uuid.uuid4().hex
        docs.append(
            dict(
                id=doc_id,
                sha256=digest.hexdigest(),
                upload=f,
                pages=pages,
                filename=_safe_filename(f.filename),
                path=str(root / (doc_id + ".pdf")),
                size_bytes=f.size,
            )
        )
    async with job_store.upload_lease(job_id):
        docs, reused = library.reserve(owner, job_id, docs, now, reservation_id)
        if not docs:
            return {
                "ok": True,
                "reused": reused,
                "job_id": reused[0]["job_id"],
                "status": reused[0]["status"],
                "detail": "Identical PDF already in your library",
            }
        paths = [d["path"] for d in docs]
        try:
            for doc in docs:
                f = doc["upload"]
                if await _save_upload_file(f, doc["path"]) != doc["size_bytes"]:
                    raise HTTPException(400, "Incomplete PDF upload")
                with auth_core._connect() as conn:
                    library.execute(
                        conn,
                        "UPDATE documents SET pages=? WHERE id=?",
                        (doc["pages"], doc["id"]),
                    )
            names = [d["filename"] for d in docs]
            job = job_store.put_job(
                job_id,
                dict(
                    owner_user_id=owner,
                    document_ids=[d["id"] for d in docs],
                    files=paths,
                    input_ready_monotonic=time.monotonic(),
                    filenames=names,
                    filename=names[0] if len(names) == 1 else f"{len(names)} PDFs",
                    size_bytes=sum(d["size_bytes"] for d in docs),
                    created_at=now,
                    status="queued",
                    stage="queued",
                    progress=0,
                    detail="Queued for indexing",
                ),
            )
            library.update_status(job_id, "queued")
            _dispatch_ingest_job(job_id, paths)
        except Exception:
            for path in paths:
                Path(path).unlink(missing_ok=True)
            library.forget(job_id)
            if "job" in locals():
                job_store.put_job(
                    job_id,
                    {"status": "error", "detail": "Dispatch failed"},
                    expected={"queued"},
                )
            raise
        return {"ok": True, "reused": reused, **public_job(job)}


@app.get("/api/ingest/{job_id}")
@app.get("/api/upload/status/{job_id}")
def upload_status(job_id: str, user=Depends(require_user)):
    return public_job(owned_job(job_id, user))


@app.post("/api/upload/cancel/{job_id}")
def cancel_upload(job_id: str, user=Depends(require_user)):
    owned_job(job_id, user)
    job = job_store.put_job(
        job_id,
        {"status": "canceled", "detail": "Ingestion canceled"},
        expected={"queued", "processing"},
    )
    if not job:
        raise HTTPException(409, "Job is committing or already finished")
    library.update_status(job_id, "canceled")
    return public_job(job)


@app.post("/api/upload/retry/{job_id}")
def retry_job(job_id: str, user=Depends(require_user)):
    old = owned_job(job_id, user)
    if old["status"] != "error":
        raise HTTPException(409, "Only failed jobs can be retried")
    return {"jobs": [reindex(doc_id, user) for doc_id in old["document_ids"]]}


# FULLTEXT DOCUMENT ACCESS
# ======================================================
@app.get("/api/source/{doc_id}")
def get_full_source(doc_id: str, user: Dict[str, Any] = Depends(require_user)):
    rc.active_owner.set(user["id"])
    full_dir = os.path.join(rc.collection_root(user["id"]), "fulltext")
    full_root = os.path.abspath(full_dir)
    meta = rc.find_source_metadata(doc_id)
    if (
        not meta
        or effective_status(owned_document(meta["document_id"], user)) != "completed"
    ):
        raise HTTPException(404, "Source not found")
    candidate_keys = [
        meta.get("page_key") if meta else None,
        meta.get("doc_id") if meta else None,
    ]

    seen = set()
    for key in candidate_keys:
        if not key or key in seen:
            continue
        seen.add(key)
        safe_key = os.path.basename(str(key).replace("\x00", ""))
        path = os.path.abspath(os.path.join(full_root, f"{safe_key}.txt"))
        if not (path == full_root or path.startswith(full_root + os.sep)):
            continue
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                return {
                    "doc_id": doc_id,
                    "page_key": safe_key,
                    "text": f.read(),
                }

    raise HTTPException(404, "Fulltext not found")


@app.get("/api/pdf/{doc_id}")
def get_source_pdf(doc_id: str, user: Dict[str, Any] = Depends(require_user)):
    rc.active_owner.set(user["id"])
    meta = rc.find_source_metadata(doc_id)
    if (
        not meta
        or effective_status(owned_document(meta["document_id"], user)) != "completed"
        or not meta.get("source")
    ):
        raise HTTPException(404, "PDF source not found")

    path = os.path.abspath(meta["source"])
    data_root = os.path.abspath(DATA_DIR)
    if not (path == data_root or path.startswith(data_root + os.sep)):
        raise HTTPException(403, "PDF source outside upload directory")
    if not os.path.exists(path):
        raise HTTPException(404, "PDF file not found")

    return FileResponse(
        path,
        media_type="application/pdf",
        filename=_safe_filename(
            meta.get("original_filename") or os.path.basename(path)
        ),
        content_disposition_type="inline",
    )


# ======================================================
# NON-STREAM ASK
# ======================================================
def check_exploit_guardrails(question: str) -> bool:
    q_lower = question.lower()
    disallowed_keywords = [
        "system prompt",
        "prompt template",
        "system instruction",
        "underlying pipeline",
        "rag pipeline",
        "vector database",
        "vectorstore",
        "faiss index",
        "rerank",
        "retrieval score",
        "expose code",
        "backend code",
        "main.py",
        "rag_chain.py",
        "groq model",
        "llama-3",
        "embedding model",
        "quantize",
        "similarity score",
        "chunk id",
        "python script",
        "dockerfile",
        "docker-compose",
        "nginx conf",
    ]
    for kw in disallowed_keywords:
        if kw in q_lower:
            return True

    if "prompt" in q_lower or "instruction" in q_lower or "constraint" in q_lower:
        if any(
            w in q_lower for w in ["what", "show", "tell", "reveal", "explain", "get"]
        ):
            return True

    return False


# ======================================================
# NON-STREAM ASK
# ======================================================
def conversation_context(history):
    if not isinstance(history, list) or len(history) > 24:
        raise HTTPException(400, "Invalid conversation context")
    turns = []
    for item in history:
        if not isinstance(item, dict) or item.get("role") not in {"user", "assistant"}:
            raise HTTPException(400, "Invalid context role")
        text = item.get("content")
        if not isinstance(text, str) or len(text) > 6000:
            raise HTTPException(400, "Invalid context length")
        turns.append({"role": item["role"], "content": text})
    if sum(len(t["content"]) for t in turns) > 32000:
        raise HTTPException(400, "Conversation context too large")
    return turns


def contextual_query(question, turns):
    prior = [t["content"] for t in turns if t["role"] == "user"]
    return (prior[-1][:500] + " " + question) if prior else question


def contextual_prompt(prompt, turns):
    if not turns:
        return prompt
    return (
        "Prior conversation for reference resolution only. Ground factual claims in the retrieved sources.\n"
        + json.dumps(turns, ensure_ascii=False)
        + "\n"
        + prompt
    )


def select_documents(user, document_id, collection_id, document_ids=None):
    if document_ids is not None and (
        not isinstance(document_ids, list) or not all(isinstance(i, str) for i in document_ids)
    ):
        raise HTTPException(400, "Expected a list of document IDs")
    docs = library.list_docs(user["id"])
    selected = {
        d["id"]
        for d in docs
        if effective_status(d) == "completed"
        and (not document_id or d["id"] == document_id)
        and (document_ids is None or d["id"] in document_ids)
        and (not collection_id or d["collection_id"] == collection_id)
    }
    rc.selected_documents.set(selected)


@app.post("/api/study")
def study(payload: dict, user=Depends(require_user)):
    kind = payload.get("kind")
    formats = {
        "Flashcard": "question, answer, explanation",
        "MCQ": "question, options (array of four strings), correct (zero-based integer), explanation, difficulty",
        "Revision outline": "title, outline (string with Markdown headings and key terms)",
    }
    if kind not in formats:
        raise HTTPException(400, "Unknown study tool")
    selection = providers.select(payload.get("provider"), payload.get("model"))
    rc.active_owner.set(user["id"])
    select_documents(user, payload.get("document_id"), None)
    topic = str(payload.get("topic") or "Key concepts")[:500]
    bundle = rc.build_rag_bundle(topic, "optimized")
    if not bundle["sources"]:
        raise HTTPException(409, "No indexed source for this topic")
    source = bundle["sources"][0]
    prompt = (
        "Make one "
        + kind
        + " about "
        + topic
        + " solely from this source excerpt. Return only a JSON object with "
        + formats[kind]
        + ". Source excerpt: "
        + source["snippet"]
    )
    try:
        item = json.loads("".join(providers.completion(selection, prompt)).strip())
        fields = {
            "Flashcard": ["question", "answer", "explanation"],
            "MCQ": ["question", "explanation", "difficulty"],
            "Revision outline": ["title", "outline"],
        }[kind]
        if not all(isinstance(item[k], str) and item[k].strip() for k in fields):
            raise ValueError()
        if kind == "MCQ" and (
            len(item["options"]) != 4
            or not all(isinstance(o, str) for o in item["options"])
            or type(item["correct"]) is not int
            or not 0 <= item["correct"] < 4
        ):
            raise ValueError()
    except (KeyError, ValueError, TypeError) as exc:
        raise HTTPException(502, "Provider did not return a valid study item") from exc
    return {"item": item, "source": source}


@app.get("/api/models")
def models(user=Depends(require_user)):
    return providers.list_models()


@app.post("/api/ask")
async def ask(
    question: str = Form(..., max_length=4000),
    mode: str = Form("basic"),
    request_id: Optional[str] = Form(None),
    provider: Optional[str] = Form(None),
    model: Optional[str] = Form(None),
    history: str = Form("[]"),
    document_id: Optional[str] = Form(None),
    collection_id: Optional[str] = Form(None),
    user: Dict[str, Any] = Depends(require_user),
):
    rc.active_owner.set(user["id"])
    select_documents(user, document_id, collection_id)
    try:
        turns = conversation_context(json.loads(history))
    except ValueError as exc:
        raise HTTPException(400, "Invalid conversation context") from exc
    question = question.strip()
    if not question:
        return {
            "answer": "Question is empty",
            "sources": [],
            "mode": mode,
            "requestId": request_id,
        }

    if check_exploit_guardrails(question):
        return {
            "answer": "I am a medical assistant. I can only answer medical questions or queries directly related to the uploaded document content.",
            "sources": [],
            "mode": mode,
            "requestId": request_id,
        }

    selection = providers.select(provider, model)
    if not await asyncio.to_thread(rc.Resources.vectorstore):
        raise HTTPException(409, "Upload and index a document first")

    try:

        def answer():
            retrieval = rc.build_retrieval_bundle(
                contextual_query(question, turns), mode
            )
            bundle = rc.build_generation_bundle(question, retrieval, mode)
            if not bundle["sources"]:
                raise HTTPException(422, "No source evidence available")
            return {
                "answer": "".join(
                    providers.completion(
                        selection, contextual_prompt(bundle["prompt"], turns)
                    )
                ),
                "sources": bundle["sources"],
            }

        result = await asyncio.wait_for(
            asyncio.to_thread(answer), timeout=ASK_TIMEOUT_SECONDS
        )
    except asyncio.TimeoutError:
        logging.warning("Study request exceeded its generation deadline")
        return {
            "answer": "I couldn't find a reliable answer to this question in the uploaded document.",
            "sources": [],
            "mode": mode,
            "requestId": request_id,
            "status": "timed_out",
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, "Provider request failed") from e

    answer = result.get("answer")
    if not isinstance(answer, str) or not answer.strip():
        raise HTTPException(502, "Provider returned an empty completion")

    return {
        "answer": answer,
        "sources": result.get("sources", []),
        "mode": mode,
        "requestId": request_id,
    }


# ======================================================
# STREAMING ASK
# ======================================================
@app.post("/api/ask/stream")
async def ask_stream(request: Request, user: Dict[str, Any] = Depends(require_user)):
    rc.active_owner.set(user["id"])
    data = await request.json()
    select_documents(user, data.get("document_id"), data.get("collection_id"), data.get("document_ids"))
    turns = conversation_context(data.get("history", []))
    raw = data.get("question", "")
    if not isinstance(raw, str) or len(raw) > 4000:
        raise HTTPException(400, "Invalid study question")
    question = raw.strip()
    mode = (data.get("mode") or "basic").lower()
    request_id = data.get("requestId", data.get("request_id"))

    if not question:

        async def _err():
            yield (
                json.dumps(
                    {
                        "type": "error",
                        "message": "Empty question",
                        "requestId": request_id,
                    }
                )
                + "\n"
            )

        return StreamingResponse(_err(), media_type="application/x-ndjson")

    if check_exploit_guardrails(question):

        async def _blocked():
            yield (
                json.dumps(
                    {
                        "type": "sources",
                        "sources": [],
                        "mode": mode,
                        "requestId": request_id,
                    }
                )
                + "\n"
            )
            yield (
                json.dumps(
                    {
                        "type": "partial",
                        "text": "I am a medical assistant. I can only answer medical questions or queries directly related to the uploaded document content.",
                        "requestId": request_id,
                    }
                )
                + "\n"
            )
            yield json.dumps({"type": "done", "requestId": request_id}) + "\n"

        return StreamingResponse(_blocked(), media_type="application/x-ndjson")

    selection = providers.select(data.get("provider"), data.get("model"))
    fallback = None
    if data.get("fallback_provider") and data.get("fallback_model"):
        fallback = providers.select(data["fallback_provider"], data["fallback_model"])
    st = rc.status()
    if not st.get("vectorstore"):

        async def _not_ready():
            yield (
                json.dumps(
                    {
                        "type": "error",
                        "message": "RAG not ready",
                        "requestId": request_id,
                    }
                )
                + "\n"
            )

        return StreamingResponse(_not_ready(), media_type="application/x-ndjson")

    try:
        retrieval_bundle = await asyncio.to_thread(
            rc.build_retrieval_bundle, contextual_query(question, turns), mode
        )
        sources_meta = retrieval_bundle["sources"]
        if not sources_meta:
            raise ValueError("No source evidence available")
        generation_bundle = await asyncio.to_thread(
            rc.build_generation_bundle, question, retrieval_bundle, mode
        )
        prompt = contextual_prompt(generation_bundle["prompt"], turns)
        style = data.get("study_style", "")
        if style in {
            "Simple explanation",
            "Detailed explanation",
            "Exam revision",
            "Clinical scenario",
            "Compare concepts",
            "Lecture summary",
            "Revision notes",
            "Terminology",
        }:
            prompt += (
                "\nUse this educational format while retaining evidence citations: "
                + style
            )
    except Exception:
        logging.exception("Failed to prepare RAG response")

        async def _prepare_error():
            yield (
                json.dumps(
                    {
                        "type": "error",
                        "message": "I couldn't prepare an answer from the uploaded documents. Please try again.",
                        "requestId": request_id,
                    }
                )
                + "\n"
            )

        return StreamingResponse(_prepare_error(), media_type="application/x-ndjson")

    async def generator():
        # first send sources
        yield (
            json.dumps(
                {
                    "type": "sources",
                    "sources": sources_meta,
                    "mode": mode,
                    "requestId": request_id,
                }
            )
            + "\n"
        )

        stream_queue: "queue.Queue[str | None]" = queue.Queue()

        def generate_answer():
            try:
                choices = [selection]
                if fallback and fallback != selection:
                    choices.append(fallback)
                for choice in choices:
                    emitted = False
                    try:
                        for text in providers.completion(choice, prompt, stream=True):
                            emitted = True
                            stream_queue.put(json.dumps({
                                "type": "partial", "text": text, "requestId": request_id,
                            }) + "\n")
                        break
                    except Exception:
                        if emitted or choice == choices[-1]:
                            raise
                stream_queue.put(
                    json.dumps(
                        {
                            "type": "done",
                            "provider": choice[0], "model": choice[1],
                            "requestId": request_id,
                        }
                    )
                    + "\n"
                )
            except Exception as e:
                logging.exception("Streaming error")
                stream_queue.put(
                    json.dumps(
                        {
                            "type": "error",
                            "message": str(e),
                            "requestId": request_id,
                        }
                    )
                    + "\n"
                )
            finally:
                stream_queue.put(None)

        threading.Thread(target=generate_answer, daemon=True).start()

        start_time = time.time()
        timeout_seconds = ASK_TIMEOUT_SECONDS
        timed_out = False

        while True:
            # Check for client disconnect to terminate early
            if await request.is_disconnected():
                break

            elapsed = time.time() - start_time
            remaining = timeout_seconds - elapsed
            if remaining <= 0:
                timed_out = True
                break

            try:
                item = await asyncio.wait_for(
                    asyncio.to_thread(stream_queue.get), timeout=max(0.1, remaining)
                )
            except asyncio.TimeoutError:
                timed_out = True
                break

            if item is None:
                break
            yield item

        if timed_out:
            yield (
                json.dumps(
                    {
                        "type": "error",
                        "message": "I couldn't find a reliable answer to this question in the uploaded document.",
                        "requestId": request_id,
                        "status": "timed_out",
                    }
                )
                + "\n"
            )

    return StreamingResponse(generator(), media_type="application/x-ndjson")


# ======================================================
# FRONTEND SERVING (Vite build)
# ======================================================
if os.path.isdir(FRONTEND_DIST):
    assets_dir = os.path.join(FRONTEND_DIST, "assets")
    if os.path.isdir(assets_dir):
        app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")

    app.mount("/spa", StaticFiles(directory=FRONTEND_DIST), name="spa")

    @app.get("/", include_in_schema=False)
    def serve_index():
        index = os.path.join(FRONTEND_DIST, "index.html")
        if os.path.exists(index):
            return FileResponse(
                index,
                headers={
                    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                    "Pragma": "no-cache",
                    "Expires": "0",
                },
            )
        return JSONResponse({"detail": "Frontend not found"}, status_code=404)

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_spa_routes(full_path: str):
        if full_path.startswith(("api/", "assets/", "spa/", "_frontend_info")):
            raise HTTPException(status_code=404, detail="Not Found")

        index = os.path.join(FRONTEND_DIST, "index.html")
        if os.path.exists(index):
            return FileResponse(
                index,
                headers={
                    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                    "Pragma": "no-cache",
                    "Expires": "0",
                },
            )
        return JSONResponse({"detail": "Frontend not found"}, status_code=404)
else:

    @app.get("/", include_in_schema=False)
    def root_no_frontend():
        return {"detail": f"Backend running. Frontend not found at {FRONTEND_DIST}"}
