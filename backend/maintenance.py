"""Audit tenant storage. Repair only unreferenced, aged artifacts with a valid inventory."""

import argparse
import json
import logging
import os
import re
import shutil
import time
from pathlib import Path

from . import auth_core as db, library, rag_chain as rc
from .ingest import CrossProcessFileLock

ACTIVE = {"uploading", "queued", "processing", "committing"}


def remove_artifact(path, root):
    if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("Unexpected artifact path")
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()


def reconcile(owner, mode="audit", now=None):
    import faiss

    root = Path(rc.collection_root(owner))
    now = time.time() if now is None else now
    age = int(os.getenv("TEMP_FILE_TTL_SECONDS", 86400))
    findings = []
    removed = 0
    with CrossProcessFileLock(str(root / ".ingest.lock")):
        docs = library.list_docs(owner)
        by_id = {d["id"]: d for d in docs}
        active = any(d["status"] in ACTIVE for d in docs)
        path = rc.collection_index(owner)
        manifest = json.loads((root / "manifest.json").read_text()) if path else {}
        entries = manifest.get("documents", {})
        refs = set()
        consistent = True
        ids = []
        for doc_id, entry in entries.items():
            refs.update(p + ".txt" for p in entry["pages"])
            ids.extend(entry["chunks"])
            if doc_id not in by_id or len(entry["chunks"]) != by_id[doc_id]["chunks"]:
                findings.append({"issue": "manifest-document mismatch", "id": doc_id})
                consistent = False
        if path:
            try:
                n = faiss.read_index(str(Path(path, "index.faiss"))).ntotal
                positions = sorted(
                    p for e in entries.values() for p in e["vector_positions"]
                )
                if n != len(ids) or n != len(set(ids)) or positions != list(range(n)):
                    raise ValueError("Vector count or ID mismatch")
                if not Path(path, "index.pkl").is_file():
                    raise ValueError("Missing docstore")
                from .ingest import manifest_documents

                actual = rc.FAISS.load_local(
                    path, None, allow_dangerous_deserialization=True
                )
                if manifest_documents(actual) != entries:
                    raise ValueError("Manifest membership mismatch")
            except (RuntimeError, ValueError):
                findings.append({"issue": "invalid live index"})
                consistent = False
        for d in docs:
            if d["status"] == "completed" and d["id"] not in entries:
                findings.append({"issue": "missing manifest document", "id": d["id"]})
                consistent = False
        upload_root = Path(db.DATA_DIR, "uploads", root.name)
        originals = {d["id"] + ".pdf" for d in docs}
        for group, names in [(upload_root, originals), (root / "fulltext", refs)]:
            for name in names:
                if not (group / name).is_file():
                    findings.append({"issue": "missing artifact", "name": name})
                    consistent = False
        candidates = [
            (p, root, "staging") for p in root.glob("staging-*") if p.is_dir()
        ]
        candidates += [
            (p, root, "obsolete index")
            for p in root.glob("index-*")
            if str(p) != path and re.fullmatch("index-[0-9a-f]{32}", p.name)
        ]
        for group, known, suffix in [
            (upload_root, originals, ".pdf"),
            (root / "fulltext", refs, ".txt"),
            (root / "fulltext", {p.name for p in (root / "fulltext").glob("*.ocr.json")
                                if p.name.split(".pdf__p",1)[0] in entries}, ".ocr.json"),
        ]:
            candidates.extend(
                (p, group, "orphan")
                for p in group.glob("*" + suffix)
                if p.name not in known
            )
        for candidate, parent, kind in candidates:
            eligible = (
                consistent
                and not active
                and now - candidate.stat().st_mtime >= age
                and not candidate.is_symlink()
            )
            match = re.match(r"staging-([a-f0-9-]{36}|[a-f0-9]{32})-", candidate.name)
            if match and eligible:
                from .job_store import lease

                try:
                    with lease(match.group(1), blocking=False):
                        pass
                except BlockingIOError:
                    eligible = False
            findings.append(
                {"issue": kind, "name": candidate.name, "eligible": eligible}
            )
            if eligible and (
                mode == "repair" or (mode == "scheduled" and kind == "staging")
            ):
                remove_artifact(candidate, parent)
                removed += 1
        return {
            "owner": owner,
            "documents": len(docs),
            "storage_bytes": sum(d["storage_bytes"] for d in docs),
            "findings": findings,
            "removed": removed,
        }


def recover_jobs(owner, mode, now):
    from . import job_store, queueing
    from .main import tenant_lock
    from hashlib import file_digest

    ttl = int(os.getenv("STORAGE_RESERVATION_TTL_SECONDS", 900))
    with db._connect() as conn:
        rows = [
            dict(r)
            for r in library.execute(
                conn, "SELECT * FROM documents WHERE user_id=?", (owner,)
            )
        ]
    for job_id in {r["job_id"] for r in rows if r["status"] in ACTIVE}:
        job = job_store.get_job(job_id) or {}
        group = [r for r in rows if r["job_id"] == job_id]
        if (
            now - max(job.get("updated_at", 0), max(r["created_at"] for r in group))
            < ttl
        ):
            continue
        if mode not in {"scheduled", "repair"}:
            continue
        try:
            with job_store.lease(job_id, blocking=False), tenant_lock(owner):
                if queueing.REDIS_URL:
                    from rq.job import Job
                    from rq.exceptions import NoSuchJobError

                    try:
                        status = Job.fetch(
                            job_id, connection=queueing.redis_connection()
                        ).get_status()
                        if status in {"queued", "started", "scheduled", "deferred"}:
                            continue
                    except NoSuchJobError:
                        pass
                with db._connect() as conn:
                    for doc in group:
                        current = library.execute(
                            conn,
                            "SELECT status,job_id FROM documents WHERE id=?",
                            (doc["id"],),
                        ).fetchone()
                        if (
                            not current
                            or current["job_id"] != job_id
                            or current["status"] not in ACTIVE
                        ):
                            continue
                        path = Path(doc["path"])
                        if current["status"] == "uploading":
                            valid = False
                            if (
                                path.is_file()
                                and path.stat().st_size == doc["size_bytes"]
                            ):
                                with path.open("rb") as stream:
                                    valid = (
                                        file_digest(stream, "sha256").hexdigest()
                                        == doc["sha256"]
                                    )
                            if not valid:
                                path.unlink(missing_ok=True)
                                library.execute(
                                    conn,
                                    "DELETE FROM documents WHERE id=?",
                                    (doc["id"],),
                                )
                                continue
                        library.execute(
                            conn,
                            "UPDATE documents SET status='error',reserved_bytes=0,temp_reserved=0 WHERE id=?",
                            (doc["id"],),
                        )
                if job:
                    job_store.put_job(
                        job_id,
                        {
                            "status": "error",
                            "detail": "Worker stopped before completion. Re-index the retained PDF.",
                        },
                        expected=ACTIVE,
                    )
        except BlockingIOError:
            continue


def expire_indexes(owner, mode, now):
    from .main import tenant_lock, remove_document_index

    count = 0
    for doc in library.list_docs(owner):
        expiry = doc["index_expires_at"]
        if doc["status"] != "completed" or expiry is None or expiry > now:
            continue
        if mode in {"scheduled", "repair"}:
            with tenant_lock(owner):
                from fastapi import HTTPException

                try:
                    remove_document_index(
                        doc["id"], {"id": owner}, "expired", expected_expiry=expiry
                    )
                except HTTPException as exc:
                    if exc.status_code not in {404, 409}:
                        raise
        count += 1
    return count


def sweep(mode):
    with db._connect() as conn:
        owners = [r["id"] for r in conn.execute("SELECT id FROM users")]
    now = int(time.time())
    if mode in {"scheduled", "repair"}:
        with db._connect() as conn:
            library.execute(
                conn, "DELETE FROM storage_reservations WHERE expires_at<=?", (now,)
            )
    results = []
    for owner in owners:
        recover_jobs(owner, mode, now)
        retention = int(os.getenv("DOCUMENT_RETENTION_DAYS", 0))
        if retention > 0 and mode in {"scheduled", "repair"}:
            from .main import delete_document

            for doc in library.list_docs(owner):
                if (
                    doc["created_at"] + retention * 86400 <= now
                    and doc["status"] not in ACTIVE
                ):
                    delete_document(doc["id"], {"id": owner})
        expired = (
            expire_indexes(owner, mode, now)
            if os.getenv("INDEX_AUTO_CLEANUP_ENABLED", "true").lower() == "true"
            else 0
        )
        record = (
            reconcile(owner, mode)
            if mode != "scheduled"
            or os.getenv("STORAGE_RECONCILIATION_ENABLED", "true").lower() == "true"
            else {"removed": 0}
        )
        record["due_indexes"] = expired
        results.append(record)
    base = Path(rc.DB_FAISS_BASE)
    if (base / "manifest.json").exists() or (base / "db_faiss").exists():
        results.append(
            {"issue": "legacy index with unresolved ownership", "removed": 0}
        )
    roots = {Path(rc.collection_root(owner)).name for owner in owners}
    for path in (base / "users").glob("*"):
        if path.name not in roots:
            results.append({"issue": "unmapped tenant directory", "removed": 0})
    return results


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "mode",
        choices=["audit", "dry-run", "repair", "schedule", "purge-legacy-chats"],
        default="audit",
        nargs="?",
    )
    args = parser.parse_args()
    db.init_auth_db()
    if args.mode == "purge-legacy-chats":
        with db._connect() as conn:
            for table in ("chat_messages", "chats", "chat_histories"):
                conn.execute("DROP TABLE IF EXISTS " + table)
        return
    if args.mode != "schedule":
        print(json.dumps(sweep(args.mode), indent=2))
        return
    logging.basicConfig(level=logging.INFO)
    while True:
        result = sweep("scheduled")
        logging.info(
            "Storage sweep: %d accounts/findings, %d artifacts removed",
            len(result),
            sum(r["removed"] for r in result),
        )
        time.sleep(max(30, int(os.getenv("INDEX_CLEANUP_INTERVAL_SECONDS", 300))))


if __name__ == "__main__":
    main()
