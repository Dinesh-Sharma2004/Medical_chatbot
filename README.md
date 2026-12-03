# Medibot

Medibot is a source-grounded medical study workspace. Students upload lecture PDFs, organize subjects and ask questions with page citations. The Study Tools tab previews planned flashcards, quizzes and revision notes. Accounts and PDFs persist. Study chats live in the open app's memory. Choose **Export chat as PDF** to download a copy before refreshing.

An index is available for twelve hours after a successful commit. Expiry removes its vectors and extracted page text. The original PDF stays in My library and can be re-indexed.

PDF uploads accept readable, unencrypted PDFs up to **50 MiB (52,428,800 bytes) each**, with no default page-count cap. Batch uploads allow five files, subject to available storage and account quotas. The 12-hour lifetime applies to newly published or re-indexed documents; existing index expiry timestamps are unchanged.

## Run locally

Use Docker Desktop in Linux-container mode on Windows or macOS. On Ubuntu use Docker Engine with the Compose plugin.

```powershell
git clone https://github.com/Dinesh-Sharma2004/Medical_chatbot
cd Medical_chatbot
Copy-Item .env.example .env
notepad .env
```

On Linux and macOS use `cp .env.example .env` and edit the copy. In an existing checkout with a configured `.env`, keep that file. Set independent, random, URL-safe values for `AUTH_SECRET` and `POSTGRES_PASSWORD`. For generation, configure an authorized model and its API key. The first embedding run needs internet access to download the configured CPU model.

Before exposing the app publicly, add Cloudflare Turnstile site and secret keys to `.env` and set `TURNSTILE_REQUIRED=true`. Local development without keys keeps the challenge off; the auth rate limit still applies. See [Security audit](docs/security-audit.md).

```sh
docker compose config --quiet
docker compose up -d --build
docker compose ps
docker compose logs -f api worker maintenance
```

Open [Medibot locally](http://localhost:8080), register an account and open **My library**. Choose a PDF to preview storage impact, then confirm the upload. Follow extraction and embedding progress. In **AI study chat**, select a model and source, ask a question and open a cited page.

`docker compose down` stops services and retains named volumes. **`docker compose down --volumes` deletes this project's named volumes, including accounts and uploaded documents.**

## Implemented decisions and distinguishing features

Medibot combines a medical study interface with explicit document, storage and indexing lifecycles. The following are implemented project choices, not claims that no other RAG system offers them.

| Decision | Implemented behavior and reason |
| --- | --- |
| Temporary conversations, retained sources | Chats stay in browser memory and export as PDF. Refreshing clears the conversation; accounts, subjects and original PDFs persist. No server-side chat-history feature is provided. Requests still go to the configured model provider; this does not promise provider-side zero retention. |
| Twelve-hour index lifecycle | The default 43,200-second lifetime starts at successful publication. Retrieval checks expiry, and maintenance removes expired vectors and extracted text, including OCR sidecars. Source PDFs remain available for re-indexing unless explicitly deleted or an operator enables a separate retention policy. |
| Storage-aware admission | The frontend displays backend-computed capacity from the mounted filesystems and configured quotas, not a decorative hardcoded capacity. Preflight estimates and transactional reservations account for concurrent uploads; physical free space, headroom and quotas constrain admission. Estimates are not exact final index sizes. |
| Native extraction before OCR | PDFium, PyMuPDF, PyPDF and Poppler are tried in order. The base Compose stack is native-only. The optional isolated PaddleOCR service handles insufficient native text; API and ingestion images do not install PaddleOCR. |
| Independent OCR page ranges | Multiple persistent RQ inference workers consume independent ranges from the same PDF. Per-page checkpoints retain successful results across retries. A failed page is recorded separately from blank or unextractable pages, so usable pages can still form a partial index. |
| Bounded, ordered processing | Each inference worker has a separate render process with one page of lookahead. Bounded range queues stream ready pages into ordered chunking and embedding. Results may finish out of order, but document/page/chunk order and original citation numbers remain deterministic. |
| Validated publication | All ranges must reach terminal states before publication. Vector/metadata validation and an atomic manifest update prevent retrieval from seeing an unfinished generation. Owner-scoped filesystem roots, authorization and collection locking protect source and index boundaries. |
| Inspectable OCR | Raw text, confidence, bounding boxes, attempts and timings are retained with the index. Conservative layout handling supports simple columns/tables and exposes warnings. OCR does not rewrite doses with an LLM; model confidence is not a medical correctness score. |
| Study-focused interface | A warm paper theme spans the workspace. PDF upload has drag feedback, file cards, real transfer progress and a storage review. The model menu sits beside Send; missing-key models are disabled. Study Tools previews planned features. Chat export produces a PDF. |
| Deliberate dependency boundaries | FastEmbed and FAISS provide CPU retrieval. OCR has its own image and persistent model cache; optional reranking stays outside the default dependency set. Cleanup decisions and retained external entry points are recorded in the dependency audit. |
| Auth abuse controls | Password sign-in and registration validate Turnstile tokens server-side when configured. Nginx applies a separate auth rate limit and security headers; production config requires real keys. Legacy password hashes upgrade after a successful sign-in. |

### OCR configuration and operating limits

Enable the optional OCR stack with:

```sh
docker compose -f docker-compose.yml -f docker-compose.local-ocr.yml up -d --build
```

The local override defaults to **one persistent small-model worker** on the memory limited local profile, one CPU thread, a 1,400 MiB container limit, 10-page ranges, at most two in-flight ranges and two native extraction ranges when OCR is enabled, recognition batches of four, 180 DPI and a 12-million-pixel ceiling. These are configurable resource limits, not frontend storage placeholders. Memory admission reserves room for the application and limits model copies. Measure the entire host before increasing concurrency; more workers are not automatically faster.

`OCR_WORKER_PROCESSES`, `OCR_WORKER_MEMORY_LIMIT`, `OCR_WORKER_CPUS`, `OCR_CPU_THREADS`, `OCR_MAX_IN_FLIGHT_RANGES`, `OCR_PAGE_RANGE_SIZE`, `OCR_BATCH_SIZE` and `OCR_MODEL_TIER` configure the override. The validated engine is PP-OCRv6-small with ONNX CPU inference. Tiny/medium selection is explicit and is not a validated accuracy or speed improvement. GPU acceleration is not implemented by this profile. `docker-compose.ocr-ec2.yml` is an **unbenchmarked capacity proposal** for an 8 GB / two-vCPU host, not evidence of AWS deployment or throughput.

### Measured status, not performance promises

A retained 276-page anatomy PDF completed in **185 seconds** with the current memory limited local profile; a prior two-worker run took **873 seconds** after Redis timeouts and worker restarts. Ten pages required OCR, one was recovered, and nine unreadable pages were reported. These are measured local results, not a two-minute guarantee.

The **106-page / under-30-second end-to-end target is unmet**. On the local approximately 3.5 GiB WSL host, a one-worker, three-run baseline with two native pages and 104 scanned pages measured **97.63 seconds median / 106.45 seconds worst**, from completed input storage to validated FAISS publication. A subsequent render-cache/thread-limit run measured **101.40 seconds median / 101.83 seconds worst**. These measurements precede the latest per-page streaming integration and must not be presented as its benchmark.

The scans contain four short synthetic medical lines per page, not full textbook pages. Their measured CER/WER were zero, including dosage text; this does not establish clinical-document accuracy. Real two-worker fault testing on a separate mixed 106-page PDF plus a one-page PDF verified concurrent, out-of-order completion, checkpoint reuse, explicit page failure, ordered vectors and correct original-page citations. It is not a 104-scan throughput comparison.

The latest backend suite passes **51 tests**, including streaming order, producer shutdown and embedding-failure cleanup. The frontend suite passes six tests. Final-source live streaming validation, the full three-repeat multi-worker/tiny matrix and representative medical-document evaluation remain outstanding. Three/four-worker configurations have not been established as safe on this memory-constrained host. No AWS performance or sub-30-second guarantee is claimed.

See [current OCR architecture, evidence and reproduction](docs/PARALLEL_OCR.md), [initial OCR validation](docs/LOCAL_OCR.md), and [historical cleanup decisions](docs/ingestion-audit.md). No regression tests were removed in the current OCR work; existing extraction tests were adapted to range results and explicit page-error outcomes, and streaming/queue coverage was added.

## Operator guides

- [Architecture and ownership](docs/architecture.md)
- [Environment and model configuration](docs/configuration.md)
- [Development](docs/development.md) and [testing](docs/testing.md)
- [Ingestion, indexing and expiry](docs/rag-pipeline.md)
- [API](docs/api.md), [security](docs/security.md) and [troubleshooting](docs/troubleshooting.md)
- [Deployment](docs/deployment.md) and [Ubuntu operations and backups](ops/production-guide.md)
- [Local validation and exact file inventory](docs/local-validation.md)
- [Dependency audit, worker sizing and benchmarks](docs/ingestion-audit.md)
