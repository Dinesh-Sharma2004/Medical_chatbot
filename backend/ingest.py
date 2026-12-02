# ingest.py — PDF → Chunks → Embeddings → FAISS store (Docker-safe)

import os
import shutil
import hashlib
import uuid
import json
import logging
import math
from itertools import islice
from .batch_pipeline import NativeReaders, ordered_window
from collections import deque
from contextlib import ExitStack, contextmanager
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

# Optional OCR
_ocr_err = None
try:
    from pdf2image import convert_from_path
    OCR_AVAILABLE = True
except Exception as e:
    OCR_AVAILABLE = False
    _ocr_err = e

_rapidocr_err = None
try:
    from rapidocr_onnxruntime import RapidOCR
    RAPIDOCR_AVAILABLE = True
except Exception as e:
    RAPIDOCR_AVAILABLE = False
    _rapidocr_err = e

_pdfium_err = None
try:
    import pypdfium2 as pdfium
    PDFIUM_AVAILABLE = True
except Exception as e:
    PDFIUM_AVAILABLE = False
    _pdfium_err = e

_OCR_LOCK = threading.Lock()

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
# OCR
# =========================================================
class NoRecognizedText(ValueError):
    pass


# A full-size scan may use the whole pixel budget. Small pages can share it.
_ocr_capacity = threading.Condition()
_active_pixels = 0


@contextmanager
def _ocr_raster_slot(pixels, cancel_event):
    global _active_pixels
    limit = max(1, int(os.getenv("OCR_PARALLEL_PIXEL_BUDGET", 4000000)))
    charge = min(limit, max(1, math.ceil(pixels)))
    with _ocr_capacity:
        while _active_pixels + charge > limit:
            _raise_if_cancelled(cancel_event)
            _ocr_capacity.wait(timeout=0.25)
        _raise_if_cancelled(cancel_event)
        _active_pixels += charge
    try:
        yield
    finally:
        with _ocr_capacity:
            _active_pixels -= charge
            _ocr_capacity.notify_all()


def _page_area(page):
    return abs(float(page.mediabox.width) * float(page.mediabox.height)) * float(page.user_unit)**2


def ocr_pdf(
    pdf_path: str,
    first_page: int = 1,
    last_page: Optional[int] = None,
    progress_cb: Optional[Callable[[int, str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    *, page_area=None,
) -> List[Document]:
    if not OCR_AVAILABLE or not RAPIDOCR_AVAILABLE:
        raise RuntimeError(f"OCR unavailable on page {first_page}")
    result = []
    for number in range(first_page, (last_page or get_pdf_page_count(pdf_path)) + 1):
        _raise_if_cancelled(cancel_event)
        dpi = max(1,int(os.getenv("OCR_DPI",200)))
        # Reject an oversized raster before Poppler allocates it; preserve requested DPI.
        area = page_area
        if area is None:
            from pypdf import PdfReader
            with open(pdf_path, "rb") as stream:
                area = _page_area(PdfReader(stream).pages[number-1])
        if area * (dpi / 72)**2 > int(os.getenv("OCR_MAX_PIXELS",25000000)):
            raise ValueError(f"Page {number} exceeds the OCR raster memory limit")
        with _ocr_raster_slot(area * (dpi / 72)**2, cancel_event):
            images = convert_from_path(pdf_path, first_page=number, last_page=number,dpi=dpi,thread_count=1)
            try:
                if len(images) != 1:
                    raise RuntimeError(f"Could not rasterize page {number}")
                pixels = np.asarray(images[0])
                if pixels.min() >= 250:
                    continue
                if not hasattr(_ocr_local, "engine"):
                    import cv2
                    cv2.setNumThreads(1)
                    # RapidOCR 1.2.3 constructs SessionOptions internally. Limit only its
                    # local factory during construction; FastEmbed uses its own ONNX binding.
                    from rapidocr_onnxruntime import utils as ocr_utils
                    from onnxruntime import SessionOptions
                    def session_options():
                        options = SessionOptions()
                        options.intra_op_num_threads = max(1,int(os.getenv("OCR_INTRA_OP_THREADS",1)))
                        options.inter_op_num_threads = max(1,int(os.getenv("OCR_INTER_OP_THREADS",1)))
                        return options
                    with _OCR_LOCK:
                        previous = ocr_utils.SessionOptions
                        try:
                            ocr_utils.SessionOptions = session_options
                            _ocr_local.engine = RapidOCR()
                        finally:
                            ocr_utils.SessionOptions = previous
                lines, _ = _ocr_local.engine(pixels)
                text = "\n".join(str(line[1]) for line in lines or [] if line[1]).strip()
                if text:
                    result.append(Document(page_content=text,metadata={"source":pdf_path,"filename":os.path.basename(pdf_path),
                        "page":number-1,"page_label":number,"ocr":True}))
                else:
                    raise NoRecognizedText(f"No readable text on nonblank page {number}")
            finally:
                for image in images:
                    image.close()
    return result


_ocr_local = threading.local()
OCR_MAX_WORKERS = max(1, int(os.getenv("OCR_MAX_WORKERS", 1)))
_ocr_pool = ThreadPoolExecutor(max_workers=OCR_MAX_WORKERS,
                               thread_name_prefix="pdf-ocr")
_range_local = threading.local()


def _quality(text):
    stripped = "".join(text.split())
    usable = sum(ch.isalnum() for ch in stripped)
    ratio = usable / max(1,len(stripped))
    bad = text.count("\ufffd") / max(1,len(stripped))
    sufficient = (usable >= int(os.getenv("PDF_MIN_TEXT_CHARS",12))
                  and len(text.split()) >= int(os.getenv("PDF_MIN_TEXT_WORDS",2))
                  and ratio >= float(os.getenv("PDF_MIN_ALNUM_RATIO",0.35))
                  and bad <= float(os.getenv("PDF_MAX_REPLACEMENT_RATIO",0.02)))
    return sufficient, usable * (1-bad) * ratio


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
    by_page = {d.metadata["page"]: d for d in native}
    pending = deque()
    stats = getattr(_range_local, "stats", None)
    notify = getattr(_range_local, "notify", None)

    def collect():
        page, future = pending.popleft()
        current = by_page.get(page)
        try:
            candidates = future.result()
        except NoRecognizedText:
            if not current or not any(ch.isalnum() for ch in current.page_content):
                if stats is not None:
                    stats["failed_pages"] += 1
                raise
            candidates = []
        except IngestCancelled:
            raise
        except Exception as exc:
            if stats is not None:
                stats["failed_pages"] += 1
            raise ValueError(f"OCR failed on page {page+1}: {exc}") from exc
        if stats is not None:
            stats["ocr_completed"] += 1
        for candidate in candidates:
            if not current or _quality(candidate.page_content) > _quality(current.page_content):
                by_page[page] = candidate

    try:
        with ExitStack() as resources:
            fallback = None
            for page in range(start_page_idx, end_page_idx):
                _raise_if_cancelled(cancel_event)
                current = by_page.get(page)
                if current and _quality(current.page_content)[0]:
                    continue
                # This reader belongs to the range thread. OCR receives scalar dimensions only.
                from pypdf import PdfReader
                if fallback is None:
                    fallback = PdfReader(resources.enter_context(open(pdf_path, "rb")))
                fallback_page = fallback.pages[page]
                area = _page_area(fallback_page)
                try:
                    text = fallback_page.extract_text() or ""
                except Exception:
                    logging.warning("Secondary extraction failed on page %d; trying OCR", page + 1)
                    text = ""
                if text.strip() and (not current or _quality(text) > _quality(current.page_content)):
                    current = by_page[page] = Document(page_content=text,metadata={
                        "source":pdf_path, "filename":filename, "page":page, "page_label":page+1,
                    })
                if current and _quality(current.page_content)[0]:
                    continue
                if len(pending) >= OCR_MAX_WORKERS:
                    collect()
                _raise_if_cancelled(cancel_event)
                if stats is not None:
                    stats["ocr_requested"] += 1
                if notify:
                    notify(page + 1)
                pending.append((page,_ocr_pool.submit(ocr_pdf,pdf_path,page+1,page+1,None,
                                                      cancel_event,page_area=area)))
            while pending:
                _raise_if_cancelled(cancel_event)
                collect()
    finally:
        # The pool is shared across ranges. Drain only this range's running tasks.
        for _, future in pending:
            future.cancel()
        if pending:
            from concurrent.futures import wait
            wait([future for _, future in pending])
    docs = [by_page[p] for p in sorted(by_page)]
    for d in docs:
        d.page_content = d.page_content.replace("\r\n","\n").replace("\r","\n")
    _write_range_fulltext(docs, pdf_path, filename, fulltext_dir, cancel_event)

    if not docs:
        logging.error("[INGEST] No usable text from %s (range %d-%d), skipping.", filename, start_page_idx + 1, end_page_idx)
        return []

    splitter = RecursiveCharacterTextSplitter(
        chunk_size=CHUNK_SIZE,
        chunk_overlap=CHUNK_OVERLAP,
        separators=["\n\n", "\n", ".", " ", ""],
    )

    try:
        _raise_if_cancelled(cancel_event)
        chunks = splitter.split_documents(docs)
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
) -> List[Document]:
    end = end_page_idx if end_page_idx is not None else get_pdf_page_count(pdf_path)
    return process_pdf_range(pdf_path, start_page_idx, end, cancel_event, fulltext_dir)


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
        vectors = np.asarray(embeddings.embed_documents(texts), dtype=np.float32)
        if (vectors.ndim != 2 or vectors.shape[0] != len(batch) or not vectors.shape[1]
                or not np.isfinite(vectors).all()):
            raise ValueError("Invalid vector count, dimensions or numerical values")
        return batch, vectors

    store = None
    width = None
    embedded = 0
    batches = _batch_iterable(docs, EMBEDDING_BATCH_SIZE)
    with ThreadPoolExecutor(max_workers=MAX_EMBEDDING_CONCURRENCY) as pool:
        for batch, matrix in ordered_window(pool,embed,batches,MAX_EMBEDDING_CONCURRENCY,check):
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


def commit_owned_index(owner, base, staged, fulltext, store, new_ids=()):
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
        
        pdf_page_counts = {}
        for pdf_index, path in enumerate(pdf_paths):
            cnt = get_pdf_page_count(path)
            if cnt <= 0 or cnt > int(os.getenv("MAX_PDF_PAGES", MAX_PDF_PAGES)):
                raise ValueError(f"{os.path.basename(path)}: invalid or excessive page count ({cnt})")
            pdf_page_counts[path] = cnt
            total_pages += cnt
            
            # Slice into batches
            num_batches = (cnt + PAGE_BATCH_SIZE - 1) // PAGE_BATCH_SIZE
            for b_idx in range(num_batches):
                start_page = b_idx * PAGE_BATCH_SIZE
                end_page = min(start_page + PAGE_BATCH_SIZE, cnt)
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
        counters = dict(native_pages=0, ocr_pages=0, blank_pages=0, ocr_requested=0, ocr_completed=0, failed_pages=0)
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

        workers = min(INGEST_MAX_WORKERS, MAX_CONCURRENT_BATCHES, len(all_batches))
        def _process_batch_task(info):
            start, end = info["start_page_idx"], info["end_page_idx"]
            _range_local.reader = readers if workers > 1 else None
            _range_local.stats = dict(ocr_requested=0, ocr_completed=0, failed_pages=0)
            _range_local.notify = lambda page: report("ocr",f"OCR on page {page}",last_pct)
            try:
                _raise_if_cancelled(cancel_event)
                chunks = process_pdf(pdf_path=info["pdf_path"],start_page_idx=start,end_page_idx=end,
                                     cancel_event=cancel_event,fulltext_dir=staged_fulltext_dir)
                return info, chunks, _range_local.stats
            except IngestCancelled:
                raise
            except Exception as exc:
                with clock_lock:
                    for key,value in _range_local.stats.items(): counters[key] += value
                raise ValueError(f'{info["filename"]}, pages {start+1}-{end}: {exc}') from exc
            finally:
                _range_local.reader = _range_local.notify = _range_local.stats = None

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
                            extraction_method="ocr" if metadata.get("ocr") else "pdfium" if metadata.get("pdfium") else "pypdf",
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

        seen_docs = set()
        def prepared_chunks():
            nonlocal processed_pages, indexed_chunks
            check = lambda: _raise_if_cancelled(cancel_event)
            for info,chunks,stats in ordered_window(pool,_process_batch_task,all_batches,MAX_CONCURRENT_BATCHES,check):
                index = info["pdf_index"]
                pages = {c.metadata.get("page_label",c.metadata.get("page",0)) for c in chunks}
                ocr_pages = {c.metadata.get("page_label") for c in chunks if c.metadata.get("ocr")}
                count = info["end_page_idx"]-info["start_page_idx"]
                counters["blank_pages"] += count-len(pages)
                counters["native_pages"] += len(pages)-len(ocr_pages)
                counters["ocr_pages"] += len(ocr_pages)
                for key,value in stats.items():
                    counters[key] += value
                processed_pages += count
                report("chunking",f"Extracted {processed_pages} / {total_pages} pages",10+int(60*processed_pages/total_pages))
                for chunk in chunks:
                    seen_docs.add(index)
                    chunk.metadata.update(pdf_index=index,batch_index=info["batch_idx"])
                    _, prepared = _prepare_doc(chunk,indexed_chunks)
                    indexed_chunks += 1
                    yield prepared
            if len(seen_docs) != len(pdf_paths):
                missing = ", ".join(os.path.basename(path) for i,path in enumerate(pdf_paths) if i not in seen_docs)
                raise ValueError("No usable text: "+missing)

        def embedded(n):
            nonlocal embedded_chunks
            embedded_chunks = n
            pct = 70 + int(18*n/max(indexed_chunks,1)) if processed_pages==total_pages else last_pct
            report("embedding",f"Generated {n} embeddings",pct)

        with NativeReaders() as readers, ThreadPoolExecutor(max_workers=workers) as pool:
            faiss_store = _embed_documents_parallel(prepared_chunks(),embeddings,embedded,cancel_event)
        if embedded_chunks != indexed_chunks:
            raise ValueError("Incomplete embedding stream")
        if progress_cb:
            progress_cb(90, "Waiting for index commit lock...")

        with CrossProcessFileLock(os.path.join(base, ".ingest.lock") if owner else INGEST_LOCK_PATH):
            _raise_if_cancelled(cancel_event)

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
                    replacing = {os.path.splitext(os.path.basename(p))[0] for p in pdf_paths}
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
                        new_ids = {os.path.splitext(os.path.basename(p))[0] for p in pdf_paths}
                        commit_owned_index(owner,base,staged_db_path,fulltext,verified,new_ids)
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
                **counters,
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
            failed_batches=(failed_batches if 'failed_batches' in locals() else []) + [str(e)]
        )
    finally:
        if staging_root:
            _remove_tree(staging_root)
        INGEST_DURATION.observe(time.perf_counter() - started)
        INGEST_ACTIVE_JOBS.dec()
