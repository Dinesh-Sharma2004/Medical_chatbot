# ingest.py — PDF → Chunks → Embeddings → FAISS store (Docker-safe)

import os
import shutil
import hashlib
import uuid
import json
import logging
import subprocess
import unicodedata
from itertools import islice
from .batch_pipeline import NativeReaders, ordered_window, streamed_ordered_window
from contextlib import ExitStack
import tempfile
import threading
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import List, Callable, Optional, Dict, Any, Tuple

import numpy as np
from dotenv import load_dotenv
from langchain_text_splitters import RecursiveCharacterTextSplitter
from langchain_community.vectorstores import FAISS
from langchain_core.documents import Document

try:
    from . import rag_chain as rc
    from .telemetry import (
        INGEST_ACTIVE_JOBS,
        INGEST_CHUNKS_TOTAL,
        INGEST_DURATION,
        INGEST_JOBS_TOTAL,
        INGEST_LAST_SUCCESS,
        INGEST_PDFS_TOTAL,
    )
except ImportError:
    import rag_chain as rc
    from telemetry import (
        INGEST_ACTIVE_JOBS,
        INGEST_CHUNKS_TOTAL,
        INGEST_DURATION,
        INGEST_JOBS_TOTAL,
        INGEST_LAST_SUCCESS,
        INGEST_PDFS_TOTAL,
    )

# =========================================================
# CONFIG
# =========================================================
load_dotenv()

DB_FAISS_BASE = os.getenv("DB_FAISS_BASE", "vectorstore")
DB_FAISS_PATH = os.path.join(DB_FAISS_BASE, "db_faiss")
MANIFEST_PATH = os.path.join(DB_FAISS_BASE, "manifest.json")
FULLTEXT_DIR = os.path.join(DB_FAISS_BASE, "fulltext")

CHUNK_SIZE = int(os.getenv("RAG_CHUNK_SIZE", 800))
CHUNK_OVERLAP = int(os.getenv("RAG_CHUNK_OVERLAP", 120))
EMBED_BATCH_SIZE = max(1, int(os.getenv("EMBED_BATCH_SIZE", 32)))
EMBED_MODEL = os.getenv("EMBED_MODEL", "BAAI/bge-small-en-v1.5")
MAX_PDF_PAGES = int(os.getenv("DOCUMENT_MAX_PAGES",os.getenv("MAX_PDF_PAGES",os.getenv("RAG_MAX_PDF_PAGES",200))))
RAG_WARMUP_ON_INGEST = os.getenv("RAG_WARMUP_ON_INGEST", "true").lower() in ("1", "true", "yes")
INGEST_MAX_WORKERS = max(1, int(os.getenv("PDF_EXTRACTION_MAX_WORKERS", os.getenv("INGEST_MAX_WORKERS", 1))))
INGEST_LOCK_PATH = os.path.join(DB_FAISS_BASE, ".ingest.lock")

# Batching & Parallelization Configs
PAGE_BATCH_SIZE = max(1, int(os.getenv("PDF_PAGE_BATCH_SIZE",os.getenv("PAGE_BATCH_SIZE",15))))
MAX_CONCURRENT_BATCHES = max(1,int(os.getenv("PDF_MAX_IN_FLIGHT_BATCHES", os.getenv("MAX_CONCURRENT_BATCHES",3))))
EMBEDDING_BATCH_SIZE = int(os.getenv("EMBEDDING_BATCH_SIZE", EMBED_BATCH_SIZE))
MAX_EMBEDDING_CONCURRENCY = max(1,int(os.getenv("EMBED_MAX_CONCURRENCY",os.getenv("MAX_EMBEDDING_CONCURRENCY",1))))

class IngestResult(dict):
    def __bool__(self) -> bool:
        return bool(self.get("success", False))


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)


def _portable_path(path: str) -> str:
    return os.path.normpath(path).replace("\\", "/")

_pdfium_err = None
try:
    import pypdfium2 as pdfium
    PDFIUM_AVAILABLE = True
except Exception as e:
    PDFIUM_AVAILABLE = False
    _pdfium_err = e



def _safe_key(value: str) -> str:
    value = os.path.basename(value or "document")
    value = re.sub(r"[^A-Za-z0-9._() -]+", "_", value).strip()
    return value or "document"


def _safe_fulltext_key(value: str) -> str:
    return _safe_key(str(value or "page"))


def _remove_tree(path: str):
    if os.path.exists(path):
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
        else:
            try:
                os.remove(path)
            except OSError:
                pass


def _replace_directory(staged_path: str, live_path: str, backup_path: str):
    if os.path.exists(backup_path):
        shutil.rmtree(backup_path, ignore_errors=True)
    if os.path.exists(live_path):
        os.replace(live_path, backup_path)
    try:
        os.replace(staged_path, live_path)
    except Exception:
        if os.path.exists(backup_path) and not os.path.exists(live_path):
            os.replace(backup_path, live_path)
        raise


def _commit_staged_store(staged_db_path: str, staged_fulltext_dir: str, manifest: Dict[str, Any]):
    stamp = f"{int(time.time())}-{os.getpid()}-{threading.get_ident()}"
    db_backup = os.path.join(DB_FAISS_BASE, f".backup-db_faiss-{stamp}")
    fulltext_backup = os.path.join(DB_FAISS_BASE, f".backup-fulltext-{stamp}")
    manifest_backup = os.path.join(DB_FAISS_BASE, f".backup-manifest-{stamp}.json")
    manifest_tmp = os.path.join(DB_FAISS_BASE, f".manifest-{stamp}.tmp")

    with open(manifest_tmp, "w", encoding="utf-8") as f:
        json.dump(manifest, f)

    db_swapped = False
    fulltext_swapped = False
    manifest_swapped = False
    try:
        _replace_directory(staged_db_path, DB_FAISS_PATH, db_backup)
        db_swapped = True
        _replace_directory(staged_fulltext_dir, FULLTEXT_DIR, fulltext_backup)
        fulltext_swapped = True

        if os.path.exists(MANIFEST_PATH):
            os.replace(MANIFEST_PATH, manifest_backup)
        os.replace(manifest_tmp, MANIFEST_PATH)
        manifest_swapped = True
    except Exception:
        logging.exception("[INGEST] Failed committing staged vectorstore; attempting rollback")
        if manifest_swapped and os.path.exists(manifest_backup):
            os.replace(manifest_backup, MANIFEST_PATH)
        elif not manifest_swapped:
            _remove_tree(manifest_tmp)
            if os.path.exists(manifest_backup) and not os.path.exists(MANIFEST_PATH):
                os.replace(manifest_backup, MANIFEST_PATH)

        if fulltext_swapped:
            _remove_tree(FULLTEXT_DIR)
            if os.path.exists(fulltext_backup):
                os.replace(fulltext_backup, FULLTEXT_DIR)
        if db_swapped:
            _remove_tree(DB_FAISS_PATH)
            if os.path.exists(db_backup):
                os.replace(db_backup, DB_FAISS_PATH)
        raise
    finally:
        _remove_tree(db_backup)
        _remove_tree(fulltext_backup)
        if os.path.exists(manifest_backup):
            os.remove(manifest_backup)
        if os.path.exists(manifest_tmp):
            os.remove(manifest_tmp)


class IngestCancelled(Exception):
    pass


class CrossProcessFileLock:
    def __init__(self, path: str, blocking=True):
        self.path = path
        self.blocking = blocking
        self.handle = None

    def __enter__(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        self.handle = open(self.path, "a+b")
        self.handle.seek(0)
        if os.path.getsize(self.path) == 0:
            self.handle.write(b"0")
            self.handle.flush()
        self.handle.seek(0)

        if os.name == "nt":
            import msvcrt

            while True:
                try:
                    msvcrt.locking(self.handle.fileno(), msvcrt.LK_LOCK if self.blocking else msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if not self.blocking:
                        self.handle.close()
                        raise BlockingIOError("Lease is held")
                    time.sleep(0.1)
        else:
            import fcntl

            try:
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | (0 if self.blocking else fcntl.LOCK_NB))
            except OSError:
                self.handle.close()
                raise

        return self

    def __exit__(self, exc_type, exc, tb):
        if not self.handle:
            return

        self.handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
        self.handle.close()
        self.handle = None


def _raise_if_cancelled(cancel_event: Optional[threading.Event]):
    if cancel_event is not None and cancel_event.is_set():
        raise IngestCancelled("Ingestion canceled")

# =========================================================
# Native extraction
_range_local = threading.local()


def _quality(text):
    visible = "".join(text.split())
    usable = sum(c.isalnum() or unicodedata.category(c) == "Sm" for c in visible)
    length = max(len(visible), 1)
    corrupt = sum(c == "\ufffd" or unicodedata.category(c) in {"Co", "Cc", "Cs"} for c in visible)
    words = text.split()
    fragmented = len(words) >= 8 and sum(len(w) == 1 for w in words) > len(words) * 0.8
    ratio = usable / length
    if (ratio < float(os.getenv("PDF_MIN_ALNUM_RATIO", 0.35))
            or corrupt / length > float(os.getenv("PDF_MAX_REPLACEMENT_RATIO", 0.02))
            or re.search(r"\(cid:\d+\)", text)):
        return False, 0
    sufficient = (usable >= int(os.getenv("PDF_MIN_TEXT_CHARS", 12))
                  and len(words) >= int(os.getenv("PDF_MIN_TEXT_WORDS", 2)) and not fragmented)
    return sufficient, usable * ratio / (1 + corrupt + int(fragmented))


SKIP_REASON = "No readable embedded text"


_PDFIUM_LOCK = threading.Lock()

def pdfium_pdf(pdf_path, cancel_event=None):
    return pdfium_pdf_range(pdf_path,0,get_pdf_page_count(pdf_path),cancel_event)


def get_pdf_page_count(pdf_path: str) -> int:
    if PDFIUM_AVAILABLE:
        try:
            with _PDFIUM_LOCK, pdfium.PdfDocument(pdf_path) as pdf:
                cnt = len(pdf)
            return cnt
        except Exception:
            logging.exception("Failed getting page count via PDFium for %s", pdf_path)
    try:
        import pypdf
        with open(pdf_path, 'rb') as f:
            reader = pypdf.PdfReader(f)
            return len(reader.pages)
    except Exception:
        logging.exception("Failed getting page count via pypdf for %s", pdf_path)
    return 0

def pdfium_pdf_range(
    pdf_path: str,
    start_page_idx: int,
    end_page_idx: int,
    cancel_event: Optional[threading.Event] = None
) -> List[Document]:
    if not PDFIUM_AVAILABLE:
        return []
    _raise_if_cancelled(cancel_event)
    from .pdf_native import read_pages
    try:
        with _PDFIUM_LOCK:
            texts = read_pages(pdf_path,start_page_idx,end_page_idx)
        filename = os.path.basename(pdf_path)
        return [Document(page_content=text,metadata={"source":pdf_path,"filename":filename,
            "page":i,"page_label":i+1,"pdfium":True}) for i,text in enumerate(texts,start_page_idx) if text]
    except Exception:
        logging.exception("Native extraction failed on pages %d-%d",start_page_idx+1,end_page_idx)
        return []


def pypdf_pdf_range(
    pdf_path: str,
    start_page_idx: int,
    end_page_idx: int,
    cancel_event: Optional[threading.Event] = None
) -> List[Document]:
    try:
        filename = os.path.basename(pdf_path)
        logging.info("[PyPDF] Fallback extracting text from %s pages %d-%d", filename, start_page_idx + 1, end_page_idx)
        from pypdf import PdfReader
        docs = []
        with open(pdf_path, "rb") as stream:
            reader = PdfReader(stream)
            for idx in range(start_page_idx, min(end_page_idx,len(reader.pages))):
                _raise_if_cancelled(cancel_event)
                text = reader.pages[idx].extract_text() or ""
                if text.strip():
                    docs.append(Document(page_content=text,metadata={"source":pdf_path,"filename":filename,
                                         "page":idx,"page_label":idx+1}))
        return docs
    except IngestCancelled:
        raise
    except Exception:
        logging.exception("[PyPDF] Failed extraction on %s (range %d-%d)", pdf_path, start_page_idx + 1, end_page_idx)
        return []

def _write_range_fulltext(
    docs: List[Document],
    pdf_path: str,
    filename: str,
    fulltext_dir: Optional[str],
    cancel_event: Optional[threading.Event] = None
):
    target_fulltext_dir = fulltext_dir or FULLTEXT_DIR
    os.makedirs(target_fulltext_dir, exist_ok=True)
    for d in docs:
        _raise_if_cancelled(cancel_event)
        if not isinstance(d.metadata, dict):
            d.metadata = {}
        d.metadata.setdefault("source", pdf_path)
        d.metadata.setdefault("filename", filename)
        page_label = rc.display_page(d.metadata.get("page"), d.metadata)
        if page_label is None:
            continue
        d.metadata["page_label"] = page_label
        page_key = _safe_fulltext_key(d.metadata.get("page_key") or f"{_safe_key(filename)}__p{page_label}")
        d.metadata["page_key"] = page_key
        try:
            with open(os.path.join(target_fulltext_dir, f"{page_key}.txt"), "w", encoding="utf-8") as f:
                f.write(d.page_content or "")
        except OSError as exc:
            raise IOError(f"Failed writing page {page_label} for {filename}") from exc

def process_pdf_range(
    pdf_path: str,
    start_page_idx: int,
    end_page_idx: int,
    cancel_event: Optional[threading.Event] = None,
    fulltext_dir: Optional[str] = None,
    page_outcomes=None,
) -> List[Document]:
    filename = os.path.basename(pdf_path)
    logging.info("[INGEST] Processing PDF range: %s (pages %d-%d)", filename, start_page_idx + 1, end_page_idx)

    _raise_if_cancelled(cancel_event)
    reader = getattr(_range_local,"reader",None)
    if reader and PDFIUM_AVAILABLE:
        try:
            pages = reader.read(pdf_path,start_page_idx,end_page_idx)
            native = [Document(page_content=text,metadata={"page":i,"page_label":i+1,"pdfium":True,
                       "filename":filename,"source":pdf_path}) for i,text in enumerate(pages,start_page_idx) if text]
        except ValueError:
            native = []
    else:
        native = pdfium_pdf_range(pdf_path, start_page_idx, end_page_idx, cancel_event)
    primary = {d.metadata["page"]: d.page_content for d in native}
    docs = []
    pending_ocr = []
    if page_outcomes is None:
        page_outcomes = {"blank": [], "skipped": []}
    notify = getattr(_range_local, "notify", None)
    with ExitStack() as resources:
        secondary = None
        poppler_pages = None
        for page in range(start_page_idx, end_page_idx):
            number = page + 1
            best_score = (False, 0)
            selected = None
            blank = False
            for engine in ("pdfium", "pymupdf", "pypdf", "pdftotext"):
                _raise_if_cancelled(cancel_event)
                try:
                    if engine == "pdfium":
                        text = primary.get(page, "")
                    elif engine == "pymupdf":
                        if notify:
                            notify("fallback", f"Checking native fallbacks for page {number}")
                        if reader:
                            text, blank = reader.read(pdf_path, page, number, "pymupdf")
                        else:
                            from .pdf_native import mupdf_page
                            with _PDFIUM_LOCK:
                                text, blank = mupdf_page(pdf_path, page)
                    elif engine == "pypdf":
                        if secondary is None:
                            from pypdf import PdfReader
                            secondary = PdfReader(resources.enter_context(open(pdf_path, "rb")))
                        text = secondary.pages[page].extract_text() or ""
                    else:
                        if poppler_pages is None:
                            ranged = subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", "-f", str(start_page_idx+1),
                                "-l", str(end_page_idx), os.path.abspath(pdf_path), "-"], capture_output=True, check=True,
                                timeout=20, encoding="utf-8").stdout.split("\f")
                            poppler_pages = ranged[:-1] if len(ranged) == end_page_idx-start_page_idx+1 and not ranged[-1].strip() else []
                        if poppler_pages:
                            text = poppler_pages[page-start_page_idx]
                        else:
                            command = ["pdftotext", "-layout", "-enc", "UTF-8", "-f", str(number),
                                       "-l", str(number), os.path.abspath(pdf_path), "-"]
                            text = subprocess.run(command, capture_output=True, check=True, timeout=20,
                                                  encoding="utf-8").stdout
                except (MemoryError, OSError, ImportError, subprocess.TimeoutExpired, IngestCancelled):
                    raise
                except subprocess.CalledProcessError as exc:
                    if exc.returncode in (1, 2, 3):
                        raise
                    logging.warning("%s could not decode page %d", engine, number)
                    continue
                except Exception as exc:
                    logging.warning("%s failed on page %d (%s)", engine, number, type(exc).__name__)
                    continue
                text = "\n".join(line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").strip("\f\n").split("\n"))
                score = _quality(text)
                if score > best_score:
                    best, best_score, selected = text, score, engine
                if score[0]:
                    break
            ocr_enabled = os.getenv("OCR_ENABLED", "false").lower() == "true"
            if ocr_enabled and not best_score[0] and not blank:
                pending_ocr.append(number)
                continue
            if selected:
                docs.append(Document(page_content=best, metadata={"source": pdf_path, "filename": filename,
                    "page": page, "page_label": number, "extraction_method": selected, "page_outcome": "native_extracted"}))
                logging.info("Page %d of %s: %s", number, filename, selected)
            elif blank:
                page_outcomes["blank"].append(number)
            else:
                page_outcomes["skipped"].append(number)
                page_outcomes["reason"] = "No readable text after native extraction and OCR" if ocr_enabled else SKIP_REASON
                logging.warning("%s: skipped page %d: %s", page_outcomes.get("filename", filename), number, SKIP_REASON)
                if notify:
                    notify("unextractable", f"No readable embedded text on page {number}")
    emit = getattr(_range_local,"emit_page",None)
    splitter = RecursiveCharacterTextSplitter(chunk_size=CHUNK_SIZE,chunk_overlap=CHUNK_OVERLAP,
                                             separators=["\n\n","\n","."," ",""])
    streamed_chunks = []
    cursor = start_page_idx+1
    received = set()
    def flush_ready():
        nonlocal cursor
        if not emit:
            return
        by_page = {d.metadata["page_label"]:d for d in docs}
        omitted = set(page_outcomes["blank"]+page_outcomes["skipped"]+page_outcomes.get("errors",[]))
        while cursor <= end_page_idx and (cursor in by_page or cursor in omitted):
            _raise_if_cancelled(cancel_event)
            if cursor in by_page:
                document = by_page[cursor]
                _write_range_fulltext([document],pdf_path,filename,fulltext_dir,cancel_event)
                chunks = splitter.split_documents([document])
                streamed_chunks.extend(chunks)
                emit(chunks)
            cursor += 1
    def receive(page_result):
        number = page_result["page_number"]
        if number in received:
            return
        received.add(number)
        if page_result["success"]:
            docs.append(Document(page_content=page_result["text"],metadata={
                "source":pdf_path,"filename":filename,"page":number-1,"page_label":number,
                "extraction_method":"paddleocr","ocr_confidence":page_result["confidence"],
                "ocr_warnings":page_result["warnings"],"ocr_model_tier":page_result["model_tier"],
                "page_outcome":page_result["outcome"]}))
        elif page_result["outcome"] == "extraction_error":
            page_outcomes.setdefault("errors",[]).append(number)
        else:
            page_outcomes["skipped"].append(number)
            page_outcomes["reason"] = "No readable text after native extraction and OCR"
        flush_ready()
    flush_ready()
    if pending_ocr:
        from .ocr_queue import recognize_range
        parent_id = getattr(_range_local,"parent_id",None)
        if not parent_id:
            raise RuntimeError("OCR requires an owned background ingestion job")
        result = recognize_range(parent_id,os.path.splitext(filename)[0],start_page_idx+1,end_page_idx,
                                 pending_ocr,cancel_event,notify,on_page=receive if emit else None)
        page_outcomes["range"] = {k:v for k,v in result.items() if k != "pages"}
        page_outcomes["ocr"] = result["pages"]
        for page_result in result["pages"]:
            receive(page_result)
    docs.sort(key=lambda d:d.metadata["page_label"])
    accounted = ([d.metadata["page_label"] for d in docs] + page_outcomes["blank"] +
                 page_outcomes["skipped"] + page_outcomes.get("errors", []))
    if len(accounted) != end_page_idx-start_page_idx or set(accounted) != set(range(start_page_idx+1,end_page_idx+1)):
        raise ValueError("PDF range contains duplicate or missing page outcomes")
    if not emit:
        _write_range_fulltext(docs, pdf_path, filename, fulltext_dir, cancel_event)
    if page_outcomes.get("ocr"):
        target = fulltext_dir or FULLTEXT_DIR
        for result in page_outcomes["ocr"]:
            with open(os.path.join(target, f"{_safe_key(filename)}__p{result['page_number']}.ocr.json"), "w", encoding="utf8") as stream:
                json.dump(result, stream, ensure_ascii=False)

    if not docs:
        logging.info("[INGEST] No usable text from %s (range %d-%d), skipping.", filename, start_page_idx + 1, end_page_idx)
        return []


    try:
        _raise_if_cancelled(cancel_event)
        chunks = streamed_chunks if emit else splitter.split_documents(docs)
        logging.info("[INGEST] → %d chunks from %s (range %d-%d)", len(chunks), filename, start_page_idx + 1, end_page_idx)
        for c in chunks:
            if not isinstance(c.metadata, dict):
                c.metadata = {}
            c.metadata.setdefault("filename", filename)
            c.metadata.setdefault("source", pdf_path)
    except IngestCancelled:
        raise
    except Exception:
        raise RuntimeError(f"Chunking failed on pages {start_page_idx+1}-{end_page_idx}")

    return chunks

# =========================================================
# PDF → CHUNKS
# =========================================================
def process_pdf(
    pdf_path: str,
    progress_cb: Optional[Callable[[int, str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    fulltext_dir: Optional[str] = None,
    start_page_idx: int = 0,
    end_page_idx: Optional[int] = None,
    page_outcomes=None,
) -> List[Document]:
    end = end_page_idx if end_page_idx is not None else get_pdf_page_count(pdf_path)
    return process_pdf_range(pdf_path, start_page_idx, end, cancel_event, fulltext_dir, page_outcomes)


def extract_pdf_task(path: str):
    return path, process_pdf(path, progress_cb=None, cancel_event=None)

def _batch_iterable(iterable, batch_size):
    source = iter(iterable)
    while batch := list(islice(source, batch_size)):
        yield batch


def _embed_documents_parallel(
    docs: List[Document],
    embeddings,
    progress_cb: Optional[Callable[[int, str], None]],
    cancel_event: Optional[threading.Event],
) -> FAISS:
    def check():
        _raise_if_cancelled(cancel_event)

    def embed(batch):
        check()
        texts = [d.page_content for d in batch]
        started = time.monotonic()
        vectors = np.asarray(embeddings.embed_documents(texts), dtype=np.float32)
        elapsed = time.monotonic()-started
        if (vectors.ndim != 2 or vectors.shape[0] != len(batch) or not vectors.shape[1]
                or not np.isfinite(vectors).all()):
            raise ValueError("Invalid vector count, dimensions or numerical values")
        return batch, vectors, elapsed

    store = None
    width = None
    embedded = 0
    batches = _batch_iterable(docs, EMBEDDING_BATCH_SIZE)
    try:
        with ThreadPoolExecutor(max_workers=MAX_EMBEDDING_CONCURRENCY) as pool:
            for batch, matrix, elapsed in ordered_window(pool,embed,batches,MAX_EMBEDDING_CONCURRENCY,check):
                if progress_cb:
                    progress_cb.embedding_seconds = getattr(progress_cb,"embedding_seconds",0)+elapsed
                if width is not None and matrix.shape[1] != width:
                    raise ValueError("Embedding dimension changed between batches")
                width = matrix.shape[1]
                ids = [d.metadata["doc_id"] for d in batch]
                pairs = list(zip((d.page_content for d in batch), matrix))
                metadatas = [d.metadata for d in batch]
                if store is None:
                    store = FAISS.from_embeddings(pairs,embeddings,metadatas=metadatas,ids=ids)
                else:
                    store.add_embeddings(pairs,metadatas=metadatas,ids=ids)
                embedded += len(batch)
                if progress_cb:
                    progress_cb(embedded)
    finally:
        close = getattr(docs,"close",None)
        if close:
            close()
    if store is None:
        raise ValueError("No chunks produced from the supplied PDFs")
    return store


# =========================================================
# VECTORSTORE CREATION
# =========================================================
def manifest_documents(store):
    docs = {}
    for pos, chunk_id in sorted(store.index_to_docstore_id.items()):
        md = store.docstore.search(chunk_id).metadata
        if md.get("doc_id") != chunk_id or md["global_sequence"] != pos:
            raise ValueError("Vector metadata position or identity mismatch")
        entry = docs.setdefault(
            md["document_id"], {"chunks": [], "vector_positions": [], "pages": set()}
        )
        entry["chunks"].append(chunk_id)
        entry["vector_positions"].append(pos)
        entry["pages"].add(md["page_key"])
    for entry in docs.values():
        entry["pages"] = sorted(entry["pages"])
    if sum(len(e["chunks"]) for e in docs.values()) != store.index.ntotal:
        raise ValueError("FAISS manifest count mismatch")
    return docs


def commit_owned_index(owner, base, staged, fulltext, store, new_ids=(), page_reports=None):
    from . import auth_core as db, library

    entries = manifest_documents(store)
    manifest = {"documents": entries, "embed_model": EMBED_MODEL}
    manifest_bytes = len(
        json.dumps(
            {**manifest, "path": "index-" + "0" * 32, "chunks": store.index.ntotal}
        ).encode()
    )
    index_bytes = manifest_bytes + sum(
        os.path.getsize(os.path.join(staged, n)) for n in os.listdir(staged)
    )
    remaining = index_bytes
    previous_manifest = os.path.join(base, "manifest.json")
    prior_bytes = None
    if os.path.exists(previous_manifest):
        with open(previous_manifest, "rb") as stream:
            prior_bytes = stream.read()
    published = False
    try:
        with db._connect() as conn:
            library.quota_lock(conn)
            for i, (doc_id, entry) in enumerate(entries.items()):
                n = len(entry["chunks"])
                share = (
                    remaining
                    if i == len(entries) - 1
                    else index_bytes * n // store.index.ntotal
                )
                remaining -= share
                text_bytes = sum(
                    os.path.getsize(os.path.join(fulltext, p + ".txt"))
                    for p in entry["pages"]
                )
                from pathlib import Path
                text_bytes += sum(p.stat().st_size for p in Path(fulltext).glob(doc_id + ".pdf__p*.ocr.json"))
                extra = share + text_bytes
                changed = library.execute(
                    conn,
                    """UPDATE documents SET chunks=?,embeddings=?,reserved_bytes=0,
                    storage_bytes=size_bytes+? WHERE id=? AND user_id=?""",
                    (n, n, extra, doc_id, owner),
                )
                if changed.rowcount != 1:
                    raise ValueError("Index document missing from library")
            for doc_id in new_ids:
                library.execute(
                    conn,
                    "UPDATE documents SET temp_reserved=0 WHERE user_id=? AND id=?",
                    (owner, doc_id),
                )
            for doc_id, report in (page_reports or {}).items():
                library.execute(conn, "UPDATE documents SET skipped_pages=?,extraction_summary=? WHERE user_id=? AND id=?",
                                (json.dumps(report["skipped"]), json.dumps(report), owner, doc_id))
                if doc_id not in new_ids:
                    library.execute(conn, """UPDATE documents SET status='error',reserved_bytes=0,temp_reserved=0
                                    WHERE user_id=? AND id=?""", (owner, doc_id))
            if new_ids:
                library.enforce_limits(conn, owner)
            publish_collection(base, staged, manifest, store.index.ntotal)
            published = True
            stamp = int(time.time())
            for doc_id in new_ids:
                library.execute(
                    conn,
                    "UPDATE documents SET indexed_at=?,index_expires_at=?,status='completed' WHERE user_id=? AND id=?",
                    (
                        stamp,
                        stamp + int(os.getenv("INDEX_TTL_SECONDS", 7200)),
                        owner,
                        doc_id,
                    ),
                )
    except Exception:
        if published:
            failed = rc.collection_index(owner)
            if prior_bytes is None:
                os.unlink(previous_manifest)
            else:
                rollback = previous_manifest + ".rollback"
                with open(rollback, "wb") as out:
                    out.write(prior_bytes)
                os.replace(rollback, previous_manifest)
            _remove_tree(failed)
        raise


def publish_collection(base, staged, manifest, count):
    generation = "index-" + uuid.uuid4().hex
    index_path = os.path.join(base, generation)
    os.replace(staged, index_path)
    tmp = os.path.join(base, generation + ".json")
    try:
        with open(tmp, "w", encoding="utf-8") as out:
            json.dump({**manifest, "path": generation, "chunks": count}, out)
        os.replace(tmp, os.path.join(base, "manifest.json"))
    except Exception:
        _remove_tree(index_path)
        _remove_tree(tmp)
        raise


def create_vector_store(
    pdf_paths: List[str],
    progress_cb: Optional[Callable[[int, str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    owner=None,
    documents=None,
    job_id=None,
) -> IngestResult:
    base = rc.collection_root(owner) if owner else DB_FAISS_BASE
    documents = documents or {}
    started = time.perf_counter()
    staging_root: Optional[str] = None
    INGEST_ACTIVE_JOBS.inc()
    try:
        if not pdf_paths:
            logging.warning("[INGEST] No PDF paths given.")
            INGEST_JOBS_TOTAL.labels("empty").inc()
            return IngestResult(
                success=False,
                processed_pages=0,
                total_pages=0,
                processed_chunks=0,
                embedded_chunks=0,
                failed_batches=["No PDF paths provided."]
            )
        missing_paths = [p for p in pdf_paths if not p or not os.path.isfile(p)]
        if missing_paths:
            logging.error("[INGEST] Missing PDF path(s): %s", missing_paths)
            INGEST_JOBS_TOTAL.labels("missing_file").inc()
            return IngestResult(
                success=False,
                processed_pages=0,
                total_pages=0,
                processed_chunks=0,
                embedded_chunks=0,
                failed_batches=[f"Missing file: {p}" for p in missing_paths]
            )
        INGEST_PDFS_TOTAL.inc(len(pdf_paths))

        if progress_cb:
            progress_cb(5, "Starting ingestion...")

        os.makedirs(base, exist_ok=True)
        staging_root = os.path.join(
            base,
            f"staging-{job_id or 'local'}-{time.time_ns()}-{os.getpid()}-{threading.get_ident()}",
        )
        os.makedirs(staging_root, exist_ok=False)
        staged_db_path = os.path.join(staging_root, "db_faiss")
        staged_fulltext_dir = os.path.join(staging_root, "fulltext")
        os.makedirs(staged_fulltext_dir, exist_ok=True)

        if progress_cb:
            progress_cb(10, "Extracting text from PDFs in parallel...")

        logging.info("[INGEST] Loading embeddings: %s", EMBED_MODEL)
        embeddings = rc.Resources.embeddings()

        # Build global batch schedule across all PDFs
        all_batches = []
        total_pages = 0
        ocr_enabled = os.getenv("OCR_ENABLED", "false").lower() == "true"
        range_size = max(1,int(os.getenv("OCR_PAGE_RANGE_SIZE", os.getenv("OCR_RANGE_SIZE", "10")))) if ocr_enabled else PAGE_BATCH_SIZE
        range_limit = max(1,int(os.getenv("OCR_MAX_IN_FLIGHT_RANGES", "2"))) if ocr_enabled else MAX_CONCURRENT_BATCHES
        
        pdf_page_counts = {}
        for pdf_index, path in enumerate(pdf_paths):
            cnt = get_pdf_page_count(path)
            if cnt <= 0 or cnt > int(os.getenv("MAX_PDF_PAGES", MAX_PDF_PAGES)):
                raise ValueError(f"{os.path.basename(path)}: invalid or excessive page count ({cnt})")
            pdf_page_counts[path] = cnt
            total_pages += cnt
            
            # Slice into batches
            num_batches = (cnt + range_size - 1) // range_size
            for b_idx in range(num_batches):
                start_page = b_idx * range_size
                end_page = min(start_page + range_size, cnt)
                all_batches.append({
                    "pdf_index": pdf_index,
                    "pdf_path": path,
                    "filename": os.path.basename(path),
                    "start_page_idx": start_page,
                    "end_page_idx": end_page,
                    "batch_idx": b_idx,
                })

        if total_pages == 0:
            logging.error("[INGEST] Total pages across all PDFs is 0.")
            INGEST_JOBS_TOTAL.labels("no_pages").inc()
            return IngestResult(
                success=False,
                processed_pages=0,
                total_pages=0,
                processed_chunks=0,
                embedded_chunks=0,
                failed_batches=["All PDFs had 0 pages or could not be read."]
            )

        processed_pages = 0
        indexed_chunks = 0
        embedded_chunks = 0
        failed_batches = []
        counters = dict(native_pages=0, ocr_attempted_pages=0, ocr_recovered_pages=0, low_confidence_pages=0,
                        extracted_pages=0, blank_pages=0, skipped_page_count=0, failed_pages=0)
        clock_lock = threading.Lock()
        last_pct = 10

        def report(stage, detail, percent):
            nonlocal last_pct
            if progress_cb:
                with clock_lock:
                    last_pct = max(last_pct, percent)
                    if hasattr(progress_cb, "counts"):
                        progress_cb.counts(stage, last_pct, detail, dict(counters, processed_pages=processed_pages,
                            total_pages=total_pages, processed_chunks=indexed_chunks, embedded_chunks=embedded_chunks,
                            total_chunks=indexed_chunks if processed_pages == total_pages else None))
                    else:
                        progress_cb(last_pct, detail)

        workers = min(range_limit if ocr_enabled else INGEST_MAX_WORKERS, range_limit, len(all_batches))
        def _process_batch_task(info):
            start, end = info["start_page_idx"], info["end_page_idx"]
            _range_local.reader = readers if workers > 1 else None
            _range_local.parent_id = job_id
            _range_local.emit_page = info.get("emit_page")
            class BatchCancel:
                def is_set(self):
                    return (cancel_event is not None and cancel_event.is_set()) or info.get("stream_canceled",lambda:False)()
            batch_cancel = BatchCancel()
            _range_local.notify = lambda stage, detail: report(stage, detail, last_pct)
            try:
                _raise_if_cancelled(cancel_event)
                report("extracting", f"Extracting native text from pages {start+1}–{end}", last_pct)
                outcomes = {"blank": [], "skipped": [], "filename": documents.get(info["pdf_path"], info["filename"])}
                chunks = process_pdf(pdf_path=info["pdf_path"],start_page_idx=start,end_page_idx=end,
                                     cancel_event=batch_cancel,fulltext_dir=staged_fulltext_dir,page_outcomes=outcomes)
                report("text_validation", f"Validated pages {start+1}–{end}", last_pct)
                extracted = sorted({c.metadata.get("page_label") or int(c.metadata.get("page", 0)) + 1 for c in chunks})
                return info, chunks, extracted, outcomes
            except IngestCancelled:
                raise
            except Exception as exc:
                raise ValueError(f'{info["filename"]}, pages {start+1}-{end}: {exc}') from exc
            finally:
                _range_local.reader = _range_local.notify = _range_local.parent_id = _range_local.emit_page = None

        page_offsets = {}
        def _prepare_doc(c: Document, seq: int):
            _raise_if_cancelled(cancel_event)
            metadata = c.metadata or {}
            page = metadata.get("page", "?")
            filename = metadata.get("filename") or os.path.basename(metadata.get("source", ""))
            source = pdf_paths[metadata["pdf_index"]]
            document_id = os.path.splitext(os.path.basename(source))[0] if owner else filename
            original = documents.get(source, filename)
            number = int(metadata.get("page_label") or int(metadata.get("page", 0)) + 1)
            key = (document_id, number)
            offset = page_offsets.get(key, 0)
            page_offsets[key] = offset + 1
            doc_id = f"{document_id}:p{number}:c{offset}"
            metadata.update(document_id=document_id, original_filename=original, filename=original,
                            global_sequence=seq, chunk_index=offset, page_number=number,
                            user_id=owner, collection_id=owner, source=source,
                            content_hash=hashlib.sha256(c.page_content.encode()).hexdigest())

            page_key = metadata.get("page_key") or f"{_safe_key(filename)}__p{metadata.get('page_label') or metadata.get('page') or '?'}"
            full_text = c.page_content or ""
            page_key = _safe_fulltext_key(page_key)
            full_path = os.path.join(staged_fulltext_dir, f"{page_key}.txt")
            try:
                if not os.path.exists(full_path):
                    with open(full_path, "w", encoding="utf-8") as f:
                        f.write(full_text)
            except OSError as exc:
                raise IOError(f"Failed writing fulltext for {doc_id}") from exc

            snippet = full_text
            idx_meta: Dict[str, Any] = dict(metadata)
            idx_meta["doc_id"] = doc_id
            idx_meta["page_key"] = page_key
            if owner:
                idx_meta["fulltext_path"] = os.path.join(base, "fulltext", page_key + ".txt")
            idx_meta.setdefault("page_label", metadata.get("page_label") or rc.display_page(metadata.get("page"), metadata))
            idx_meta.setdefault("filename", filename)
            return seq, Document(page_content=snippet if snippet else " ", metadata=idx_meta)

        reports = [{"filename": documents.get(p, os.path.basename(p)), "total_pages": pdf_page_counts[p],
                    "extracted_pages": 0, "native_pages": 0, "ocr_attempted_pages": 0,
                    "ocr_recovered_pages": 0, "low_confidence_pages": [], "warnings": [],
                    "blank_pages": [], "skipped": [], "error_pages": [], "ocr_ranges": []} for p in pdf_paths]
        def result_metadata():
            return dict(file_outcomes=reports, skipped_pages=[
                {"filename": r["filename"], "pages": r["skipped"], "reason": r["reason"]}
                for r in reports if r["skipped"]
            ])
        seen_docs = set()
        def prepared_chunks():
            nonlocal processed_pages, indexed_chunks
            check = lambda: _raise_if_cancelled(cancel_event)
            coordinator = streamed_ordered_window if ocr_enabled else ordered_window
            results = coordinator(pool, _process_batch_task, all_batches, range_limit, check)
            try:
                for info, chunks, extracted, outcomes in results:
                    index = info["pdf_index"]
                    if outcomes is not None:
                        record = reports[index]
                        record["skipped"].extend(outcomes["skipped"])
                        record["error_pages"].extend(outcomes.get("errors", []))
                        if "range" in outcomes:
                            record["ocr_ranges"].append(outcomes["range"])
                        if outcomes["skipped"]:
                            record["reason"] = outcomes["reason"]
                        record["blank_pages"].extend(outcomes["blank"])
                        record["extracted_pages"] += len(extracted)
                        count = info["end_page_idx"] - info["start_page_idx"]
                        counters["blank_pages"] += len(outcomes["blank"])
                        counters["skipped_page_count"] += len(outcomes["skipped"])
                        ocr = outcomes.get("ocr", [])
                        recovered = sum(r["success"] for r in ocr)
                        low = [r["page_number"] for r in ocr if r["outcome"] == "low_confidence"]
                        counters["native_pages"] += len(extracted) - recovered
                        counters["ocr_attempted_pages"] += len(ocr)
                        counters["ocr_recovered_pages"] += recovered
                        counters["low_confidence_pages"] += len(low)
                        counters["failed_pages"] += sum(r["outcome"] == "extraction_error" for r in ocr)
                        record["native_pages"] += len(extracted) - recovered
                        record["ocr_attempted_pages"] += len(ocr)
                        record["ocr_recovered_pages"] += recovered
                        record["low_confidence_pages"].extend(low)
                        record["warnings"].extend({"page":r["page_number"],"warnings":r["warnings"]} for r in ocr if r["warnings"])
                        counters["extracted_pages"] += len(extracted)
                        processed_pages += count
                        report("chunking",f"Checked {processed_pages} / {total_pages} pages",10+int(60*processed_pages/total_pages))
                    for chunk in chunks:
                        seen_docs.add(index)
                        chunk.metadata.update(pdf_index=index,batch_index=info["batch_idx"])
                        _, prepared = _prepare_doc(chunk,indexed_chunks)
                        indexed_chunks += 1
                        yield prepared
            finally:
                results.close()
            if not seen_docs:
                raise ValueError("No usable text was found in the submitted PDFs. Pages are blank or lack readable embedded text.")

        def embedded(n):
            nonlocal embedded_chunks
            embedded_chunks = n
            pct = 70 + int(18*n/max(indexed_chunks,1)) if processed_pages==total_pages else last_pct
            report("embedding",f"Generated {n} embeddings",pct)

        with NativeReaders(max_readers=2 if ocr_enabled else None) as readers, ThreadPoolExecutor(max_workers=workers) as pool:
            faiss_store = _embed_documents_parallel(prepared_chunks(),embeddings,embedded,cancel_event)
        if embedded_chunks != indexed_chunks:
            raise ValueError("Incomplete embedding stream")
        if progress_cb:
            progress_cb(90, "Waiting for index commit lock...")

        with CrossProcessFileLock(os.path.join(base, ".ingest.lock") if owner else INGEST_LOCK_PATH):
            _raise_if_cancelled(cancel_event)
            publication_started = time.monotonic()

            # Save FAISS
            try:
                _raise_if_cancelled(cancel_event)
                logging.info("[INGEST] Saving staged FAISS to %s", staged_db_path)
                os.makedirs(staged_db_path, exist_ok=True)
                previous = rc.collection_index(owner) if owner else None
                if previous:
                    with open(os.path.join(base,"manifest.json"),encoding="utf8") as stream:
                        if json.load(stream).get("embed_model") != EMBED_MODEL:
                            raise ValueError("Existing index uses a different embedding model")
                    prior = FAISS.load_local(previous, embeddings, allow_dangerous_deserialization=True)
                    replacing = {os.path.splitext(os.path.basename(p))[0] for i,p in enumerate(pdf_paths) if i in seen_docs}
                    duplicates = [key for key in prior.index_to_docstore_id.values()
                                  if prior.docstore.search(key).metadata.get("document_id") in replacing]
                    if duplicates:
                        prior.delete(sorted(duplicates))
                    prior.merge_from(faiss_store)
                    faiss_store = prior
                if owner:
                    for position,key in faiss_store.index_to_docstore_id.items():
                        faiss_store.docstore.search(key).metadata["global_sequence"] = position
                faiss_store.save_local(staged_db_path)
                if owner:
                    report("validating","Validating staged FAISS index",93)
                    verified = FAISS.load_local(staged_db_path, embeddings, allow_dangerous_deserialization=True)
                    if verified.index.ntotal != len(verified.index_to_docstore_id) or not verified.index.ntotal:
                        raise ValueError("Staged index failed validation")
            except IngestCancelled:
                raise
            except Exception:
                logging.exception("[INGEST] Failed saving FAISS store")
                INGEST_JOBS_TOTAL.labels("save_error").inc()
                return IngestResult(
                    success=False,
                    processed_pages=processed_pages,
                    total_pages=total_pages,
                    processed_chunks=indexed_chunks,
                    embedded_chunks=indexed_chunks,
                    failed_batches=failed_batches + ["Failed saving FAISS store."]
                )

            try:
                files = os.listdir(staged_db_path)
                if not files:
                    logging.error("[INGEST] FAISS directory empty at %s", staged_db_path)
                    INGEST_JOBS_TOTAL.labels("empty_index").inc()
                    return IngestResult(
                        success=False,
                        processed_pages=processed_pages,
                        total_pages=total_pages,
                        processed_chunks=indexed_chunks,
                        embedded_chunks=indexed_chunks,
                        failed_batches=failed_batches + ["FAISS directory was empty after save."]
                    )
                logging.info("[INGEST] FAISS saved. Sample files: %s", files[:10])
            except Exception:
                logging.exception("[INGEST] Could not list FAISS directory")
                INGEST_JOBS_TOTAL.labels("list_error").inc()
                return IngestResult(
                    success=False,
                    processed_pages=processed_pages,
                    total_pages=total_pages,
                    processed_chunks=indexed_chunks,
                    embedded_chunks=indexed_chunks,
                    failed_batches=failed_batches + ["Could not list FAISS directory."]
                )

            # Manifest
            try:
                manifest = {
                    "path": _portable_path(DB_FAISS_PATH),
                    "chunks": indexed_chunks,
                    "pdf_count": len(pdf_paths),
                    "embed_model": EMBED_MODEL,
                    "embed_batch_size": EMBEDDING_BATCH_SIZE,
                    "embed_index_workers": MAX_EMBEDDING_CONCURRENCY,
                    "ingest_workers": MAX_CONCURRENT_BATCHES,
                    "fulltext_dir": _portable_path(FULLTEXT_DIR),
                    "index_type": "flat",
                    "created_at": int(time.time()),
                }
                _raise_if_cancelled(cancel_event)
                if owner:
                    report("publishing", "Publishing validated index", 96)
                    if hasattr(cancel_event, "begin_commit") and not cancel_event.begin_commit():
                        raise IngestCancelled()
                    fulltext = os.path.join(base, "fulltext")
                    os.makedirs(fulltext, exist_ok=True)
                    moved = []
                    try:
                        for name in os.listdir(staged_fulltext_dir):
                            target = os.path.join(fulltext,name)
                            if not os.path.exists(target):
                                os.replace(os.path.join(staged_fulltext_dir,name),target)
                                moved.append(target)
                        new_ids = {os.path.splitext(os.path.basename(p))[0] for i,p in enumerate(pdf_paths) if i in seen_docs}
                        page_reports = {os.path.splitext(os.path.basename(p))[0]: reports[i] for i,p in enumerate(pdf_paths)}
                        commit_owned_index(owner,base,staged_db_path,fulltext,verified,new_ids,page_reports)
                    except Exception:
                        for target in moved:
                            os.remove(target)
                        raise
                    if previous:
                        _remove_tree(previous)
                else:
                    _commit_staged_store(staged_db_path, staged_fulltext_dir, manifest)
                logging.info("[INGEST] Manifest written to %s", MANIFEST_PATH)

                try:
                    with rc.Resources._lock:
                        rc.Resources._vs = None
                        rc.Resources._vs_signature = None
                except Exception:
                    logging.exception("[INGEST] Failed to invalidate in-memory vectorstore")
                try:
                    rc.clear_fulltext_cache()
                except Exception:
                    logging.exception("[INGEST] Failed to clear fulltext cache")

                if RAG_WARMUP_ON_INGEST and not owner:
                    def _warm():
                        try:
                            rc.warmup_resources(load_llm=False)
                        except Exception:
                            logging.exception("[INGEST] Warmup failed after manifest")
                    threading.Thread(target=_warm, daemon=True).start()
                else:
                    logging.info("[INGEST] Skipping warmup after ingest.")

            except IngestCancelled:
                raise
            except Exception as exc:
                logging.exception("[INGEST] Failed writing manifest")
                INGEST_JOBS_TOTAL.labels("manifest_error").inc()
                return IngestResult(
                    success=False,
                    processed_pages=processed_pages,
                    total_pages=total_pages,
                    processed_chunks=indexed_chunks,
                    embedded_chunks=indexed_chunks,
                    failed_batches=failed_batches + [getattr(exc,"detail","Failed writing manifest.")]
                )

            if progress_cb:
                progress_cb(95, "FAISS saved. Finalizing...")

            INGEST_CHUNKS_TOTAL.inc(indexed_chunks)
            INGEST_JOBS_TOTAL.labels("success").inc()
            INGEST_LAST_SUCCESS.set_to_current_time()
            logging.info("[INGEST] Ingestion finished successfully.")
            return IngestResult(
                **counters, **result_metadata(),
                published_monotonic=time.monotonic(),
                embedding_seconds=getattr(embedded,"embedding_seconds",0),
                faiss_publication_seconds=time.monotonic()-publication_started,
                success=(len(failed_batches) == 0),
                processed_pages=processed_pages,
                total_pages=total_pages,
                processed_chunks=indexed_chunks,
                embedded_chunks=indexed_chunks,
                failed_batches=failed_batches
            )

    except IngestCancelled:
        logging.info("[INGEST] Ingestion canceled.")
        INGEST_JOBS_TOTAL.labels("canceled").inc()
        return IngestResult(
            success=False,
            processed_pages=processed_pages if 'processed_pages' in locals() else 0,
            total_pages=total_pages if 'total_pages' in locals() else 0,
            processed_chunks=indexed_chunks if 'indexed_chunks' in locals() else 0,
            embedded_chunks=embedded_chunks if 'embedded_chunks' in locals() else 0,
            failed_batches=failed_batches if 'failed_batches' in locals() else [],
            canceled=True
        )
    except Exception as e:
        logging.exception("[INGEST] Unexpected failure in create_vector_store")
        INGEST_JOBS_TOTAL.labels("error").inc()
        return IngestResult(
            success=False,
            processed_pages=processed_pages if 'processed_pages' in locals() else 0,
            total_pages=total_pages if 'total_pages' in locals() else 0,
            processed_chunks=indexed_chunks if 'indexed_chunks' in locals() else 0,
            embedded_chunks=embedded_chunks if 'embedded_chunks' in locals() else 0,
            **(counters if "counters" in locals() else {}),
            **(result_metadata() if "reports" in locals() else {}),
            failed_batches=(failed_batches if 'failed_batches' in locals() else []) + [str(e)]
        )
    finally:
        if staging_root:
            _remove_tree(staging_root)
        INGEST_DURATION.observe(time.perf_counter() - started)
        INGEST_ACTIVE_JOBS.dec()
