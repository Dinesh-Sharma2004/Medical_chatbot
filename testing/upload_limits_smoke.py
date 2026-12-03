"""Live upload limits/TTL check; creates synthetic documents, never deletes originals."""
import io
import json
import secrets
import time
import uuid
import httpx
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject

LIMIT = 50 * 1024**2

def fixture():
    writer = PdfWriter()
    for _ in range(201):
        writer.add_blank_page(200, 200)
    # One readable page, plus blank pages to exercise the removed page cap.
    import fitz
    with fitz.open() as pdf:
        pdf.new_page().insert_text((30, 60), "Synthetic lecture about human anatomy")
        writer.add_page(PdfReader(io.BytesIO(pdf.tobytes())).pages[0])
    padding = DecodedStreamObject()
    writer._add_object(padding)
    count = LIMIT - 40000
    for _ in range(5):
        padding.set_data(b"x" * count)
        out = io.BytesIO()
        writer.write(out)
        result = out.getvalue()
        if len(result) == LIMIT:
            return result
        count += LIMIT - len(result)
    raise AssertionError("Could not create exact-size PDF")

with httpx.Client(base_url="http://frontend:8080/api", timeout=120, trust_env=False) as client:
    response = client.post("/auth/register", json={"name":"Upload limit validation",
        "email":uuid.uuid4().hex+"@example.invalid", "password":secrets.token_urlsafe(24)})
    response.raise_for_status()
    client.headers["Authorization"] = "Bearer " + response.json()["token"]
    blob = fixture()
    metadata = {"files":[{"filename":"Different medical lecture.PDF", "pages":202,"size_bytes":len(blob)}]}
    prepared = client.post("/storage/prepare-upload", json=metadata)
    prepared.raise_for_status()
    uploaded = client.post("/upload/batch", data={"reservation_id":prepared.json()["reservation_id"]},
        files=[("files", ("Different medical lecture.PDF", blob, "application/octet-stream"))])
    uploaded.raise_for_status()
    job = uploaded.json()
    oversized = client.post("/upload", files={"file":("Too large.pdf", blob+b"\n", "application/pdf")})
    assert oversized.status_code == 413, oversized.text
    deadline = time.monotonic()+300
    while time.monotonic() < deadline:
        state = client.get("/ingest/"+job["job_id"]).json()
        if state["status"] in {"completed", "error", "canceled"}:
            break
        time.sleep(1)
    assert state["status"] == "completed", state
    document = client.get("/documents/"+job["document_ids"][0]).json()
    assert document["pages"] == 202, document
    assert document["index_expires_at"]-document["indexed_at"] == 43200, document
    print(json.dumps({"accepted_bytes":len(blob),"accepted_pages":202,
        "oversized_status":oversized.status_code,"index_lifetime_seconds":43200,"index_completed":True}))
