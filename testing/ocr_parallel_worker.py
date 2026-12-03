"""Acceptance-only fault injection. Never used by the normal OCR service command."""
import os
import time
import json
from rq import get_current_job
from backend import ocr_engine, ocr_worker
from backend.ocr_queue import connection

original = ocr_engine.infer_page


def measured_inference(path, number, check, retry_notice=None, rendered=None):
    job = get_current_job()
    if not job.args or not isinstance(job.args[0],dict) or "ingestion_job_id" not in job.args[0]:
        return original(path,number,check,retry_notice,rendered=rendered)
    payload = job.args[0]
    key = f"medibot:ocr:acceptance:{payload['ingestion_job_id']}:{payload['document_id']}:{number}"
    redis = connection()
    calls = redis.incr(key)
    redis.expire(key, 7200)
    parent = json.loads(redis.get("medibot:job:"+payload["ingestion_job_id"]) or "{}")
    test_owner = redis.exists("medibot:ocr:acceptance-owner:"+parent.get("owner_user_id",""))
    if test_owner and os.getenv("OCR_ACCEPTANCE_FAULTS") == "true":
        if number == 2 and calls == 1:
            for _ in range(60):
                check()
                time.sleep(0.25)
        if number == 24 and calls == 1:
            raise OSError("Acceptance-only transient worker failure after page checkpoint")
        if number == 42:
            raise ValueError("Acceptance-only unreadable page")
    return original(path, number, check, retry_notice, rendered=rendered)


if __name__ == "__main__":
    ocr_engine.infer_page = measured_inference
    ocr_worker.main()
