"""Dedicated in-process RQ worker: one model instance survives across page jobs."""
import os
import socket
import json
import time
import uuid
import threading
from pathlib import Path
from datetime import timezone
from rq import SimpleWorker, get_current_job
from .ocr_queue import connection, authorized_pdf, page_key, failed_page, validate_results
from . import ocr_engine
from .ocr_render import pool as render_pool, render_page, ready as renderer_ready

_metrics = None


class RuntimeMetrics:
    def __init__(self):
        self.peak = self.render_peak = 0
        threading.Thread(target=self.sample,daemon=True).start()

    def sample(self):
        import psutil
        from redis.exceptions import RedisError
        process = psutil.Process()
        redis = connection()
        while True:
            try:
                child_rss = sum(p.memory_info().rss for p in process.children(recursive=True) if p.is_running())/1048576
                rss = process.memory_info().rss/1048576+child_rss
                self.peak, self.render_peak = max(self.peak,rss), max(self.render_peak,child_rss)
                redis.set("medibot:ocr:metrics:"+socket.gethostname(),json.dumps(dict(
                    queue=os.getenv("OCR_QUEUE_NAME","ocr"),rss_mib=rss,peak_rss_mib=self.peak,
                    render_peak_rss_mib=self.render_peak)),ex=10)
            except (psutil.Error, OSError, RedisError):
                pass
            time.sleep(0.2)


def extract_page(parent_id, document_id, page_number, range_check=None, rendered=None):
    if type(page_number) is not int or page_number < 1:
        raise ValueError("OCR page number must be a positive integer")
    def check():
        if range_check:
            range_check()
        return authorized_pdf(parent_id, document_id)
    path = check()
    def retry_notice():
        job = get_current_job()
        if job:
            job.meta["stage"] = "ocr_retry"
            job.save_meta()
    result = ocr_engine.infer_page(path,page_number,check,retry_notice,rendered=rendered)
    check()
    job = get_current_job()
    if job and job.started_at and job.enqueued_at:
        result["queue_wait_ms"] = max(0, round((job.started_at.replace(tzinfo=timezone.utc)-
                                              job.enqueued_at.replace(tzinfo=timezone.utc)).total_seconds()*1000))
    return result


def extract_range(payload):
    parent, document = payload["ingestion_job_id"], payload["document_id"]
    path = authorized_pdf(parent, document)
    start, end = payload["range_start"], payload["range_end"]
    if (str(path) != payload["pdf_path"] or payload["cancellation_job_id"] != parent or
            type(start) is not int or type(end) is not int or start < 1 or end < start or
            payload["page_offset"] != start-1 or not payload["pages"] or
            any(type(n) is not int or n < start or n > end for n in payload["pages"]) or
            len(set(payload["pages"])) != len(payload["pages"])):
        raise ValueError("Invalid authorized OCR range")
    task = get_current_job()
    if task and task.id != payload["task_id"]:
        raise ValueError("OCR range task identity mismatch")
    redis = connection()
    if payload.get("cancellation_key") != "medibot:ocr:canceled:" + payload["task_id"]:
        raise ValueError("Invalid range cancellation identity")
    def check_range():
        if redis.exists(payload["cancellation_key"]):
            raise InterruptedError("OCR range has been canceled")
    started, cpu = time.monotonic(), time.process_time()
    results, reused = [], 0
    numbers = sorted(payload["pages"])
    pending = None
    for index, number in enumerate(numbers):
        authorized_pdf(parent, document)
        check_range()
        key = page_key(parent, document, number)
        cached = redis.get(key)
        if cached:
            result = json.loads(cached)
            reused += 1
        else:
            rendering = pending or render_pool().submit(render_page, path, number)
            pending = None
            if index+1 < len(numbers) and not redis.exists(page_key(parent,document,numbers[index+1])):
                pending = render_pool().submit(render_page,path,numbers[index+1])
            for attempt in range(2):
                try:
                    result = extract_page(parent, document, number, check_range, rendered=rendering)
                except (ValueError, RuntimeError) as exc:
                    result = failed_page(payload, number, "OCR page failure: " + type(exc).__name__)
                if result.get("outcome") != "extraction_error":
                    break
                if task:
                    task.meta["stage"] = "ocr_retry"
                    task.save_meta()
            del rendering
            result.update(ingestion_job_id=parent, document_id=document, result_key=f"{document}:{number}")
            authorized_pdf(parent, document)
            check_range()
            redis.set(key, json.dumps(result), ex=max(7200, int(task.timeout or 0)*3) if task else 7200)
        results.append(result)
        if task:
            task.meta.update(stage="ocr_processing", completed_pages=[r["page_number"] for r in results])
            task.save_meta()
    results = validate_results(payload, results)
    errors = sum(r["outcome"] == "extraction_error" for r in results)
    peak_rss = None
    if os.name == "posix":
        import resource
        peak_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024
    return dict(task_id=payload["task_id"], ingestion_job_id=parent, document_id=document,
                range_start=start, range_end=end, pages=results,
                state="failed" if errors == len(results) else "partially_completed" if errors else "completed",
                worker=socket.gethostname(), started_at=started, finished_at=time.monotonic(), clock="monotonic",
                queue_wait_ms=max(0,round((started-payload.get("enqueued_monotonic",started))*1000)),
                cpu_seconds=time.process_time()-cpu, checkpoint_hits=reused,
                peak_rss_mib=peak_rss, model_initialization_seconds=ocr_engine.initialization_seconds,
                peak_process_tree_rss_mib=_metrics.peak if _metrics else peak_rss,
                render_worker_peak_rss_mib=_metrics.render_peak if _metrics else None)


def main():
    global _metrics
    import fcntl
    processes = max(1,int(os.getenv("OCR_WORKER_PROCESSES", "2")))
    memory = Path("/sys/fs/cgroup/memory.max")
    limit = int(memory.read_text()) if memory.exists() and memory.read_text().strip() != "max" else 1100*1024*1024
    total = int(next(line.split()[1] for line in Path("/proc/meminfo").read_text().splitlines() if line.startswith("MemTotal:")))*1024
    reserve = int(os.getenv("OCR_APP_MEMORY_RESERVE_MIB", "1200"))*1024*1024
    budget = int(os.getenv("OCR_MEMORY_BUDGET_MB", "0"))*1024*1024 or total-reserve
    if processes*limit > min(budget,total-reserve):
        raise RuntimeError("Configured OCR worker memory budgets exceed host RAM after application reserve")
    slots = Path("/models/worker-slots")
    slots.mkdir(exist_ok=True)
    admission = None
    for index in range(processes):
        handle = (slots/str(index)).open("a")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX|fcntl.LOCK_NB)
            admission = handle
            break
        except BlockingIOError:
            handle.close()
    if admission is None:
        raise RuntimeError("All configured OCR model process slots are occupied")
    # Fail startup visibly if artifacts/runtime are unavailable, before claiming readiness.
    ready = Path("/tmp/ocr-worker-name")
    ready.unlink(missing_ok=True)
    _metrics = RuntimeMetrics()
    ocr_engine.model()
    render_pool().submit(renderer_ready).result(timeout=30)
    name = "ocr-"+socket.gethostname()+"-"+uuid.uuid4().hex[:8]
    ready.write_text(name)
    SimpleWorker([os.getenv("OCR_QUEUE_NAME","ocr")],connection=connection(),
                 name=name).work()


if __name__ == "__main__":
    main()
