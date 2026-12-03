import logging
import os
import socket
import time

from . import job_store
from .queueing import INGEST_QUEUE_NAME, REDIS_URL, redis_connection


def run_ingest_job(job_id: str, pdf_paths: list[str]) -> bool:
    with job_store.lease(job_id):
        current = job_store.get_job(job_id) or {}
        if current.get("status") in {"processing","committing"}:
            # Only an interrupted attempt can leave this state after releasing its lease.
            from . import library
            docs = [d for d in library.list_docs(current["owner_user_id"]) if d["job_id"] == job_id]
            if docs and all(d["status"]=="completed" for d in docs):
                job_store.put_job(job_id,dict(status="completed",stage="completed",progress=100,
                    detail="Recovered committed index"),expected={"committing","processing"})
                return True
            if docs and all(d["status"] in {"queued","processing","committing"} for d in docs):
                job_store.put_job(job_id,dict(status="queued",stage="queued",progress=0,
                    detail="Retrying interrupted ingestion"),expected={"processing","committing"})
        return _execute(job_id, pdf_paths)


def _execute(job_id, pdf_paths):
    from .ingest import create_vector_store
    from . import library

    job = job_store.put_job(
        job_id,
        {"status": "processing", "started_at": int(time.time()), "worker":socket.gethostname()},
        expected={"queued"},
    )
    if not job:
        return False
    library.update_status(job_id, "processing")
    started = time.monotonic()

    class Cancellation:
        def is_set(self):
            current = job_store.get_job(job_id)
            return not current or current["status"] == "canceled"

        def begin_commit(self):
            return (
                job_store.put_job(
                    job_id, {"status": "committing", "stage": "publishing"}, expected={"processing"}
                )
                is not None
            )

    def progress(percent, detail):
        import re

        updates = {"progress": percent, "detail": detail}
        for stage, pattern, a, b in [
            ("extracting", r"(\d+) / (\d+) pages", "processed_pages", "total_pages"),
            ("embedding", r"(\d+) / (\d+) chunks", "embedded_chunks", "total_chunks"),
        ]:
            match = re.search(pattern, detail)
            if match:
                updates.update(stage=stage)
                updates[a], updates[b] = map(int, match.groups())
        if percent >= 90:
            updates["stage"] = "saving"
        job_store.put_job(job_id, updates, expected={"processing"})

    def counts(stage, percent, detail, counters):
        job_store.put_job(job_id, dict(counters, stage=stage, progress=percent, detail=detail), expected={"processing"})
    progress.counts = counts

    try:
        result = create_vector_store(
            pdf_paths,
            progress_cb=progress,
            cancel_event=Cancellation(),
            owner=job["owner_user_id"],
            job_id=job_id,
            documents=dict(zip(pdf_paths, job["filenames"])),
        )
        status = (
            "completed" if result else "canceled" if result.get("canceled") else "error"
        )
        detail = (
            "Ready to chat"
            if result
            else "; ".join(result.get("failed_batches", [])) or status
        )
        if result.get("skipped_page_count"):
            omitted = "; ".join(r["filename"] + ": " + ", ".join(map(str, r["pages"])) for r in result["skipped_pages"])
            if result:
                detail = f"Indexed successfully. Extracted {result['extracted_pages']} of {result['total_pages']} pages."
            detail += f" Skipped pages: {omitted}."
        if result:
            if result.get("failed_pages"):
                detail += f" {result['failed_pages']} pages had extraction errors; review the page report."
            empty = [r["filename"] for r in result.get("file_outcomes", []) if not r["extracted_pages"]]
            if empty:
                detail += " No usable text in " + ", ".join(empty) + "."
        changes = {
            **result,
            "status": status,
            "stage": status,
            "progress": 100 if result else (job_store.get_job(job_id) or {}).get("progress", 0),
            "detail": detail,
            "duration": round(time.monotonic() - started, 2),
            "completed_at": int(time.time()),
        }
        changes["worker_seconds"] = round(time.monotonic()-started,3)
        if result.get("published_monotonic") and job.get("input_ready_monotonic"):
            changes["input_ready_to_publication_seconds"] = result["published_monotonic"]-job["input_ready_monotonic"]
        if os.name=="posix":
            import resource
            changes["peak_worker_mib"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024,1)
        if status != "completed":
            if (job_store.get_job(job_id) or {}).get("status") == "canceled":
                status = "canceled"
            skipped = {doc_id: report["skipped"] for doc_id, report in
                       zip(job["document_ids"], result.get("file_outcomes", []))}
            reports = dict(zip(job["document_ids"], result.get("file_outcomes", [])))
            library.update_status(job_id, status, skipped, reports)
        job_store.put_job(job_id, changes, expected={"processing", "committing"})
        return bool(result)
    except Exception:
        logging.exception("Worker ingestion failed")
        library.update_status(job_id, "error")
        job_store.put_job(
            job_id,
            {"status": "error", "detail": "Worker ingestion failed"},
            expected={"processing", "committing"},
        )
        raise


def main():
    if not REDIS_URL:
        raise RuntimeError("REDIS_URL is required for ingest worker mode")
    from rq import Worker

    redis = redis_connection()
    # Acquire a host-shared admission slot before dequeueing or importing the models.
    import fcntl
    from pathlib import Path
    slots = Path(job_store.JOB_DIR) / "worker-slots"
    slots.mkdir(parents=True,exist_ok=True)
    limit = max(1,int(os.getenv("INGEST_MAX_ACTIVE_JOBS",1)))
    while True:
        for index in range(limit):
            with (slots/str(index)).open("a+b") as lock:
                try:
                    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
                worker = Worker([INGEST_QUEUE_NAME],connection=redis,name=os.getenv("INGEST_WORKER_NAME","medibot-"+socket.gethostname()))
                worker.work()
                return
        time.sleep(1)


if __name__ == "__main__":
    main()
