"""Lightweight OCR coordinator. Model libraries are imported only by the OCR worker."""
import hashlib
import json
import os
import threading
import time
import uuid
from functools import lru_cache
from pathlib import Path

from redis import Redis
from rq import Queue, Retry

_slots = threading.BoundedSemaphore(max(1, int(os.getenv("OCR_MAX_IN_FLIGHT_RANGES", "2"))))


def page_key(parent_id, document_id, number):
    return f"medibot:ocr:page:{parent_id}:{document_id}:{number}"


def validate_results(payload, results):
    expected = set(payload["pages"])
    found = {}
    for result in results:
        number = result.get("page_number")
        if (result.get("ingestion_job_id") != payload["ingestion_job_id"] or
                result.get("document_id") != payload["document_id"] or number not in expected or number in found or
                result.get("result_key") != f"{payload['document_id']}:{number}"):
            raise ValueError("OCR range returned foreign, duplicate or unassigned page results")
        found[number] = result
    if set(found) != expected:
        raise ValueError("OCR range is missing assigned pages")
    return [found[n] for n in sorted(found)]


def failed_page(payload, number, reason):
    return dict(ingestion_job_id=payload["ingestion_job_id"], document_id=payload["document_id"],
                page_number=number, result_key=f"{payload['document_id']}:{number}", success=False,
                outcome="extraction_error", text="", confidence=0, warnings=[reason],
                extraction_method="paddleocr", model_tier=os.getenv("OCR_MODEL_TIER", "small"))


@lru_cache(maxsize=1)
def connection():
    # Redis manages a thread-safe pool and resets inherited sockets after fork.
    # Reusing it avoids repeated Docker DNS lookups on every OCR poll.
    return Redis.from_url(os.environ["REDIS_URL"], socket_timeout=30, socket_connect_timeout=10)


def authorized_pdf(parent_id, document_id):
    """Resolve a server-owned document ID, never a client-supplied filesystem path."""
    import json
    raw = connection().get("medibot:job:" + parent_id)
    parent = json.loads(raw) if raw else {}
    if parent.get("status") != "processing":
        raise InterruptedError("Parent ingestion is no longer processing")
    if document_id not in parent.get("document_ids", []):
        raise PermissionError("Document does not belong to parent ingestion")
    owner = parent["owner_user_id"]
    root = Path(os.getenv("DATA_DIR", str(Path(__file__).parent / "data"))) / "uploads"
    directory = (root / hashlib.sha256(owner.encode()).hexdigest()).resolve()
    if directory.parent != root.resolve():
        raise PermissionError("Upload directory escapes the storage root")
    path = (directory / (document_id + ".pdf")).resolve()
    if path.parent != directory or path.suffix != ".pdf":
        raise PermissionError("Invalid OCR document path")
    if path not in [Path(p).resolve() for p in parent.get("files", [])]:
        raise PermissionError("PDF is not an input to this ingestion")
    return path


def recognize_range(parent_id, document_id, start, end, pages, cancelled, notify=None, on_page=None):
    from .ingest import IngestCancelled
    def check():
        if cancelled is not None and cancelled.is_set():
            raise IngestCancelled("Ingestion canceled during OCR")
    admission = time.monotonic() + int(os.getenv("OCR_QUEUE_WAIT_SECONDS", "600"))
    while not _slots.acquire(timeout=0.25):
        check()
        if time.monotonic() >= admission:
            raise TimeoutError("OCR range admission timed out")
    task = None
    try:
        check()
        path = authorized_pdf(parent_id, document_id)
        if not pages or len(set(pages)) != len(pages) or any(n < start or n > end for n in pages):
            raise ValueError("Invalid OCR range assignment")
        payload = dict(task_id=uuid.uuid4().hex, ingestion_job_id=parent_id, document_id=document_id,
                       pdf_path=str(path), range_start=start, range_end=end, page_offset=start-1,
                       pages=sorted(pages), cancellation_job_id=parent_id)
        payload["cancellation_key"] = "medibot:ocr:canceled:" + payload["task_id"]
        payload["enqueued_monotonic"] = time.monotonic()
        timeout = max(5, int(os.getenv("OCR_RANGE_TIMEOUT_SECONDS", str(int(os.getenv("OCR_TIMEOUT_SECONDS", "120"))*len(pages)))))
        queue = Queue(os.getenv("OCR_QUEUE_NAME", "ocr"), connection=connection())
        task = queue.enqueue("backend.ocr_worker.extract_range", payload, job_id=payload["task_id"],
                             job_timeout=timeout, retry=Retry(max=1), ttl=timeout * 4,
                             result_ttl=600, failure_ttl=3600)
        deadline = time.monotonic() + timeout * 4
        next_recovery = time.monotonic() + timeout + 65
        last_stage = None
        emitted = set()
        while time.monotonic() < deadline:
            check()
            if on_page:
                remaining = [n for n in payload["pages"] if n not in emitted]
                saved = connection().mget([page_key(parent_id,document_id,n) for n in remaining]) if remaining else []
                for number,raw in zip(remaining,saved):
                    if raw:
                        result = validate_results(dict(payload,pages=[number]),[json.loads(raw)])[0]
                        on_page(result)
                        emitted.add(number)
            state = task.get_status(refresh=True)
            if time.monotonic() >= next_recovery:
                # RQ requeues abandoned executions only after their heartbeat/timeout expires.
                queue.started_job_registry.cleanup()
                next_recovery = time.monotonic() + 60
            if state == "finished":
                check()
                result = task.return_value()
                if (not isinstance(result, dict) or result.get("task_id") != payload["task_id"] or
                        result.get("state") not in {"completed", "partially_completed", "failed"}):
                    raise RuntimeError("Invalid OCR worker response")
                result["pages"] = validate_results(payload, result["pages"])
                return result
            if state in {"failed", "stopped", "canceled"}:
                detail = task.exc_info or ""
                state = "timed_out" if "JobTimeoutException" in detail else "failed"
                break
            task.refresh()
            stage = task.meta.get("stage", "ocr_processing" if state == "started" else "waiting_ocr")
            if notify and stage != last_stage:
                notify(stage, f"{stage.replace('_', ' ').capitalize()}: pages {start}–{end}")
                last_stage = stage
            time.sleep(0.25)
        else:
            state = "timed_out"
        check()
        connection().set(payload["cancellation_key"], "1", ex=7200)
        # Exhausted infrastructure retries are explicit errors. Keep checkpointed successes.
        reason = "OCR range timed out" if state == "timed_out" else "OCR range worker failed after retries"
        results = []
        for number in payload["pages"]:
            saved = connection().get(page_key(parent_id, document_id, number))
            results.append(json.loads(saved) if saved else failed_page(payload, number, reason))
        return dict(task_id=payload["task_id"], range_start=start, range_end=end,
                    state=state, pages=validate_results(payload, results), error=reason)
    finally:
        try:
            if task is not None:
                # Running work revalidates the parent before returning. Queued work must not linger.
                state = task.get_status(refresh=True)
                if state != "finished":
                    connection().set(payload["cancellation_key"], "1", ex=7200)
                if state in {"queued", "deferred", "scheduled"}:
                    task.cancel()
        finally:
            _slots.release()
