"""Exercise the live Nginx/API/RQ stack using a new synthetic account and documents."""

import argparse
import io
import json
import secrets
import time
import uuid

import httpx
from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject


def text_pdf():
    out = io.BytesIO()
    writer = PdfWriter()
    page = writer.add_blank_page(500, 300)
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
    text = DecodedStreamObject()
    text.set_data(
        b"BT /F1 14 Tf 20 200 Td (Synthetic anatomy lecture. The chapter review code is ALPHA.) Tj ET"
    )
    page[NameObject("/Contents")] = writer._add_object(text)
    writer.write(out)
    return out.getvalue()


def scan_pdf():
    out = io.BytesIO()
    image = Image.new("RGB", (950, 220), "white")
    font = ImageFont.load_default(size=40)
    ImageDraw.Draw(image).text(
        (20, 50), "ANATOMY LECTURE PAGE TWO", font=font, fill="black"
    )
    image.save(out, format="PDF", resolution=110)
    return out.getvalue()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8080")
    parser.add_argument("--check-chat", action="store_true")
    parser.add_argument(
        "--exercise-expiry",
        action="store_true",
        help="Inside the isolated Compose project, advance only this fixture document deadline",
    )
    args = parser.parse_args()
    with httpx.Client(base_url=args.base, timeout=150, trust_env=False) as client:

        def api(method, path, **kwargs):
            res = client.request(method, "/api" + path, **kwargs)
            if res.is_error:
                raise RuntimeError(f"{method} {path} failed ({res.status_code})")
            return res.json()

        def wait_job(name, job, expected="completed"):
            start = time.monotonic()
            stage = ""
            while time.monotonic() - start < 600:
                state = api("GET", "/ingest/" + job["job_id"])
                if stage != state["stage"]:
                    stage = state["stage"]
                    print(f"{name}: {stage}", flush=True)
                if state["status"] == expected:
                    return state
                if state["status"] in {"completed", "error", "canceled"}:
                    raise RuntimeError(f"{name}: {state['detail']}")
                time.sleep(2)
            else:
                raise TimeoutError(name + " ingestion timed out")

        assert api("GET", "/ready")["queue_ready"]
        account = api(
            "POST",
            "/auth/register",
            json={
                "email": uuid.uuid4().hex + "@example.invalid",
                "password": secrets.token_urlsafe(18),
                "name": "Compose smoke test",
            },
        )
        client.headers["Authorization"] = "Bearer " + account["token"]
        doc_ids = []
        for name, blob in [("lecture.pdf", text_pdf()), ("scan.pdf", scan_pdf())]:
            files = {"files": [{"filename": name, "size_bytes": len(blob), "pages": 1}]}
            assert api("POST", "/storage/preflight", json=files)["fits"]
            ticket = api("POST", "/storage/prepare-upload", json=files)
            job = api(
                "POST",
                "/upload/batch",
                files={"files": (name, blob, "application/pdf")},
                data={"reservation_id": ticket["reservation_id"]},
            )
            doc_ids += job["document_ids"]
            state = wait_job(name, job, "error" if name == "scan.pdf" else "completed")
            if name == "scan.pdf":
                assert state["skipped_pages"][0]["pages"] == [1]
                assert client.get("/api/documents/" + doc_ids[-1] + "/pdf").content == blob
        docs = api("GET", "/documents")["documents"]
        assert any(d["chunks"] > 0 and d["embeddings"] == d["chunks"] for d in docs)
        assert len(docs) == 2
        chat_ok = False
        if args.check_chat:
            res = client.post(
                "/api/ask/stream",
                json={
                    "document_id": doc_ids[0],
                    "question": "Which chapter review label appears in the synthetic anatomy lecture?",
                },
            )
            if res.is_success:
                events = [
                    json.loads(line) for line in res.text.splitlines() if line.strip()
                ]
                sources = next(
                    (e["sources"] for e in events if e["type"] == "sources"), []
                )
                chat_ok = bool(
                    sources
                    and any(e["type"] == "partial" for e in events)
                    and events[-1]["type"] == "done"
                    and "ALPHA"
                    in "".join(
                        e.get("text", "") for e in events if e["type"] == "partial"
                    ).upper()
                )
                if sources:
                    assert (
                        sources[0]["filename"] == "lecture.pdf"
                        and sources[0]["page"] == 1
                    )
                    assert client.get(
                        "/api/pdf/" + sources[0]["doc_id"]
                    ).content.startswith(b"%PDF")
                if not chat_ok:
                    print(
                        "Generation error:",
                        next(
                            (
                                e.get("message", "")
                                for e in events
                                if e["type"] == "error"
                            ),
                            "incomplete response",
                        ),
                    )
            else:
                print("Generation HTTP status", res.status_code)
        if args.exercise_expiry:
            from backend import auth_core, library, maintenance

            assert auth_core.DB_BACKEND == "postgres"
            owner = account["user"]["id"]
            fixture = doc_ids[0]
            with auth_core._connect() as conn:
                changed = library.execute(
                    conn,
                    "UPDATE documents SET index_expires_at=? WHERE id=? AND user_id=? AND status='completed'",
                    (int(time.time()) - 1, fixture, owner),
                )
                assert changed.rowcount == 1
            maintenance.expire_indexes(owner, "scheduled", int(time.time()))
            expired = api("GET", "/documents/" + fixture)
            assert (
                expired["index_status"] == "expired"
                and expired["index_size_bytes"] == 0
            )
            assert client.get("/api/documents/" + fixture + "/pdf").content.startswith(
                b"%PDF"
            )
            wait_job(
                "re-index retained PDF",
                api("POST", "/documents/" + fixture + "/reindex"),
            )
            renewed = api("GET", "/documents/" + fixture)
            assert (
                renewed["id"] == fixture and renewed["index_expires_at"] > time.time()
            )
            print(
                "Verified PostgreSQL expiry, physical cleanup and re-indexing through RQ."
            )
        api("DELETE", "/documents/" + doc_ids[0] + "/index")
        assert client.get("/api/documents/" + doc_ids[0] + "/pdf").content.startswith(
            b"%PDF"
        )
        assert api("GET", "/documents/" + doc_ids[1])["index_status"] == "error"
        for doc in doc_ids:
            api("DELETE", "/documents/" + doc)
        assert not api("GET", "/documents")["documents"]
        print(
            "Verified native indexing, scan rejection, index-only deletion, retained original and full deletion."
        )
        if args.check_chat and not chat_ok:
            raise RuntimeError("Live provider generation did not pass")
        if chat_ok:
            print("Verified live generation and source PDF page.")


if __name__ == "__main__":
    main()
