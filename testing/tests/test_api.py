"""Integration fixtures use a private SQLite database and synthetic PDFs."""

import io
import base64
import hashlib
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
import httpx

# Set these before importing the application, independently of developer .env files.
scratch = tempfile.TemporaryDirectory()
os.environ.update(
    INDEX_TTL_SECONDS="43200",
    DOCUMENT_MAX_FILE_SIZE_MB="50",
    DOCUMENT_MAX_PAGES="0",
    AUTH_DATABASE_URL="sqlite:///test",
    AUTH_DB_PATH=str(Path(scratch.name, "auth.db")),
    REDIS_URL="",
    INGEST_QUEUE_REQUIRED="false",
    AUTH_SECRET="isolated-test-secret",
    GROQ_API_KEYS="offline-test",
    AI_MODEL_CATALOG_JSON="",
    TURNSTILE_REQUIRED="false",
    TURNSTILE_SITE_KEY="",
    TURNSTILE_SECRET_KEY="",
    RAG_WARMUP_ON_INGEST="false",
)
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
from langchain_core.embeddings import Embeddings
from backend import main, auth_core, ingest, ingest_worker, library


def sample_pdf(label):
    out = io.BytesIO()
    writer = PdfWriter()
    page = writer.add_blank_page(400, 300)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
    )
    content = DecodedStreamObject()
    content.set_data(f"BT /F1 14 Tf 24 210 Td ({label}) Tj ET".encode())
    page[NameObject("/Contents")] = writer._add_object(content)
    writer.write(out)
    return out.getvalue()


class OfflineEmbeddings(Embeddings):
    def embed_documents(self, texts):
        return [self.embed_query(t) for t in texts]

    def embed_query(self, text):
        return [1.0, float(len(text) % 11), 2.0, 3.0]


class ApiTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(tmp)
        for obj, key, value in [
            (main, "DATA_DIR", tmp),
            (auth_core, "DATA_DIR", tmp),
            (main.job_store, "JOB_DIR", str(self.root / "jobs")),
            (main.rc, "DB_FAISS_BASE", str(self.root / "vectors")),
            (auth_core, "AUTH_DB_PATH", str(self.root / "db")),
        ]:
            self.enterContext(patch.object(obj, key, value))
        auth_core.init_auth_db()
        self.enterContext(
            patch.object(
                main.rc.Resources, "embeddings", return_value=OfflineEmbeddings()
            )
        )
        self.client = TestClient(main.app)
        self.alice = self.register("alice")
        self.bob = self.register("bob")
        self.enterContext(patch.object(main, "_dispatch_ingest_job"))

    def register(self, name):
        res = self.client.post(
            "/api/auth/register",
            json={
                "name": name,
                "email": name + "@example.org",
                "password": "example-password",
            },
        )
        self.assertEqual(res.status_code, 200, res.text)
        return {"Authorization": "Bearer " + res.json()["token"]}

    def test_turnstile_is_verified_server_side_without_exposing_secret(self):
        seen = []

        def verify(request):
            seen.append(request.content.decode())
            if "response=offline" in seen[-1]:
                return httpx.Response(503)
            return httpx.Response(200, json={"success": "response=good" in seen[-1]})

        with (
            patch.object(auth_core, "TURNSTILE_ENABLED", True),
            patch.object(auth_core, "TURNSTILE_SITE_KEY", "public-test-key"),
            patch.object(auth_core, "TURNSTILE_SECRET_KEY", "private-test-key"),
            patch.object(auth_core, "sync_client", side_effect=lambda timeout: httpx.Client(transport=httpx.MockTransport(verify))),
        ):
            config = self.client.get("/api/auth/config").json()
            self.assertEqual(config["turnstile_site_key"], "public-test-key")
            self.assertNotIn("private-test-key", json.dumps(config))
            credentials = {"email": "alice@example.org", "password": "example-password"}
            self.assertEqual(self.client.post("/api/auth/login", json=credentials).status_code, 400)
            self.assertEqual(self.client.post("/api/auth/register", json={"name": "c", **credentials}).status_code, 400)
            self.assertEqual(self.client.post("/api/auth/login", json={**credentials, "captcha_token": "bad"}).status_code, 400)
            self.assertEqual(self.client.post("/api/auth/login", json={**credentials, "captcha_token": "offline"}).status_code, 503)
            self.assertEqual(self.client.post("/api/auth/login", json={**credentials, "captcha_token": "good"}).status_code, 200)
            self.assertEqual(self.client.post("/api/auth/register", json={"name": "c", "email": "c@example.org", "password": "example-password", "captcha_token": "good"}).status_code, 200)
        self.assertTrue(all("secret=private-test-key" in body for body in seen))

    def test_legacy_password_hash_upgrades_after_login(self):
        salt = b"legacy-test-salt"
        encode = lambda value: base64.urlsafe_b64encode(value).decode().rstrip("=")
        digest = hashlib.pbkdf2_hmac("sha256", b"example-password", salt, 180_000)
        legacy = f"pbkdf2_sha256${encode(salt)}${encode(digest)}"
        with auth_core._connect() as conn:
            conn.execute("UPDATE users SET password_hash = ? WHERE email = ?", (legacy, "alice@example.org"))
        self.assertEqual(self.client.post("/api/auth/login", json={"email": "alice@example.org", "password": "example-password"}).status_code, 200)
        stored = auth_core._one("SELECT password_hash FROM users WHERE email = ?", ("alice@example.org",))["password_hash"]
        self.assertTrue(stored.startswith("pbkdf2_sha256$600000$"))

    def upload(self, name="notes", owner=None):
        response = self.client.post(
            "/api/upload",
            headers=owner or self.alice,
            files={"file": (name + ".pdf", sample_pdf(name), "application/pdf")},
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def run_job(self, job):
        paths = main.job_store.get_job(job["job_id"])["files"]
        self.assertTrue(ingest_worker.run_ingest_job(job["job_id"], paths))
        self.assertFalse(ingest_worker.run_ingest_job(job["job_id"], paths))

    def test_status_queue_validation_auth(self):
        self.assertEqual(self.client.get("/api/live").status_code, 200)
        self.assertEqual(self.client.get("/metrics").status_code, 200)
        self.assertEqual(self.client.get("/api/documents").status_code, 401)
        with (
            patch.object(main, "INGEST_QUEUE_REQUIRED", True),
            patch.object(main, "queue_status", return_value={"ready": False}),
        ):
            self.assertEqual(self.client.get("/api/ready").status_code, 503)
            self.assertEqual(
                self.client.post(
                    "/api/upload", headers=self.alice, files={"file": ("a.pdf", b"x")}
                ).status_code,
                503,
            )
        for name in ["text.txt", "fake.pdf"]:
            self.assertEqual(
                self.client.post(
                    "/api/upload",
                    headers=self.alice,
                    files={"file": (name, b"invalid")},
                ).status_code,
                400,
            )

    def test_pdf_upload_size_and_page_limits(self):
        limit = 50 * 1024**2
        self.assertEqual(library.limits()["file"], limit)
        payload = {"files": [{"filename": "Other lecture.PDF", "size_bytes": limit, "pages": 201}]}
        response = self.client.post("/api/storage/preflight", headers=self.alice, json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        payload["files"][0]["size_bytes"] += 1
        self.assertEqual(self.client.post("/api/storage/preflight", headers=self.alice, json=payload).status_code, 400)
        writer = PdfWriter()
        for _ in range(201):
            writer.add_blank_page(200, 200)
        stream = DecodedStreamObject()
        stream.set_data(b"x" * (25 * 1024**2))
        writer._add_object(stream)
        out = io.BytesIO()
        writer.write(out)
        blob = out.getvalue()
        self.assertGreater(len(blob), 24 * 1024**2)
        with patch.dict(os.environ, DOCUMENT_MAX_PAGES="200"):
            rejected = self.client.post("/api/upload", headers=self.alice,
                files={"file": ("Other lecture.PDF", blob, "application/octet-stream")})
            self.assertEqual(rejected.status_code, 400)
        accepted = self.client.post("/api/upload", headers=self.alice,
            files={"file": ("Other lecture.PDF", blob, "application/octet-stream")})
        self.assertEqual(accepted.status_code, 200, accepted.text)
        self.assertTrue(accepted.json()["document_ids"])
        # Exact streamed-byte boundary, independent of claimed multipart size.
        import asyncio
        from fastapi import UploadFile, HTTPException
        for extra in (0, 1):
            with tempfile.TemporaryFile() as source:
                source.write(b"%PDF-1.7\n")
                source.seek(limit + extra - 1)
                source.write(b"\n")
                source.seek(0)
                upload = UploadFile(source, filename="boundary.pdf")
                target = str(self.root / f"boundary-{extra}.pdf")
                if extra:
                    with self.assertRaises(HTTPException) as error:
                        asyncio.run(main._save_upload_file(upload, target))
                    self.assertEqual(error.exception.status_code, 413)
                else:
                    self.assertEqual(asyncio.run(main._save_upload_file(upload, target)), limit)

    def test_concurrent_duplicate_and_distinct_owners(self):
        with ThreadPoolExecutor(2) as ex:
            uploads = list(ex.map(lambda _: self.upload(), range(2)))
        self.assertEqual(uploads[0]["job_id"], uploads[1]["job_id"])
        self.assertTrue(any(u["reused"] for u in uploads))
        other = self.upload(owner=self.bob)
        self.assertNotEqual(other["job_id"], uploads[0]["job_id"])
        self.assertEqual(
            len(
                self.client.get("/api/documents", headers=self.alice).json()[
                    "documents"
                ]
            ),
            1,
        )

    def test_quota_and_cancel(self):
        with patch.dict(os.environ, DOCUMENT_MAX_COUNT_PER_USER="1"):
            job = self.upload()
            res = self.client.post(
                "/api/upload",
                headers=self.alice,
                files={"file": ("x.pdf", sample_pdf("other"))},
            )
            self.assertEqual(res.status_code, 413)
        path = "/api/upload/cancel/" + job["job_id"]
        self.assertEqual(self.client.post(path, headers=self.bob).status_code, 404)
        self.assertEqual(
            self.client.post(path, headers=self.alice).json()["status"], "canceled"
        )
        self.assertEqual(
            self.client.get("/api/storage", headers=self.alice).json()[
                "reserved_bytes"
            ],
            0,
        )
        with patch.dict(os.environ, DOCUMENT_MAX_TOTAL_STORAGE_MB="0"):
            self.assertEqual(
                self.client.post(
                    "/api/upload",
                    headers=self.bob,
                    files={"file": ("x.pdf", sample_pdf("x"))},
                ).status_code,
                413,
            )

    def test_merge_delete_isolation_and_failed_publication(self):
        a, b = self.upload("anatomy"), self.upload("lectures")
        self.run_job(a)
        self.run_job(b)
        owner = main.job_store.get_job(a["job_id"])["owner_user_id"]

        def manifest():
            return json.loads(
                Path(main.rc.collection_root(owner), "manifest.json").read_text()
            )

        first, second = a["document_ids"][0], b["document_ids"][0]
        original = manifest()
        self.assertEqual(set(original["documents"]), {first, second})
        chunk = original["documents"][first]["chunks"][0]
        for url in [
            "/api/source/" + chunk,
            "/api/pdf/" + chunk,
            "/api/documents/" + first + "/pdf",
            "/api/upload/status/" + a["job_id"],
        ]:
            self.assertEqual(self.client.get(url, headers=self.bob).status_code, 404)
            self.assertEqual(self.client.get(url, headers=self.alice).status_code, 200)
        self.assertEqual(
            self.client.delete("/api/documents/" + first, headers=self.bob).status_code,
            404,
        )
        with patch.object(
            ingest, "publish_collection", side_effect=OSError("simulated disk full")
        ):
            with self.assertRaises(OSError):
                self.client.delete("/api/documents/" + first, headers=self.alice)
        self.assertEqual(original, manifest())
        self.assertEqual(
            self.client.delete(
                "/api/documents/" + first, headers=self.alice
            ).status_code,
            200,
        )
        self.assertEqual(set(manifest()["documents"]), {second})
        self.assertFalse(
            Path(main.rc.collection_root(owner), original["path"]).exists()
        )
        self.assertEqual(
            self.client.get("/api/source/" + chunk, headers=self.alice).status_code, 404
        )

    def test_chat_context_is_request_only(self):
        job = self.upload()
        self.run_job(job)
        marker = "PRIVATE_CONTEXT_71"
        with patch.object(
            main.providers, "completion", return_value=iter(["response"])
        ) as completion:
            res = self.client.post(
                "/api/ask/stream",
                headers=self.alice,
                json={
                    "question": "Explain it",
                    "history": [{"role": "user", "content": marker}],
                },
            )
            self.assertIn('"type": "done"', res.text)
            self.assertIn(marker, completion.call_args.args[1])
        self.assertEqual(res.headers["cache-control"], "no-store")
        self.assertEqual(
            self.client.get("/api/chat-history", headers=self.alice).status_code, 404
        )
        self.assertNotIn(marker.encode(), Path(auth_core.AUTH_DB_PATH).read_bytes())
        with auth_core._connect() as conn:
            tables = [
                r["name"]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            ]
        self.assertFalse(any("chat" in t for t in tables))
        response = self.client.post(
            "/api/ask/stream",
            headers=self.alice,
            json={"question": "test", "model": "not-allowed"},
        )
        self.assertEqual(response.status_code, 400)

    def test_fallback_only_before_first_token(self):
        self.run_job(self.upload())
        payload = dict(question="Explain it", provider="primary", model="a",
                       fallback_provider="backup", fallback_model="b")
        for interrupted in (False, True):
            calls = []
            def generate(selection, prompt, stream):
                calls.append(selection)
                if selection == ("primary", "a"):
                    if interrupted:
                        yield "partial"
                    raise RuntimeError("simulated interruption")
                yield "answer"

            with patch.object(main.providers, "select", side_effect=lambda p,m: (p,m)), patch.object(
                main.providers, "completion", side_effect=generate
            ):
                response = self.client.post("/api/ask/stream", headers=self.alice, json=payload)
            last = json.loads(response.text.splitlines()[-1])
            if interrupted:
                self.assertEqual(last["type"], "error")
                self.assertEqual(calls, [("primary", "a")])
            else:
                self.assertEqual((last["type"], last["provider"], last["model"]), ("done", "backup", "b"))
                self.assertEqual(calls, [("primary", "a"), ("backup", "b")])

    def test_document_subset_cannot_expand_retrieval_scope(self):
        fixtures = [
            dict(id="a", status="completed", index_expires_at=9999999999, collection_id="s"),
            dict(id="b", status="completed", index_expires_at=9999999999, collection_id="s"),
            dict(id="c", status="expired", collection_id="s"),
        ]
        token = main.rc.selected_documents.set(None)
        try:
            with patch.object(main.library, "list_docs", return_value=fixtures) as lists:
                main.select_documents({"id": "owner"}, None, "s", ["b", "c", "unknown"])
                lists.assert_called_once_with("owner")
                self.assertEqual(main.rc.selected_documents.get(), {"b"})
                main.select_documents({"id": "owner"}, None, None, [])
                self.assertEqual(main.rc.selected_documents.get(), set())
        finally:
            main.rc.selected_documents.reset(token)

    def test_expiry_reindex_and_stale_cleanup(self):
        from backend.maintenance import expire_indexes

        job = self.upload()
        self.run_job(job)
        doc_id = job["document_ids"][0]
        owner = main.job_store.get_job(job["job_id"])["owner_user_id"]
        info = self.client.get("/api/documents/" + doc_id, headers=self.alice).json()
        self.assertEqual(info["index_expires_at"] - info["indexed_at"], 43200)
        with auth_core._connect() as conn:
            conn.execute("UPDATE documents SET index_expires_at=1")
        with patch.object(
            main.providers,
            "completion",
            side_effect=AssertionError("expired context was used"),
        ):
            res = self.client.post(
                "/api/ask", headers=self.alice, data={"question": "Explain notes"}
            )
            self.assertEqual(res.status_code, 422)
        self.assertEqual(expire_indexes(owner, "scheduled", 2), 1)
        self.assertEqual(expire_indexes(owner, "scheduled", 2), 0)
        self.assertIsNone(main.rc.collection_index(owner))
        self.assertEqual(
            self.client.get(
                "/api/documents/" + doc_id + "/pdf", headers=self.alice
            ).status_code,
            200,
        )
        again = self.client.post(
            "/api/documents/" + doc_id + "/reindex", headers=self.alice
        )
        self.assertEqual(again.status_code, 200, again.text)
        self.run_job(again.json())
        main.remove_document_index(doc_id, {"id": owner}, "expired", expected_expiry=1)
        self.assertTrue(main.rc.collection_index(owner))
        self.assertEqual(len(library.list_docs(owner)), 1)

    def test_reservations_protect_capacity_and_owner(self):
        body = {"files": [{"filename": "a.pdf", "size_bytes": len(sample_pdf("a"))}]}
        args = dict(headers=self.alice, json=body)
        pre = self.client.post("/api/storage/preflight", **args).json()
        self.assertTrue(pre["fits"])
        self.assertGreater(pre["estimated_index_high"], pre["estimated_index_low"])
        ticket = self.client.post("/api/storage/prepare-upload", **args).json()[
            "reservation_id"
        ]
        now = self.client.get("/api/storage/summary", headers=self.alice).json()
        self.assertEqual(now["reserved_index_bytes"], pre["estimated_index_high"])
        self.assertEqual(now["temporary_reserved_bytes"], pre["temporary_bytes"])
        self.assertNotIn("filename", str(now))
        form = {"reservation_id": ticket}
        upload = [("files", ("a.pdf", sample_pdf("a"), "application/pdf"))]
        self.assertEqual(
            self.client.post(
                "/api/upload/batch", headers=self.bob, files=upload, data=form
            ).status_code,
            409,
        )
        res = self.client.post(
            "/api/upload/batch", headers=self.alice, files=upload, data=form
        )
        self.assertEqual(res.status_code, 200, res.text)
        self.run_job(res.json())
        self.assertEqual(
            self.client.get("/api/storage/summary", headers=self.alice).json()[
                "reserved_index_bytes"
            ],
            0,
        )
        with patch.dict(os.environ, INDEX_STORAGE_GLOBAL_QUOTA_MB="0"):
            result = self.client.post("/api/storage/preflight", **args).json()
            self.assertFalse(result["fits"])
            self.assertGreater(result["shortfall"], 0)

    def test_concurrent_ingest_delete_and_reconciliation(self):
        from backend.maintenance import reconcile

        a, b = self.upload("summer"), self.upload("winter")
        self.run_job(a)
        first = a["document_ids"][0]
        with ThreadPoolExecutor(2) as pool:
            deleting = pool.submit(
                self.client.delete,
                "/api/documents/" + first + "/index",
                headers=self.alice,
            )
            indexing = pool.submit(self.run_job, b)
            self.assertEqual(deleting.result().status_code, 200)
            indexing.result()
        owner = main.job_store.get_job(a["job_id"])["owner_user_id"]
        audit = reconcile(owner)
        self.assertEqual(audit["findings"], [])
        root = Path(main.rc.collection_root(owner))
        orphan = root / "staging-abandoned"
        orphan.mkdir()
        os.utime(orphan, (1, 1))
        self.assertTrue(reconcile(owner, "dry-run")["findings"])
        self.assertTrue(orphan.exists())
        self.assertEqual(reconcile(owner, "repair")["removed"], 1)
        self.assertTrue(Path(main.rc.collection_index(owner)).exists())

    def test_partial_index_retains_page_numbers_and_file_outcomes(self):
        from pypdf import PdfReader
        from testing.compose_smoke import scan_pdf
        scan = scan_pdf()
        writer = PdfWriter()
        for number in range(1, 61):
            blob = scan if number == 45 else sample_pdf(f"Study section {number}")
            writer.add_page(PdfReader(io.BytesIO(blob)).pages[0])
        out = io.BytesIO()
        writer.write(out)
        originals = {"mixed.pdf": out.getvalue(), "scan.pdf": scan, "notes.pdf": sample_pdf("notes")}
        files = [{"filename": name, "size_bytes": len(data), "pages": 60 if name == "mixed.pdf" else 1}
                 for name, data in originals.items()]
        ticket = self.client.post("/api/storage/prepare-upload", headers=self.alice,
                                  json={"files": files}).json()["reservation_id"]
        response = self.client.post("/api/upload/batch", headers=self.alice,
                                    files=[("files", (n, b, "application/pdf")) for n, b in originals.items()],
                                    data={"reservation_id": ticket})
        self.assertEqual(response.status_code, 200, response.text)
        self.enterContext(patch.object(ingest, "PAGE_BATCH_SIZE", 8))
        self.run_job(response.json())
        state = main.job_store.get_job(response.json()["job_id"])
        self.assertEqual((state["processed_pages"], state["extracted_pages"], state["blank_pages"],
                          state["skipped_page_count"]), (62, 60, 0, 2))
        self.assertEqual({r["filename"]: r["pages"] for r in state["skipped_pages"]},
                         {"mixed.pdf": [45], "scan.pdf": [1]})
        docs = self.client.get("/api/documents", headers=self.alice).json()["documents"]
        self.assertEqual({d["filename"]: d["index_status"] for d in docs},
                         {"mixed.pdf": "completed", "scan.pdf": "error", "notes.pdf": "completed"})
        mixed = next(d for d in docs if d["filename"] == "mixed.pdf")
        self.assertEqual(mixed["skipped_pages"], [45])
        self.assertEqual(self.client.get("/api/documents/" + mixed["id"] + "/pdf",
                                         headers=self.alice).content, originals["mixed.pdf"])
        store = ingest.FAISS.load_local(main.rc.collection_index(state["owner_user_id"]),
                                        OfflineEmbeddings(), allow_dangerous_deserialization=True)
        pages = [d.metadata for d in store.similarity_search("Study section", k=62)
                 if d.metadata["filename"] == "mixed.pdf"]
        self.assertEqual(sorted(main.rc.display_page(m["page"], m) for m in pages),
                         [n for n in range(1, 61) if n != 45])

    def test_genuine_scanned_page(self):
        from PIL import Image, ImageDraw, ImageFont

        image = Image.new("RGB", (900, 250), "white")
        font = ImageFont.load_default(size=42)
        ImageDraw.Draw(image).text(
            (35, 55), "STUDY NOTES PAGE ONE", font=font, fill="black"
        )
        data = io.BytesIO()
        image.save(data, format="PDF", resolution=120)
        from pypdf import PdfReader
        writer = PdfWriter()
        for blob in (data.getvalue(), data.getvalue(), data.getvalue()):
            writer.add_page(PdfReader(io.BytesIO(blob)).pages[0])
        data = io.BytesIO()
        writer.write(data)
        self.enterContext(patch.object(ingest, "PAGE_BATCH_SIZE", 1))
        self.run_job(self.upload("previous"))
        response = self.client.post(
            "/api/upload",
            headers=self.alice,
            files={"file": ("scan.pdf", data.getvalue())},
        )
        self.assertEqual(response.status_code, 200, response.text)
        job_id = response.json()["job_id"]
        job = main.job_store.get_job(job_id)
        active = Path(main.rc.collection_index(job["owner_user_id"]))
        before = (active / "index.faiss").read_bytes()
        self.assertFalse(ingest_worker.run_ingest_job(job_id, job["files"]))
        state = main.job_store.get_job(job_id)
        self.assertEqual(state["status"], "error")
        self.assertIn("scan.pdf", state["detail"])
        self.assertEqual(state["skipped_pages"][0]["pages"], [1, 2, 3])
        self.assertIn("No usable text", state["detail"])
        self.assertEqual(Path(job["files"][0]).read_bytes(), data.getvalue())
        self.assertEqual((active / "index.faiss").read_bytes(), before)

    def test_selective_release_validates_all_owners_and_reserves(self):
        a = self.upload("alpha")
        b = self.upload("beta", self.bob)
        self.run_job(a)
        self.run_job(b)
        aid, bid = a["document_ids"][0], b["document_ids"][0]
        files = [{"filename": "new.pdf", "size_bytes": 3000, "pages": 2}]
        denied = self.client.post(
            "/api/storage/prepare-upload",
            headers=self.alice,
            json={"files": files, "remove_index_ids": [aid, bid]},
        )
        self.assertEqual(denied.status_code, 404)
        self.assertEqual(
            self.client.get("/api/documents/" + aid, headers=self.alice).json()[
                "index_status"
            ],
            "completed",
        )
        ready = self.client.post(
            "/api/storage/prepare-upload",
            headers=self.alice,
            json={"files": files, "remove_index_ids": [aid]},
        )
        self.assertEqual(ready.status_code, 200, ready.text)
        self.assertTrue(ready.json()["reservation_id"])
        info = self.client.get("/api/documents/" + aid, headers=self.alice).json()
        self.assertEqual(info["index_size_bytes"], 0)
        self.assertEqual(info["index_status"], "removed")
        self.assertEqual(
            self.client.get(
                "/api/documents/" + aid + "/pdf", headers=self.alice
            ).status_code,
            200,
        )

    def test_accounted_index_bytes_and_abandoned_upload(self):
        from backend.maintenance import recover_jobs

        job = self.upload("synthetic")
        owner = main.job_store.get_job(job["job_id"])["owner_user_id"]
        self.run_job(job)
        root = Path(main.rc.collection_root(owner))
        actual = sum(
            p.stat().st_size
            for p in root.rglob("*")
            if p.is_file() and p.name != ".ingest.lock"
        )
        summary = self.client.get("/api/storage/summary", headers=self.alice).json()
        self.assertEqual(summary["user_index_bytes"], actual)
        unused = self.upload("abandoned")
        uid = unused["document_ids"][0]
        with patch.dict(os.environ, STORAGE_RESERVATION_TTL_SECONDS="0"):
            recover_jobs(owner, "repair", int(__import__("time").time()) + 5)
        row = self.client.get("/api/documents/" + uid, headers=self.alice).json()
        self.assertEqual(row["status"], "error")
        self.assertEqual(row["reserved_bytes"], 0)
        self.assertEqual(
            self.client.get(
                "/api/documents/" + uid + "/pdf", headers=self.alice
            ).status_code,
            200,
        )

    def test_cooperative_cancel_prevents_publication(self):
        import threading

        job = self.upload("cancel test")
        job_id = job["job_id"]
        stored = main.job_store.get_job(job_id)
        entered, release = threading.Event(), threading.Event()
        original = ingest.process_pdf

        def extract(*args, **kwargs):
            entered.set()
            self.assertTrue(release.wait(5))
            return original(*args, **kwargs)

        with (
            patch.object(ingest, "process_pdf", side_effect=extract),
            ThreadPoolExecutor(1) as pool,
        ):
            run = pool.submit(ingest_worker.run_ingest_job, job_id, stored["files"])
            self.assertTrue(entered.wait(5))
            res = self.client.post("/api/upload/cancel/" + job_id, headers=self.alice)
            release.set()
            self.assertEqual(res.status_code, 200)
            self.assertFalse(run.result())
        self.assertIsNone(main.rc.collection_index(stored["owner_user_id"]))
        self.assertEqual(main.job_store.get_job(job_id)["status"], "canceled")
