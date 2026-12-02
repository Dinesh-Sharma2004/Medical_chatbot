import logging
import os
from typing import List
from redis import Redis
from functools import lru_cache

REDIS_URL = os.getenv("REDIS_URL", "").strip()
INGEST_QUEUE_NAME = os.getenv("INGEST_QUEUE_NAME", "ingest")
INGEST_QUEUE_REQUIRED = os.getenv("INGEST_QUEUE_REQUIRED", "false").lower() in (
    "1",
    "true",
    "yes",
)
REDIS_SOCKET_TIMEOUT_SECONDS = int(os.getenv("REDIS_SOCKET_TIMEOUT_SECONDS", "900"))
REDIS_CONNECT_TIMEOUT_SECONDS = int(os.getenv("REDIS_CONNECT_TIMEOUT_SECONDS", "5"))


@lru_cache(maxsize=1)
def redis_connection():
    return Redis.from_url(
        REDIS_URL,
        socket_timeout=REDIS_SOCKET_TIMEOUT_SECONDS,
        socket_connect_timeout=REDIS_CONNECT_TIMEOUT_SECONDS,
        health_check_interval=30,
    )


def enqueue_ingest(job_id: str, pdf_paths: List[str]) -> bool:
    if not REDIS_URL:
        return False
    try:
        from rq import Queue, Retry
    except Exception:
        logging.exception("[QUEUE] Redis/RQ dependencies unavailable")
        return False

    try:
        conn = redis_connection()
        queue = Queue(INGEST_QUEUE_NAME, connection=conn)
        retries = max(0,int(os.getenv("INGEST_MAX_RETRIES",2)))
        queue.enqueue(
            "backend.ingest_worker.run_ingest_job",
            job_id,
            pdf_paths,
            job_id=job_id,
            retry=Retry(max=retries) if retries else None,
            job_timeout=int(os.getenv("INGEST_JOB_TIMEOUT_SECONDS", "3600")),
            result_ttl=int(os.getenv("INGEST_RESULT_TTL_SECONDS", "86400")),
            failure_ttl=int(os.getenv("INGEST_FAILURE_TTL_SECONDS", "86400")),
        )
        return True
    except Exception:
        logging.exception("[QUEUE] Failed to enqueue ingest job")
        return False


@lru_cache(maxsize=1)
def _probe_connection():
    return Redis.from_url(REDIS_URL, socket_connect_timeout=2, socket_timeout=2)


def queue_status() -> dict:
    if not REDIS_URL:
        return {"enabled": False, "ready": False, "queue": INGEST_QUEUE_NAME}
    try:
        from rq import Queue, Worker

        conn = _probe_connection()
        conn.ping()
        workers = Worker.all(queue=Queue(INGEST_QUEUE_NAME, connection=conn))
        return {
            "enabled": True,
            "redis": True,
            "ready": bool(workers),
            "workers": len(workers),
            "queue": INGEST_QUEUE_NAME,
        }
    except Exception:
        logging.exception("Queue readiness check failed")
        return {
            "enabled": True,
            "redis": False,
            "ready": False,
            "queue": INGEST_QUEUE_NAME,
        }

def local_worker_ready():
    import socket
    return bool(_probe_connection().exists("rq:worker:"+os.getenv("INGEST_WORKER_NAME","medibot-"+socket.gethostname())))
