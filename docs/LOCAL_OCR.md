# Initial hybrid PaddleOCR validation

**Historical single-worker snapshot:** settings and counts below describe the initial implementation. The current parallel-range design and remaining validation are in [Parallel OCR](PARALLEL_OCR.md). Do not use the old one-worker limit as the current configuration.

Validated locally on 2026-12-03. No commits, pushes, AWS actions, volume removal or original-PDF deletion were performed.

## Engine and architecture

The isolated OCR image pins PaddleOCR 3.8.0, PaddleX 3.8.0 and ONNX Runtime 1.32.0. Both `PP-OCRv6_small_det` and `PP-OCRv6_small_rec` initialized from official ONNX artifacts and performed real CPU inference. Models are cached in `ocr-model-cache`, outside image layers. FastAPI and the ingestion image do not install PaddleOCR.

Native extraction retains PDFium → PyMuPDF → PyPDF → Poppler priority. Nonblank pages without sufficient native text go to the independent `ocr` RQ queue. One persistent `SimpleWorker` initializes the model before advertising readiness and processes one page at a time. Explicit ONNX intra/inter-op thread limits avoid oversubscription. The local override fixes one replica, one in-flight task per ingestion process, 180 DPI, a 12-million-pixel ceiling, a 60-second execution timeout and a 1,400-MiB worker memory limit. The base/production Compose settings are unchanged. Replicas can be scaled with Compose for a separately measured larger host; do not scale this WSL profile above one.

Only a parent ingestion ID, document ID and original page number cross the queue. The worker resolves the hashed owner upload directory, checks the document against the parent job's registered inputs, rejects path escapes and rechecks parent status before returning results. Queued work is canceled on coordinator exit. Active work checks cancellation between inference attempts and cannot publish an index. RQ retries execution failures once; a separate maximum two recognition attempts changes resolution and preprocessing for poor results. Coordinator waits are bounded and expired RQ executions are recovered through the started-job registry. Redis, timeout and worker failures remain ingestion errors, never ordinary skipped pages.

The retry uses mild contrast enhancement, edge-preserving noise filtering and bounded deskew, without numerical substitutions. PDF rotation is normalized before ordering text. Bounding boxes group rows and infer clear column gutters; aligned short cells remain pipe-separated table rows with a verification warning. Raw recognition lines, confidence, polygons, attempts and timing are retained in `.ocr.json` sidecars. Sidecars count toward document storage and follow index deletion/maintenance lifecycle. Text enters the same ordered chunking, FastEmbed and atomic FAISS publication path as native text. Durable per-document summaries expose native/OCR/blank/skipped counts and page warnings after refresh. Failure summaries are also retained.

## Measured results

Final standalone benchmark: 1.22 seconds cached model initialization, 1.25 seconds mean per small synthetic page, 686.8 MiB peak process RSS, 87.7% of one CPU core over the measured run. Total benchmark wall time was 15.34 seconds, including fixture generation and initialization. The original cold download/init took 15.91 seconds. These are measurements, not throughput guarantees for full-size textbook pages.

Five ground-truth fixtures cover dosage decimals/percentages, faint scans, PDF rotation, tables and two-column prose. A sixth deliberately raises the confidence threshold to exercise the changed-preprocessing/higher-DPI retry. All six retained the expected text with measured CER=0 and WER=0; the forced retry performed exactly two attempts. These short, clean synthetic fixtures do not establish medical-document accuracy.

Live validation used two PDFs totaling five pages: two native pages, one recovered scan, one blank and one unreadable page. Three FAISS vectors were published; the unreadable page remained explicitly skipped. The final verification took 20.91 seconds including upload, ingestion and retrieval checks. The recovered scan took 1.378 seconds; measured queue wait was 11 ms. Tests verified OCR retrieval, fulltext, original page-2 citations, the cited-PDF endpoint, document filtering and cross-user access denial. A separate live upload canceled during OCR produced no index. Synthetic accounts and uploaded fixtures remain in the local validation database.

An isolated real RQ queue passed transient retry, execution timeout, queued cancellation and actual test-worker process death/recovery. No application worker was killed for this test. Backend suite: 46 passing tests. Browser suite: 6 passing tests. Python compilation, Docker builds and dependency checks passed. No tests were removed: the existing refresh test now opens the skipped-page disclosure and verifies durable OCR warnings as well.

Failures found and fixed during validation: rotated line order, prose columns classified as table rows, mixed timezone conventions in RQ timestamps, and the browser test's old always-visible warning expectation. Recreating the API also required reloading Nginx's cached upstream address.

Machine-readable measurements are in `testing/results/ocr-local-*.json`.

## Start and stop locally

This machine uses Ubuntu's Docker engine, not the Windows Docker Desktop CLI. Run these commands in an Ubuntu WSL terminal and keep that terminal open while testing:

```bash
cd /mnt/d/Medical_Chatbot/Medical_chatbot-main
export FRONTEND_HOST_PORT=127.0.0.1:8080
/usr/bin/docker compose -f docker-compose.yml -f docker-compose.local-ocr.yml up -d --build
/usr/bin/docker compose -f docker-compose.yml -f docker-compose.local-ocr.yml exec frontend nginx -s reload
/usr/bin/docker compose -f docker-compose.yml -f docker-compose.local-ocr.yml ps
```

Open http://localhost:8080. Existing retained PDFs with partial indexes can have their index removed through the library and then be re-indexed with OCR; deleting the index retains the original PDF. This implementation does not automatically re-index or delete existing user documents.

Stop without deleting volumes or uploads:

```bash
/usr/bin/docker compose -f docker-compose.yml -f docker-compose.local-ocr.yml stop
```

## Reproduce validation

Run from the same Ubuntu checkout. The project name in the existing local `.env` is `medibot-validation`.

```bash
# Real model, measured accuracy and controlled retry; no network after models are cached.
# Stop the idle application OCR worker first so this benchmark is the only model process.
/usr/bin/docker compose -f docker-compose.yml -f docker-compose.local-ocr.yml stop ocr
/usr/bin/docker run --rm --memory 1400m --cpus 1 \
  -e PYTHONPATH=/app -e PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True \
  -v medibot-validation_ocr-model-cache:/models \
  -v "$PWD/backend:/app/backend:ro" -v "$PWD/testing:/testing:ro" \
  medibot-ocr:local python /testing/ocr_benchmark.py
/usr/bin/docker compose -f docker-compose.yml -f docker-compose.local-ocr.yml up -d ocr

# Live upload, OCR, FAISS, citations, filtering, isolation and cancellation.
/usr/bin/docker cp testing/ocr_smoke.py medibot-validation-api-1:/tmp/ocr_smoke.py
/usr/bin/docker exec -e PYTHONPATH=/app medibot-validation-api-1 python /tmp/ocr_smoke.py

# Real queue failure recovery in a private synthetic queue.
/usr/bin/docker run --rm --network medibot-validation_medibot \
  -e REDIS_URL=redis://redis:6379/0 -e PYTHONPATH=/app:/testing \
  -v "$PWD/testing:/testing:ro" medibot-ocr:local python /testing/ocr_queue_smoke.py
```

Windows repository checks, from PowerShell in the checkout:

```powershell
& .\.venv313\Scripts\python.exe -m compileall -q backend testing
& .\.venv313\Scripts\python.exe -m unittest discover -s testing/tests
cd frontend
$env:PLAYWRIGHT_CHROMIUM_EXECUTABLE="$env:LOCALAPPDATA/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-win64/chrome-headless-shell.exe"
npm test
```

## Limits and remaining validation

The user's 106-page medical PDF was not tested. Medium-tier model names are configurable but that tier and GPU inference were not validated. The local profile intentionally supports CPU ONNX only. Dense full-size scans can be slower and may reach the container memory limit; a killed worker becomes an infrastructure failure with bounded recovery, not a silently skipped page.

Layout reconstruction is conservative geometry, not a full document-structure model: merged cells, irregular columns, equations, superscripts, handwriting and arbitrary physically upside-down scans need representative ground truth. Rotation verification covers the PDF rotation attribute. No costly table model is loaded by default, and no accuracy claim is made for those complex cases. Layout warnings explicitly request checking the original page. Confidence is model confidence, not a probability that a dose is medically correct. No OCR output is rewritten by an LLM.

Retrieval keeps the existing evidence/context budget and excerpt selection. Full page text remains in fulltext storage; citations use the original page number. No model-provider, chat-persistence or chat-export behavior was changed.

## Files changed

- Engine and queue: `backend/ocr_engine.py`, `backend/ocr_queue.py`, `backend/ocr_worker.py`.
- Integration and lifecycle: `backend/ingest.py`, `backend/ingest_worker.py`, `backend/library.py`, `backend/main.py`, `backend/maintenance.py`.
- Isolated dependencies and local services: `backend/requirements/ocr.txt`, `docker/ocr.Dockerfile`, `docker-compose.local-ocr.yml`.
- Frontend: `frontend/src/components/Desk.jsx`, `frontend/src/components/DocumentRow.jsx`, `frontend/src/pages/UploadPage.jsx`, `frontend/tests/workspace.spec.js`.
- Validation: `testing/tests/test_ocr.py`, `testing/ocr_model_probe.py`, `testing/ocr_benchmark.py`, `testing/ocr_queue_smoke.py`, `testing/ocr_smoke.py`, `testing/results/ocr-local-benchmark.json`, `testing/results/ocr-local-smoke.json`, `testing/results/ocr-local-queue.json`.
- Documentation: `docs/LOCAL_OCR.md`.
