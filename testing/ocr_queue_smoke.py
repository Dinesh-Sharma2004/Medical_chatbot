"""Exercise real RQ retries, timeouts, process death and cancellation on a private queue.

Uses Redis from the OCR service network. Never stops the application's worker.
"""
import json
import os
import subprocess
import sys
import time
import uuid
from rq import Queue, Retry, SimpleWorker, get_current_job
from backend.ocr_queue import connection


def succeed():
    return "recovered"


def fail_once():
    job=get_current_job()
    if not job.meta.get("attempted"):
        job.meta["attempted"]=True
        job.save_meta()
        raise RuntimeError("Injected transient test failure")
    return "recovered"


def crash_once():
    job=get_current_job()
    if not job.meta.get("attempted"):
        job.meta["attempted"]=True
        job.save_meta()
        os._exit(87)
    return "recovered"


def timeout():
    time.sleep(3)


def main():
    redis=connection()
    if len(sys.argv)>1:
        SimpleWorker([sys.argv[1]],connection=redis).work(burst=True)
        return
    name="ocr-validation-"+uuid.uuid4().hex
    queue=Queue(name,connection=redis)
    def enqueue(function,**kwargs):
        return queue.enqueue("ocr_queue_smoke."+function,result_ttl=60,failure_ttl=60,**kwargs)
    def worker():
        return subprocess.run([sys.executable,__file__,name],timeout=30,capture_output=True)
    retry=enqueue("fail_once",retry=Retry(max=1),job_timeout=5)
    overdue=enqueue("timeout",job_timeout=1)
    canceled=enqueue("succeed",job_timeout=5)
    canceled.cancel()
    assert worker().returncode==0
    assert retry.get_status(refresh=True)=="finished"
    assert retry.return_value()=="recovered"
    assert overdue.get_status(refresh=True)=="failed"
    assert "JobTimeoutException" in (overdue.exc_info or "")
    assert canceled.get_status(refresh=True)=="canceled"
    crash=enqueue("crash_once",retry=Retry(max=1),job_timeout=5)
    assert worker().returncode==87
    queue.started_job_registry.cleanup(timestamp=int(time.time())+1000)
    assert worker().returncode==0
    assert crash.get_status(refresh=True)=="finished",crash.get_status(refresh=True)
    assert crash.return_value()=="recovered"
    print(json.dumps({"retry":True,"task_timeout":True,"cancellation":True,"worker_crash_recovery":True}))


if __name__=="__main__":
    main()
