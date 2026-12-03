# Parallel OCR: implementation and evidence

## Current architecture

Native extraction runs first. The coordinator schedules bounded independent PDF ranges on Redis/RQ, with owner, document, original range bounds and parent cancellation identity. Each OCR process retains its model between jobs. A separate spawned renderer prepares at most one following page while inference runs. Per-page Redis checkpoints permit retry without redoing completed recognition. Failed recognition is reported as a page error; infrastructure errors and cancellation retain their distinct handling.

The coordinator validates page identities and coverage, streams each available ordered prefix to chunking/embedding, and waits for all range terminal reports before publishing a validated FAISS generation. Queue backpressure bounds unfinished page buffers. Closing the stream, including on embedding failure, signals producers to stop. OCR workers cannot publish indexes. The existing account isolation, original-page citations, twelve-hour index lifetime and retained source PDFs remain in force.

## Measured evidence and limitations

These runs used local WSL with approximately 3,573 MiB RAM and CPU ONNX inference. The host exposes 16 logical CPUs, but each OCR container has a one-CPU quota. Available runtime providers did not include CUDA; a WSL GPU device alone does not establish usable GPU inference. Background services also consume memory.

| Workload | Result | Evidence |
| --- | --- | --- |
| 106 pages: 2 native + 104 four-line scans, one worker, three runs | Median 97.63 s; worst 106.45 s; zero measured CER/WER | `testing/results/ocr-performance-baseline-small-1.json` |
| Same workload after render-cache/thread tuning, three warm runs | Median 101.40 s; worst 101.83 s; zero measured CER/WER | `testing/results/ocr-performance-prestream-small-1.json` |
| Mixed 106-page PDF plus one native page, two workers, injected delay/retry/page failure | Concurrent ranges, out-of-order completion, checkpoint reuse, correct ordered publication and citations | `testing/results/ocr-parallel-faults.json` |

The mixed fault run retained 53 native and 51 OCR pages, with one blank, one unreadable page and one explicit failed page. It published 104 vectors. Its approximately 59.38 s storage-to-publication duration includes an artificial 15 s delay; it is not comparable to the 104-scan benchmark. Its sampled combined OCR process-tree RSS peaked near 1,152 MiB. The first one-worker baseline reached approximately 936 MiB for the OCR process tree. RSS sums can count shared pages more than once.

The latest measured one-worker run spent roughly 83–86 seconds in cumulative OCR inference per 104 scans. Detection accounted for approximately 54–56 seconds and recognition 28–29 seconds in the last two repetitions; embedding took roughly six seconds. Stage totals describe work and can overlap, so they are not additive wall-clock timings. The exact values, queue waits and model initialization timings are retained in JSON.

**The 30-second target is unmet.** These are short synthetic pages, not representative full-size medical scans. Zero fixture CER/WER and exact simple table/dosage matches do not establish medical correctness. The latest per-page streaming integration has unit coverage but has not yet received its final live benchmark. A fair three-repeat small-model two-worker and tiny-model comparison remains outstanding. Tiny is configurable, not a proven replacement. Three/four workers are not approved by measured host headroom: three containers at the configured 1,100 MiB plus the 1,200 MiB application reserve already exceed available RAM. The EC2 override is a proposal only; no hardware configuration is proven to meet the target.

## Reproduce local checks

From the repository root in PowerShell:

```powershell
& .\.venv313\Scripts\python.exe -m unittest discover -s testing/tests
& .\.venv313\Scripts\python.exe -m compileall -q backend testing
cd frontend
npm test
```

The backend suite currently passes 51 tests. The browser suite passes six. No tests were removed in this OCR change. Existing tests retain coverage of extraction, cancellation and metadata ordering; new cases cover foreign/missing/duplicate page results, checkpoints, ordered streaming, blocked-producer shutdown and generator cleanup after embedding failure.

## Reproduce the real model benchmark

Run from a Linux/Ubuntu WSL checkout with a configured `.env`. The commands below use the local project name `medibot-validation`; substitute your actual container name if different. Use a disposable test environment: the script registers synthetic accounts and retains their PDFs. It does not delete user PDFs or volumes. Test-worker fault injection is confined to synthetic owners marked by the harness.

```bash
export FRONTEND_HOST_PORT=127.0.0.1:8080
export OCR_WORKER_PROCESSES=1 OCR_PAGE_RANGE_SIZE=10 OCR_MODEL_TIER=small
export OCR_ACCEPTANCE_FAULTS=false
docker compose -f docker-compose.yml -f docker-compose.local-ocr.yml -f testing/docker-compose.ocr-acceptance.yml up -d --build
docker compose -f docker-compose.yml -f docker-compose.local-ocr.yml -f testing/docker-compose.ocr-acceptance.yml up -d --wait ocr
docker exec medibot-validation-frontend-1 nginx -s reload
docker cp testing/ocr_parallel_acceptance.py medibot-validation-api-1:/tmp/ocr_parallel_acceptance.py
docker exec -e PYTHONPATH=/app medibot-validation-api-1 python /tmp/ocr_parallel_acceptance.py --workers 1 --scanned --range-size 10 --repetitions 3
```

For a two-worker comparison, set `OCR_WORKER_PROCESSES=2`, rerun Compose, and pass `--workers 2`. Only if measured whole-stack memory permits, explicitly set `OCR_MODEL_TIER=tiny`, recreate workers and repeat; record accuracy as well as time. The harness warms each model using real ground-truth fixtures before timed repetitions. Its client process also consumes memory in the API container; account for that overhead when interpreting capacity.

For fault acceptance set two workers, `OCR_PAGE_RANGE_SIZE=20`, `OCR_ACCEPTANCE_FAULTS=true`, recreate services and run with `--workers 2 --range-size 20 --faults` (omit `--scanned`). This injects an early-range delay, a transient interruption after a checkpoint and a persistent page error. Never enable these test overrides for normal operation.

After testing, return to the normal queue/worker command without removing volumes:

```bash
unset OCR_ACCEPTANCE_FAULTS OCR_PAGE_RANGE_SIZE OCR_MODEL_TIER OCR_WORKER_PROCESSES
docker compose -f docker-compose.yml -f docker-compose.local-ocr.yml up -d --build
docker exec medibot-validation-frontend-1 nginx -s reload
```

## Implementation inventory

- OCR inference, range authorization/checkpoints, render-ahead and worker runtime: `backend/ocr_engine.py`, `backend/ocr_queue.py`, `backend/ocr_render.py`, `backend/ocr_worker.py`.
- Ordered streaming, embedding and timing: `backend/batch_pipeline.py`, `backend/ingest.py`, `backend/ingest_worker.py`.
- API summaries and sidecar storage/lifecycle: `backend/main.py`, `backend/library.py`, `backend/maintenance.py`.
- Isolated image and resource profiles: `backend/requirements/ocr.txt`, `docker/ocr.Dockerfile`, `docker-compose.local-ocr.yml`, `docker-compose.ocr-ec2.yml`.
- Visible extraction outcomes: `frontend/src/components/Desk.jsx`, `frontend/src/components/DocumentRow.jsx`, `frontend/src/pages/UploadPage.jsx`, `frontend/tests/workspace.spec.js`.
- Regression coverage and real-model harnesses: `testing/tests/test_ocr.py`, `testing/tests/test_parallel_ingest.py`, `testing/ocr_accuracy_task.py`, `testing/ocr_benchmark.py`, `testing/ocr_model_probe.py`, `testing/ocr_parallel_acceptance.py`, `testing/ocr_parallel_worker.py`, `testing/ocr_queue_smoke.py`, `testing/ocr_smoke.py`, `testing/docker-compose.ocr-acceptance.yml`, `testing/results/ocr-*.json`.

Historical cleanup scope and removed-test rationale remain in [the dependency audit](ingestion-audit.md). Optional reranking, external entry points and complex-layout behavior were not removed merely because local callers or representative ground truth were absent.

## Large PDF throughput and timeout note

A retained 276-page anatomy PDF exposed a local resource bottleneck: two OCR containers were near their 1,100 MiB memory limits while eight native extraction ranges competed for CPU and Redis. A difficult single-page OCR task hit the prior 60-second timeout, and the ingestion worker later lost its Redis response. The memory limited local profile now uses one 1,400 MiB OCR model worker, at most two native extraction ranges, two in-flight OCR ranges, and a 120-second timeout per assigned OCR page. Larger hosts can set more replicas explicitly. Redis connections are pooled per process to avoid a fresh Docker DNS lookup on every OCR poll. The RQ ingestion timeout is 7,200 seconds to avoid discarding a large document at exactly one hour. These changes prevent premature failure and reduce contention; they do not establish a two-minute indexing guarantee for a scanned textbook. September used in-process RapidOCR and a different extraction fallback, so its timing is not directly comparable without the same PDF and machine.

The retained 276-page anatomy PDF completed after 873 seconds with the two-worker local profile. Ten pages triggered OCR, one was recovered and nine were explicitly skipped; 267 pages contributed text. Repeated Redis timeouts and worker restarts caused long queue recovery. This verifies publication and page accounting, but does not meet the two-minute target. The final one-worker profile with pooled Redis connections and a 30-second socket timeout completed the same retained 276-page PDF in **185.14 seconds** from synthetic upload to completed index. All 276 pages were accounted for; 267 contained indexed text, ten required OCR, one was recovered and nine were explicitly skipped. This is a 4.7-fold improvement over the two-worker local run, though it remains above the previous two-minute experience. OCR worker restarts were not observed during this final run.

To reproduce the retained-PDF comparison without changing the original document, copy `testing/real_pdf_regression.py` into the API container and run it with `SOURCE_PDF` set to an existing PDF path inside the mounted app-data volume. The script registers a synthetic account, uploads a separate copy and prints progress and total wall time. The original remains intact.
