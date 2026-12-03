import os
import json
import math
import shutil
import time
import uuid
from pathlib import Path
from . import auth_core as db


def execute(conn, sql, args=()):
    return conn.execute(
        sql.replace("?", "%s") if db.DB_BACKEND == "postgres" else sql, args
    )


def initialize(conn):
    conn.execute(
        """CREATE TABLE IF NOT EXISTS collections(id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), name TEXT NOT NULL, UNIQUE(user_id,name))"""
    )
    conn.execute("""CREATE TABLE IF NOT EXISTS documents(
        id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), job_id TEXT NOT NULL,
        filename TEXT NOT NULL, path TEXT NOT NULL, size_bytes BIGINT NOT NULL,
        status TEXT NOT NULL, created_at BIGINT NOT NULL, pages INTEGER, sha256 TEXT NOT NULL, storage_bytes BIGINT NOT NULL, reserved_bytes BIGINT NOT NULL, chunks INTEGER NOT NULL DEFAULT 0, embeddings INTEGER NOT NULL DEFAULT 0, collection_id TEXT REFERENCES collections(id), UNIQUE(user_id,sha256))""")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS docs_owner ON documents(user_id,created_at)"
    )

    columns = (
        {r["name"] for r in conn.execute("PRAGMA table_info(documents)")}
        if db.DB_BACKEND == "sqlite"
        else {
            r["column_name"]
            for r in conn.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='documents'"
            )
        }
    )
    for name, kind in [
        ("skipped_pages", "TEXT"),
        ("extraction_summary", "TEXT"),
        ("indexed_at", "BIGINT"),
        ("index_expires_at", "BIGINT"),
        ("temp_reserved", "BIGINT NOT NULL DEFAULT 0"),
    ]:
        if name not in columns:
            conn.execute(f"ALTER TABLE documents ADD COLUMN {name} {kind}")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS document_expiry ON documents(status,index_expires_at)"
    )
    conn.execute("""CREATE TABLE IF NOT EXISTS storage_reservations(
        id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), files TEXT NOT NULL,
        pdf_bytes BIGINT NOT NULL, index_bytes BIGINT NOT NULL, temp_bytes BIGINT NOT NULL,
        expires_at BIGINT NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS index_deletions(
        document_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, generation TEXT, requested_at BIGINT NOT NULL,
        reason TEXT NOT NULL)""")


def list_docs(owner):
    with db._connect() as conn:
        return [
            dict(r, skipped_pages=json.loads(r["skipped_pages"] or "[]"),
                 extraction_summary=json.loads(r["extraction_summary"] or "{}"))
            for r in execute(
                conn,
                """SELECT id,filename,size_bytes,status,job_id,created_at,pages,collection_id,sha256,storage_bytes,reserved_bytes,chunks,embeddings,indexed_at,index_expires_at,temp_reserved,skipped_pages,extraction_summary
            FROM documents WHERE user_id=? ORDER BY created_at DESC,id""",
                (owner,),
            )
        ]


def update_status(job_id, status, skipped_by_doc=None, reports_by_doc=None):
    with db._connect() as conn:
        execute(
            conn,
            "UPDATE documents SET status=?,reserved_bytes=CASE WHEN ? IN ('error','canceled','completed') THEN 0 ELSE reserved_bytes END,temp_reserved=CASE WHEN ? IN ('error','canceled','completed') THEN 0 ELSE temp_reserved END WHERE job_id=?",
            (status, status, status, job_id),
        )
        for doc_id, pages in (skipped_by_doc or {}).items():
            execute(conn, "UPDATE documents SET skipped_pages=? WHERE job_id=? AND id=?",
                    (json.dumps(pages), job_id, doc_id))
        for doc_id, report in (reports_by_doc or {}).items():
            execute(conn, "UPDATE documents SET extraction_summary=? WHERE job_id=? AND id=?",
                    (json.dumps(report), job_id, doc_id))


def reserve(owner, job_id, docs, now, reservation_id=None):
    from fastapi import HTTPException

    with db._connect() as conn:
        quota_lock(conn)
        if reservation_id:
            ticket = execute(
                conn,
                "SELECT * FROM storage_reservations WHERE id=? AND user_id=? AND expires_at>?",
                (reservation_id, owner, now),
            ).fetchone()
            if not ticket:
                raise HTTPException(409, "Storage reservation expired or unavailable")
            expected = sorted(
                (f["filename"], f["size_bytes"]) for f in json.loads(ticket["files"])
            )
            if expected != sorted((d["filename"], d["size_bytes"]) for d in docs):
                raise HTTPException(409, "Reservation does not match uploaded files")
            execute(
                conn, "DELETE FROM storage_reservations WHERE id=?", (reservation_id,)
            )
        duplicates = []
        fresh = []
        for d in docs:
            existing = execute(
                conn,
                "SELECT id,filename,size_bytes,status,sha256,job_id,pages,chunks,embeddings FROM documents WHERE user_id=? AND sha256=?",
                (owner, d["sha256"]),
            ).fetchone()
            if existing:
                duplicates.append(dict(existing))
                continue
            forecast = preflight(conn, owner, [d])
            if not forecast["fits"]:
                raise HTTPException(
                    413, "Insufficient storage. Review storage preflight."
                )
            estimate = forecast["estimated_index_high"]
            execute(
                conn,
                """INSERT INTO documents(id,user_id,job_id,filename,path,size_bytes,status,created_at,sha256,storage_bytes,reserved_bytes,temp_reserved)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    d["id"],
                    owner,
                    job_id,
                    d["filename"],
                    d["path"],
                    d["size_bytes"],
                    "uploading",
                    now,
                    d["sha256"],
                    d["size_bytes"],
                    estimate,
                    forecast["temporary_bytes"],
                ),
            )
            fresh.append(d)
        enforce_limits(conn, owner)
        return fresh, duplicates


def quota_lock(conn):
    if db.DB_BACKEND == "postgres":
        conn.execute("LOCK TABLE documents IN SHARE ROW EXCLUSIVE MODE")
    else:
        conn.execute("BEGIN IMMEDIATE")


def limits():
    return {
        k: int(os.getenv(var, os.getenv(old, default))) * 1024**2
        for k, var, old, default in [
            (
                "personal",
                "DOCUMENT_MAX_STORAGE_MB_PER_USER",
                "MAX_USER_STORAGE_MB",
                256,
            ),
            ("total", "DOCUMENT_MAX_TOTAL_STORAGE_MB", "MAX_TOTAL_STORAGE_MB", 4096),
            ("file", "DOCUMENT_MAX_FILE_SIZE_MB", "MAX_UPLOAD_FILE_MB", 50),
        ]
    }


def page_limit():
    """Zero means no page-count cap; byte and storage quotas still apply."""
    return max(0, int(os.getenv("DOCUMENT_MAX_PAGES", os.getenv("MAX_PDF_PAGES", os.getenv("RAG_MAX_PDF_PAGES", 0)))))


def enforce_limits(conn, owner):
    from fastapi import HTTPException

    usage = space(conn, owner)
    if (
        min(
            usage["user_index_free"],
            usage["global_index_free"],
            usage["pdf_free"],
            usage["managed_free"],
        )
        < 0
    ):
        raise HTTPException(413, "Document storage or index quota exceeded")
    if usage["count"] > int(os.getenv("DOCUMENT_MAX_COUNT_PER_USER", 50)):
        raise HTTPException(413, "Document count quota exceeded")


def space(conn, owner):
    from . import rag_chain as rc

    quota = limits()
    now = int(time.time())
    query = """SELECT user_id, sum(size_bytes) pdf, sum(storage_bytes-size_bytes) idx,
               sum(reserved_bytes) reserved,sum(temp_reserved) temp,count(*) n FROM documents GROUP BY user_id"""
    booked = """SELECT user_id,sum(pdf_bytes) pdf,0 idx,sum(index_bytes) reserved,
                sum(temp_bytes) temp,0 n FROM storage_reservations WHERE expires_at>? GROUP BY user_id"""
    rows = list(execute(conn, query)) + list(execute(conn, booked, (now,)))
    held_count = sum(
        len(json.loads(r["files"]))
        for r in execute(
            conn,
            "SELECT files FROM storage_reservations WHERE user_id=? AND expires_at>?",
            (owner, now),
        )
    )

    def amount(key, personal=False):
        return sum(r[key] for r in rows if not personal or r["user_id"] == owner)

    directory = Path(rc.DB_FAISS_BASE)
    directory.mkdir(parents=True, exist_ok=True)
    # Uploads and indexes may be on different Docker volumes. Both must fit.
    physical = min(shutil.disk_usage(db.DATA_DIR).free, shutil.disk_usage(directory).free)
    headroom = int(os.getenv("STORAGE_RESERVED_HEADROOM_MB", 2048)) * 1048576
    user_quota = int(os.getenv("INDEX_STORAGE_QUOTA_MB_PER_USER", 256)) * 1048576
    global_quota = int(os.getenv("INDEX_STORAGE_GLOBAL_QUOTA_MB", 4096)) * 1048576
    pdf_quota = (
        int(
            os.getenv(
                "DOCUMENT_STORAGE_QUOTA_MB_PER_USER", quota["personal"] // 1048576
            )
        )
        * 1048576
    )
    personal_hold = execute(
        conn,
        "SELECT COALESCE(sum(pdf_bytes),0) n FROM storage_reservations WHERE expires_at>? AND user_id=?",
        (now, owner),
    ).fetchone()["n"]
    held_pdf = execute(
        conn,
        "SELECT COALESCE(sum(pdf_bytes),0) n FROM storage_reservations WHERE expires_at>?",
        (now,),
    ).fetchone()["n"]
    user_free = user_quota - amount("idx", True) - amount("reserved", True)
    global_free = global_quota - amount("idx") - amount("reserved")
    managed = physical - headroom - amount("reserved") - amount("temp") - held_pdf
    return dict(
        user_index_free=user_free,
        global_index_free=global_free,
        managed_free=managed,
        pdf_free=min(pdf_quota - amount("pdf", True), quota["total"] - amount("pdf")),
        available_index_bytes=max(0, min(user_free, global_free, managed)),
        user_index_bytes=amount("idx", True),
        global_index_bytes=amount("idx"),
        pdf_bytes=amount("pdf", True) - personal_hold,
        reserved_pdf_bytes=personal_hold,
        count=amount("n", True) + held_count,
        global_pdf_bytes=amount("pdf") - held_pdf,
        user_pdf_quota=pdf_quota,
        reserved_index_bytes=amount("reserved"),
        temporary_reserved_bytes=amount("temp"),
        physical_free=physical,
        headroom_bytes=headroom,
        user_index_quota=user_quota,
        global_index_quota=global_quota,
    )


def preflight(conn, owner, files):
    usage = space(conn, owner)
    factor = max(1, float(os.getenv("STORAGE_ESTIMATION_SAFETY_FACTOR", 1.25)))
    dims = int(os.getenv("EMBEDDING_DIMENSIONS", 384))
    step = max(
        1,
        int(os.getenv("RAG_CHUNK_SIZE", 800))
        - int(os.getenv("RAG_CHUNK_OVERLAP", 120)),
    )
    ratio = execute(
        conn,
        """SELECT SUM(storage_bytes-size_bytes)*1.0/NULLIF(SUM(size_bytes),0) r
                FROM documents WHERE status='completed' AND user_id=?""",
        (owner,),
    ).fetchone()["r"]
    pdf = sum(f["size_bytes"] for f in files)
    low = high = 0
    for f in files:
        pages = f.get("pages") or max(1, math.ceil(f["size_bytes"] / 65536))
        chars = pages * int(os.getenv("ESTIMATED_PAGE_CHARS", 3000))
        chunks = max(pages, math.ceil(chars / step))
        predicted = 4096 + chars * 2 + chunks * (dims * 4 + 512)
        low += max(4096, predicted // 2)
        high += math.ceil(factor * max(predicted, float(ratio or 0) * f["size_bytes"]))
    temp = (usage["user_index_bytes"] + high + max(4 * 1048576, pdf)) if files else 0
    available = min(
        usage["user_index_free"],
        usage["global_index_free"],
        usage["managed_free"] - temp - pdf,
    )
    deficit = max(0, high - available, pdf - usage["pdf_free"])
    return {
        **usage,
        "pdf_required": pdf,
        "estimated_index_low": low,
        "estimated_index_high": high,
        "temporary_bytes": temp,
        "safety_factor": factor,
        "shortfall": deficit,
        "fits": deficit == 0
        and usage["count"] + len(files)
        <= int(os.getenv("DOCUMENT_MAX_COUNT_PER_USER", 50)),
    }


def prepare(owner, files):
    from fastapi import HTTPException

    with db._connect() as conn:
        quota_lock(conn)
        info = preflight(conn, owner, files)
        if not info["fits"]:
            raise HTTPException(409, "Available capacity changed. Refresh preflight.")
        ticket = uuid.uuid4().hex
        expires = int(time.time()) + int(
            os.getenv("STORAGE_RESERVATION_TTL_SECONDS", 900)
        )
        execute(
            conn,
            "INSERT INTO storage_reservations VALUES(?,?,?,?,?,?,?)",
            (
                ticket,
                owner,
                json.dumps(files),
                info["pdf_required"],
                info["estimated_index_high"],
                info["temporary_bytes"],
                expires,
            ),
        )
        return {"reservation_id": ticket, "expires_at": expires, "estimate": info}


def forget(job_id):
    with db._connect() as conn:
        execute(conn, "DELETE FROM documents WHERE job_id=?", (job_id,))
