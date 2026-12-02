# Ingestion and dependency audit

## Scope and removals

Reviewed the API, worker, maintenance and evaluation entry points, lazy imports, RQ function names, React imports, upload and chat consumers, Docker build contexts, Compose, GitLab CI, dependency manifests and tests. The HTTP routes, Redis queue name, FAISS format and configured default embedding space remain compatible.

| Change | Evidence and boundary |
|---|---|
| Removed Axios and react-hot-toast | The application uses fetch, XMLHttpRequest upload progress and its own toast component. Neither package was loaded by the frontend or its build configuration. |
| Removed an unused PDF loader import, the alternative file executor, its Spark selector and its unused index-worker setting | RQ calls the bounded page-range scheduler. The old executor had no dispatch, configuration or benchmark caller. The whole-document PDFium entry point delegates to the shared page implementation. |
| Removed old browser upload polling and upload helper exports | The old components were gone, the frontend package is private, and current routes use reservation-aware upload and authenticated job polling. The server routes remain available to external clients. |
| Reduced Uvicorn's default dependency set | The container serves HTTP and NDJSON behind Nginx. Uvicorn's base HTTP implementation supports both. Hot reload and alternative event loops are unnecessary in the production image. A package required transitively can still be present. |
| Removed the direct LangChain umbrella requirement | The application imports core, community and text-splitter modules. Community still requires the umbrella package transitively. Docker pins the resolved version. |
| Removed standalone curl from the API image | Health checks now use the Python standard library. CI deployment tooling has its own curl installation. |
| Replaced GUI OpenCV in Linux Docker builds | RapidOCR 1.2.3 declares opencv-python in wheel metadata. The build substitutes opencv-python-headless of the same release, repacks the wheel with updated RECORD hashes and runs pip check. The OCR Python code and ONNX model files are unchanged. Native host installation still uses the upstream wheel. |

The batch-splitting test used to assert seven mock calls for 100 pages. Its replacement indexes a real 32-page PDF with a 15-page batch size, reloads FAISS and checks all 32 page references in order, including the final partial range. Separate tests still cover failures, cancellation, out-of-order completion and vector alignment. No other test was removed for this cleanup.

## Retained packages and model downloads

| Dependency | Reason |
|---|---|
| FastAPI, Uvicorn, python-multipart, Pydantic, python-dotenv | HTTP service, streamed responses, file validation and configuration |
| HTTPX, psycopg binary, redis, rq, prometheus-client | Provider transport and authentication, PostgreSQL, job orchestration and metrics |
| langchain-core, langchain-community, langchain-text-splitters | Documents, prompts, existing FAISS persistence and medically relevant text splitting |
| FastEmbed, FAISS CPU, NumPy and ONNX Runtime | CPU embeddings, similarity search, vector validation and inference |
| PDFium and PyPDF | Native page extraction and an independent fallback, including upload validation |
| pdf2image, Poppler, RapidOCR, OpenCV, Pillow | Rasterization on difficult pages, rotation handling, recognition and image buffers |
| React, React DOM, React Router, Lucide, Markdown-it, KaTeX, pdf-lib | Rendering, navigation, icons, safe Markdown, math, export and local PDF preflight |
| Vite and its React plugin, Tailwind, PostCSS, Autoprefixer, Playwright | Build-time and test tooling. Nginx serves the static build. |

The standard embedding model is **BAAI/bge-small-en-v1.5**. The tested FastEmbed cache held approximately **65 MiB** in the Hugging Face repository directory for qdrant/bge-small-en-v1.5-onnx-q. On startup of an embedding job, FastEmbed first tries the shared cache without network access. A cache miss permits the configured model download unless offline mode is enabled. RQ workhorses load their own in-memory session. Collections keep their model identifier. A model change requires a deliberate index rebuild.

The RapidOCR wheel supplies the three PP-OCR detection, classification and recognition models, approximately **14 MiB** combined. They are present in the standard image for scanned PDFs. The optional CrossEncoder defaults to **cross-encoder/ms-marco-MiniLM-L-6-v2** and downloads only when explicitly enabled and used. Its weights were not downloaded or sized in this run. CPU-only PyTorch and sentence-transformers belong in the optional reranker environment. The default image should contain neither Torch nor CUDA packages.

Evaluation scripts, standalone authentication and development entry points, benchmark fixtures, native CPU variants and optional reranking were retained. Operators or offline evaluation tools can invoke them outside the Compose request paths.

## Concurrency and capacity

RQ workers compete for the same Redis queue. Each workhorse processes one job. Separate submissions can run concurrently. A single multipart batch remains one ordered job and can schedule ranges across its PDFs. Bounded reader subprocesses isolate PDFium, OCR uses a bounded pool with one engine per thread, and embedding batches enter FAISS in source order. Invalid vectors or failed OCR abort the generation. A per-owner file lock on the shared local volume serializes commit and expiry. This design targets one Linux Docker host; a multi-host deployment needs a verified shared lock and filesystem arrangement.

| Deployment | Worker replicas / admitted jobs | Page workers / in-flight ranges | OCR engines / embedding concurrency |
|---|---:|---:|---:|
| Memory-constrained | 1 / 1 | 1 / 1 | 1 / 1 |
| Development starting point | 1 / 1 | 2 / 3 | 1 / 1 |
| Larger host starting point | 2 / 2 | 2 / 3 per job | 1 / 1 per job |

Set **INGEST_WORKER_PROCESSES** and **INGEST_MAX_ACTIVE_JOBS** together. Each container enforces **INGEST_WORKER_MEMORY_LIMIT**. **PDF_EXTRACTION_MAX_WORKERS**, **PDF_MAX_IN_FLIGHT_BATCHES**, **PDF_PAGE_BATCH_SIZE**, **OCR_MAX_WORKERS**, **OCR_DPI**, **OCR_MAX_PIXELS**, **EMBED_BATCH_SIZE** and **EMBED_MAX_CONCURRENCY** govern individual jobs. Keep ONNX intra- and inter-op concurrency at one initially. A large raster is rejected explicitly before allocation. Measure the whole stack under representative load before increasing admission. A 1 GiB t3.micro has insufficient demonstrated headroom for colocated OCR, API, Redis and PostgreSQL. No AWS hardware was benchmarked.

## Measurements

Single runs on Docker Desktop Linux with about 1.9 GiB allocated. The earlier baseline used a single reader with the previous embedding implementation. The initial tuned run used up to two readers, three outstanding ranges, eight texts per embedding batch and one embedding thread. These runs had different background load and cold-start conditions. Their ratios are observations, not hardware-independent speedups.

| Synthetic workload | Baseline seconds | Tuned seconds | Tuned pages/s |
|---|---:|---:|---:|
| 3 native-text pages, first job | 2.907 | 24.756 | 0.12 |
| 96 native-text pages | 283.846 | 3.073 | 31.24 |
| 2 scanned pages | 162.468 | 11.938 | 0.17 |
| 3 mixed pages | 12.868 | 3.393 | 0.88 |
| 2 PDFs, 28 native-text pages | 17.519 | 0.845 | 33.15 |

All five ordered page, chunk and text digests matched. Persisted index byte counts matched in each case. Cumulative peak parent RSS reached 704.4 MiB in the baseline and 845.5 MiB in the initial tuned run. These figures exclude other services and are not whole-host memory measurements.

Through Nginx and the live queue, two concurrent submissions of 16 native pages took **15.701 s with one worker** and **12.733 s with two workers**. The two-worker run observed two distinct worker identities processing at the same time, 2.51 pages/s, and a peak of 423.2 MiB for the larger individual workhorse. Both runs preserved the same 71,963 indexed bytes and post-commit two-hour expiry. Two workers were tested on text PDFs only. Those measurements do not establish a safe two-worker OCR configuration.

Run `python -m testing.ingestion_benchmark` in a Linux container with the testing directory mounted and the production model cache available. Run `python -m testing.rq_ingestion_benchmark --workers 2` against a local Compose stack configured for two admitted workers. Both exercises use synthetic PDFs. The HTTP benchmark creates a test account and removes its documents on success.

## Image and verification record

Docker reported **1,777,609,838 bytes** for the pre-cleanup backend image and **1,536,423,969 bytes** for the headless build, a reduction of **241,185,869 bytes (13.6%)**. The default backend dependency installation layer went from **118.5 s** in the earlier recorded build to **98.8 s** in the headless build. The full headless backend build took **194.4 s**. These runs used different cache and registry conditions. The 65 MiB embedding cache is a persistent volume and is excluded from both image sizes. BuildKit pip and npm caches are outside the runtime image.

The host backend suite passed 32 tests. Five Playwright tests passed, including the new direct PDF download test. That test opens the downloaded PDF, checks its filename, signature and readable page streams, and verifies conversation text, model information and citation snapshots. It replaces the former Markdown/JSON and print-dialog assertions because PDF is now the requested export format. Refresh privacy, multi-turn context and citation coverage are retained. Unicode outside the standard PDF font encoding is drawn with the browser font on affected lines; those lines are visible but are not selectable text.

The final headless image also passed all five workloads with Hugging Face offline mode enabled. Every ordered-text digest and index byte count matched the baseline. The following figures include child processes in the sampled container memory and CPU measurements. CPU of 100% represents one fully used core.

| Workload | Seconds | Pages/s | CPU % | Peak container MiB |
|---|---:|---:|---:|---:|
| small | 2.517 | 1.19 | 103.0 | 553.0 |
| large | 2.498 | 38.43 | 119.1 | 623.6 |
| scan | 9.492 | 0.21 | 103.7 | 877.0 |
| mixed | 2.056 | 1.46 | 96.6 | 877.9 |
| multi | 1.0 | 28.01 | 127.5 | 572.4 |

The same 32 backend tests passed in the final Linux image. A live Edge run verified registration, login, all five routes at six widths, upload preflight, confirmed transfer, completed indexing, and both deletion actions. The final container passed pip check and reported headless OpenCV with GUI support disabled.

## Scanned-page concurrency

A range shares its fallback PDF reader and submits up to `OCR_MAX_WORKERS` pages to the process-wide OCR pool. Results retain page order. `OCR_PARALLEL_PIXEL_BUDGET` (default 4,000,000) limits simultaneous raster pixels per process. A larger permitted page uses the raster budget alone at its configured DPI. Model memory is additional.

On Docker Linux with two CPUs and a 1,150 MiB container limit, eight small scanned pages at 200 DPI averaged 9.31 s with one engine and 7.53 s with two across two warm runs each. Peak container usage was 783 MiB and 1,114 MiB respectively. Cold runs took 9.88 s and 11.79 s. Both modes produced identical ordered text. These measurements cover extraction only. The default remains one engine. Before setting `OCR_MAX_WORKERS=2`, benchmark representative pages and leave room for embedding and concurrent jobs. Reproduce with `python -m testing.ocr_benchmark` in separate worker containers with the testing directory mounted.
