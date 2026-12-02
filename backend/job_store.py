"""Atomic job transitions shared by API and worker."""

import json
import os
import sqlite3
import time
from redis.exceptions import WatchError
from .queueing import REDIS_URL, redis_connection

JOB_DIR = os.path.join(os.path.dirname(__file__), "data", "jobs")
TTL = int(os.getenv("UPLOAD_JOB_TTL_SECONDS", "86400"))
TERMINAL = {"completed", "error", "canceled"}


def _local():
    os.makedirs(JOB_DIR, exist_ok=True)
    conn = sqlite3.connect(os.path.join(JOB_DIR, "jobs.sqlite3"), isolation_level=None)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, data TEXT, expiry INTEGER)"
    )
    conn.execute("DELETE FROM jobs WHERE expiry<=?", (int(time.time()),))
    return conn


def get_job(job_id):
    if REDIS_URL:
        raw = redis_connection().get("medibot:job:" + job_id)
    else:
        conn = _local()
        try:
            row = conn.execute("SELECT data FROM jobs WHERE id=?", (job_id,)).fetchone()
            raw = row[0] if row else None
        finally:
            conn.close()
    return json.loads(raw) if raw else None


def put_job(job_id, changes, expected=None):
    now = int(time.time())

    def merge(raw):
        old = json.loads(raw) if raw else {}
        if expected is not None and old.get("status") not in expected:
            return None
        return {**old, **changes, "job_id": job_id, "updated_at": now}

    if REDIS_URL:
        key = "medibot:job:" + job_id
        with redis_connection().pipeline() as pipe:
            while True:
                try:
                    pipe.watch(key)
                    job = merge(pipe.get(key))
                    if job is None:
                        return None
                    pipe.multi()
                    pipe.set(
                        key,
                        json.dumps(job),
                        ex=TTL if job["status"] in TERMINAL else None,
                    )
                    pipe.execute()
                    return job
                except WatchError:
                    continue
    conn = _local()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT data FROM jobs WHERE id=?", (job_id,)).fetchone()
        job = merge(row[0] if row else None)
        if job:
            expiry = now + TTL if job["status"] in TERMINAL else None
            conn.execute(
                "INSERT OR REPLACE INTO jobs VALUES(?,?,?)",
                (job_id, json.dumps(job), expiry),
            )
        conn.commit()
        return job
    finally:
        conn.close()


def lease(job_id, blocking=True):
    from .ingest import CrossProcessFileLock
    import hashlib

    # A fixed pool bounds lockfile storage. A collision only serializes jobs.
    slot = hashlib.sha256(job_id.encode()).hexdigest()[:3]
    return CrossProcessFileLock(
        os.path.join(JOB_DIR, "leases", slot), blocking=blocking
    )


from contextlib import asynccontextmanager
from anyio import to_thread


@asynccontextmanager
async def upload_lease(job_id):
    lock = lease(job_id)
    await to_thread.run_sync(lock.__enter__)
    try:
        yield
    finally:
        lock.__exit__(None, None, None)
