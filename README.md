# Medibot — Source-Grounded Medical Study Workspace

<p align="center">
  <strong>Turn lecture PDFs into a searchable, citation-first study workspace.</strong>
  <br />
  Upload medical study material, organize it by subject, and ask questions grounded in your documents.
</p>

<p align="center">
  <a href="https://github.com/Dinesh-Sharma2004/Medical_chatbot">
    <img src="https://img.shields.io/badge/Project-Medibot-6B8F71?style=for-the-badge" alt="Medibot" />
  </a>
  <img src="https://img.shields.io/badge/Python-3.11+-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.11+" />
  <img src="https://img.shields.io/badge/React-18-61DAFB?style=for-the-badge&logo=react&logoColor=black" alt="React 18" />
  <img src="https://img.shields.io/badge/FastAPI-API-009688?style=for-the-badge&logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/Docker-Compose-2496ED?style=for-the-badge&logo=docker&logoColor=white" alt="Docker Compose" />
</p>

<p align="center">
  <a href="#getting-started">Get started</a> ·
  <a href="#features">Features</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#technology-stack">Tech stack</a> ·
  <a href="#documentation">Documentation</a>
</p>

---

## Product tour

<!-- pitch.gif is stored in the repository root. -->
<p align="center">
  <img src="pitch.gif" alt="Medibot product walkthrough showing the medical study workspace" width="100%" />
</p>

<p align="center"><em>Medibot — upload, index, retrieve, and study from your own PDFs.</em></p>

## What is Medibot?

Medibot is a source-grounded medical study workspace built around a practical workflow: keep original lecture PDFs, organize them into subjects, and ask questions with page-level source citations.

Instead of treating a generated answer as the only output, Medibot keeps the underlying study material inspectable. Students can open cited pages, revisit original files, and re-index documents when an index expires.

> **Important:** Medibot is a study and document-exploration tool, not a medical diagnostic system. AI-generated explanations can be incomplete or incorrect. Always verify important information against trusted medical references and qualified instructors or clinicians.

## At a glance

| Area | What it provides |
| --- | --- |
| Document library | Upload and retain original PDFs in an account-scoped library |
| Subject organization | Group documents into subject collections |
| Source-grounded chat | Ask questions against selected indexed material |
| Page citations | Inspect the source filename, page and supporting excerpt |
| Index lifecycle | Automatically expire retrieval indexes after 12 hours by default |
| Storage awareness | Preflight estimates, quotas, reservations and storage headroom checks |
| OCR fallback | Optional isolated OCR service for scanned or text-poor pages |
| Chat export | Export the current in-memory study conversation as a PDF |

## Features

### Study workspace
- Upload readable, unencrypted PDFs up to **50 MiB per file**.
- Upload up to **five files in one batch**, subject to storage and account quotas.
- Organize documents into subject collections.
- Preview storage impact before confirming an upload.
- Follow upload, extraction and indexing progress.

### Citation-first AI study chat
- Select an indexed source and an available language model.
- Ask questions using retrieved document evidence.
- Inspect source snippets and original page references.
- Export the current conversation as a PDF.

### Document and index lifecycle
- Original PDFs remain in the library independently of their retrieval indexes.
- A successfully published index is available for **12 hours by default**.
- Expired vectors and extracted page text are cleaned up by maintenance jobs.
- Documents can be re-indexed without uploading the original again.

### Resilient PDF ingestion
- Native text extraction is attempted before OCR fallback.
- Page-range workers process large documents in bounded batches.
- Per-page checkpoints help preserve successful work across retries.
- A validated index generation is published atomically, rather than exposing a partially built index.
- Original page numbering is preserved for citations.

### Security and privacy controls
- Account authentication with persistent account metadata.
- Server-side authorization and account-scoped document/index storage.
- Password sign-in and registration can use Cloudflare Turnstile verification.
- Authentication rate limiting and security headers at the reverse proxy.
- Study chats are held in browser memory and are not provided as a server-side chat-history feature.

See the [security documentation](docs/security.md) and [security audit](docs/security-audit.md) for configuration and limitations.

## Architecture

The application is organized as a small service stack. The browser communicates with the Nginx frontend, which serves the React application and proxies API traffic to FastAPI. PostgreSQL stores account and document metadata, Redis and RQ coordinate ingestion jobs, and workers build the retrieval index on shared persistent volumes.

```mermaid
flowchart TB
    U[Student] --> UI[React + Vite UI]
    UI --> N[Nginx reverse proxy]
    N --> API[FastAPI application]

    API --> DB[(PostgreSQL)]
    API --> R[(Redis + RQ)]
    API --> FILES[(Original PDF storage)]

    R --> W[Ingestion workers]
    W --> EX[PDF extraction]
    EX --> OCR[Optional PaddleOCR service]
    EX --> EMB[FastEmbed embeddings]
    OCR --> EMB
    EMB --> FAISS[(FAISS index + manifest)]

    API --> RET[Hybrid retrieval]
    FAISS --> RET
    RET --> LLM[Configured model provider]
    LLM --> API
    API --> UI

    M[Maintenance scheduler] --> DB
    M --> FAISS
```

### Query lifecycle

1. The user selects an indexed source and submits a question.
2. The API verifies the account and source ownership.
3. Retrieval searches the selected account's active index and prepares source snippets.
4. The configured model provider receives the question with retrieved evidence.
5. The response is returned with source references that can be inspected in the study interface.

### Ingestion lifecycle

1. The API validates the PDF and performs storage/quota preflight.
2. A reservation is created before the file is accepted.
3. The ingestion queue schedules extraction and indexing work.
4. Native PDF text extraction is attempted first; optional OCR handles pages that need it.
5. Extracted pages are chunked, embedded and written into a staged FAISS generation.
6. The generation and metadata are validated before the active manifest is switched.
7. Maintenance removes expired index data while retaining original PDFs.

More detail: [Architecture](docs/architecture.md) · [RAG pipeline](docs/rag-pipeline.md) · [Parallel OCR design](docs/PARALLEL_OCR.md).

## Technology stack

The following inventory is based on the repository's dependency manifests, Dockerfiles and Compose configuration. Optional components are labelled as such.

### Frontend

| Technology | Purpose |
| --- | --- |
| React 18 | Component-based study interface |
| React Router | Client-side navigation |
| Vite | Frontend development and production build tooling |
| Tailwind CSS | Utility-first styling |
| Lucide React | Interface icons |
| Markdown-it | Markdown rendering |
| KaTeX | Mathematical notation rendering |
| pdf-lib | PDF conversation export |
| Playwright | Browser-level frontend tests |

### Backend and API

| Technology | Purpose |
| --- | --- |
| Python 3.11 | Backend runtime |
| FastAPI | REST API and application layer |
| Uvicorn | ASGI server |
| Pydantic | Data validation and settings models |
| HTTPX | HTTP client |
| psycopg | PostgreSQL connectivity |
| python-multipart | Multipart file uploads |
| python-dotenv | Environment configuration |

### AI, RAG and retrieval

| Technology | Purpose |
| --- | --- |
| FastEmbed | CPU-oriented embedding inference |
| BAAI/bge-small-en-v1.5 | Default embedding model |
| FAISS CPU | Dense-vector similarity search and index persistence |
| BM25 | Lexical retrieval signal |
| Hybrid retrieval | Combines dense and lexical retrieval signals |
| LangChain text splitters | Document chunking utilities |
| LangChain community/core packages | Supporting document and retrieval integrations |
| Groq API | Configurable default LLM provider |
| NVIDIA NIM | Optional model-provider integration |
| ONNX Runtime | CPU inference runtime used by the optional OCR stack and model components |

### PDF processing and OCR

| Technology | Purpose |
| --- | --- |
| PDFium / pypdfium2 | Native PDF rendering and extraction support |
| PyMuPDF | PDF text and page processing |
| pypdf | PDF parsing and page-level operations |
| Poppler / pdftotext | Native extraction fallback |
| PaddleOCR | Optional OCR service for scanned pages |
| ONNX Runtime | CPU model inference for OCR |

**OCR note:** PaddleOCR is not installed in the default API/ingestion image. The local OCR profile is an optional, separately configured service. See [OCR configuration](#optional-ocr-stack).

### Data, queues and infrastructure

| Technology | Purpose |
| --- | --- |
| PostgreSQL 16 | Persistent accounts, document metadata, reservations and lifecycle state |
| Redis 7.4 | Queue coordination and worker state |
| RQ | Background ingestion jobs |
| Docker | Containerized services |
| Docker Compose | Local multi-service orchestration |
| Nginx unprivileged | Static frontend serving and reverse proxy |
| Prometheus | Optional metrics collection |
| Grafana | Optional dashboards and monitoring |
| Linux volumes | Persistent source files, indexes and model cache |

### Security and testing

| Technology / mechanism | Purpose |
| --- | --- |
| Bearer-token authentication | Authenticated API access |
| Cloudflare Turnstile | Optional server-verified sign-in and registration challenge |
| Nginx rate limiting | Request-abuse controls |
| Security headers | Browser-facing response hardening |
| Python unittest | Backend regression tests |
| Playwright | Frontend browser tests |
| Docker health checks | Service readiness checks |

## Engineering highlights

Medibot is designed around explicit lifecycle and failure boundaries, not only a happy-path upload-and-chat demo.

- **Storage-aware admission:** combines configured quotas, filesystem capacity, reserved headroom and concurrent upload reservations before accepting files.
- **Tenant-scoped data:** account ownership is checked before accessing documents and retrieval indexes.
- **Bounded ingestion:** page ranges and embedding batches are processed with explicit concurrency and memory limits.
- **Checkpointed OCR ranges:** successful page results can be reused when other pages in a range fail or need retry.
- **Ordered output:** workers may finish out of order, while document/page/chunk ordering and citation page numbers remain deterministic.
- **Validated index publication:** a staged FAISS generation is checked before an atomic manifest switch.
- **Independent source/index retention:** index expiry does not automatically delete the source PDF.
- **Inspectable OCR output:** extracted text and OCR metadata can be retained for debugging; OCR confidence is not a medical correctness score.
- **Component evaluation:** a reproducible 15,000-pair MedQuAD corpus measures dense and production retrieval, while separate samples measure grounded answers, refusals, context handling, guardrails, PubMedQA and MedMCQA. [Methods and results](docs/medical-evaluation.md) keep corpus and model limits visible.

## Performance and validation

Performance numbers are workload- and hardware-specific. The following figures are recorded in the repository's current engineering notes, not universal guarantees.

| Measurement | Recorded result | Context |
| --- | --- | --- |
| 276-page anatomy PDF | 185 seconds | Completed using the memory-limited local profile |
| 106-page scanned-PDF baseline | 97.63 seconds median; 106.45 seconds worst | Earlier one-worker, three-run measurement on an approximately 3.5 GiB WSL host |
| Later render-cache/thread-limit run | 101.40 seconds median; 101.83 seconds worst | Same 106-page workload class; not a benchmark of the latest streaming integration |
| Backend test suite | 64 tests passing | Local unittest run on 2026-12-04 |
| Frontend suite | 6 tests passing | Recorded in the current engineering notes |
| Medical retrieval | 13,980/15,000 paired-answer hits in the top eight (93.2%) | Title-enriched public MedQuAD corpus; not real uploaded PDFs |
| Grounded medical answers | 2/21 insufficient-evidence medical cases answered instead of abstaining | 60-case Nemotron/Qwen judged sample; production readiness is not established |

**Known gaps and limitations**
- The 106-page, under-30-second end-to-end target is **not met** by the recorded measurements.
- The synthetic scanned-page fixture is not representative of full medical textbook pages.
- Representative medical-document OCR quality evaluation remains outstanding.
- The complete multi-worker/tiny-model benchmark matrix and final-source live streaming validation remain outstanding.
- The EC2 Compose file is a capacity proposal, not evidence of a deployed or benchmarked AWS environment.
- Medical production readiness is not established; the public-corpus judge sample needs clinician review, real-document tests and adversarial validation.
- Study Tools currently previews planned flashcards, quizzes and revision notes; these should not be treated as completed capabilities.

For reproduction details and caveats, see [Parallel OCR evidence](docs/PARALLEL_OCR.md), [Local OCR validation](docs/LOCAL_OCR.md) and [Testing](docs/testing.md).

## Getting started

### Prerequisites

- Docker Desktop with Linux containers on Windows/macOS, or Docker Engine and the Compose plugin on Linux.
- Git.
- An authorized model-provider API key for AI-generated study answers.
- Internet access for the first embedding-model download.

### 1. Clone the repository

```bash
git clone https://github.com/Dinesh-Sharma2004/Medical_chatbot.git
cd Medical_chatbot
```

### 2. Configure environment variables

PowerShell:

```powershell
Copy-Item .env.example .env
notepad .env
```

Linux/macOS:

```bash
cp .env.example .env
```

At minimum, configure independent random URL-safe values for `AUTH_SECRET` and `POSTGRES_PASSWORD`. Configure a model-provider key such as `GROQ_API_KEYS` for AI generation.

Before public deployment, configure both Cloudflare Turnstile keys and set:

```dotenv
TURNSTILE_REQUIRED=true
TURNSTILE_SITE_KEY=your_site_key
TURNSTILE_SECRET_KEY=your_secret_key
```

Keep secrets out of source control. See [Environment and model configuration](docs/configuration.md) and [Deployment](docs/deployment.md).

### 3. Validate and start the stack

```bash
docker compose config --quiet
docker compose up -d --build
docker compose ps
```

Follow service logs:

```bash
docker compose logs -f api worker maintenance
```

### 4. Open Medibot

Visit **http://localhost:8080**, register an account, open **My library**, and upload a PDF. Wait for extraction and indexing to finish, then open **AI study chat**, choose a model and source, and ask a question.

### 5. Stop the stack

```bash
docker compose down
```

This stops containers and retains named volumes. **Do not run `docker compose down --volumes` unless you intend to delete this project's persistent volumes, including accounts and uploaded documents.**

## Optional OCR stack

The default Compose stack uses native PDF extraction. To enable the separately isolated local OCR service, start Compose with the OCR override:

```bash
docker compose -f docker-compose.yml -f docker-compose.local-ocr.yml up -d --build
```

The local profile is configured conservatively for memory-limited machines. It uses a persistent small-model worker and explicit limits for CPU, memory, page ranges, in-flight work and image size. Increasing worker count does not automatically improve throughput; measure host memory and CPU before changing concurrency.

See [Parallel OCR architecture and reproduction](docs/PARALLEL_OCR.md) and [initial local OCR validation](docs/LOCAL_OCR.md).

## Testing

Backend:

```bash
python -m compileall backend
python -m unittest discover -s testing/tests
```

Frontend:

```bash
cd frontend
npm ci
npm run build
npx playwright install chromium
npm test
```

For Compose integration and operational checks, see [Testing](docs/testing.md).

## Documentation

| Guide | Description |
| --- | --- |
| [Architecture](docs/architecture.md) | Services, ownership, storage and request boundaries |
| [Configuration](docs/configuration.md) | Environment variables and model providers |
| [Development](docs/development.md) | Local development workflow |
| [Testing](docs/testing.md) | Backend, frontend and integration validation |
| [RAG pipeline](docs/rag-pipeline.md) | PDF ingestion, retrieval, indexing and expiry |
| [API reference](docs/api.md) | API routes and behavior |
| [Security](docs/security.md) | Authentication, privacy and access boundaries |
| [Security audit](docs/security-audit.md) | Security decisions and remaining limitations |
| [Troubleshooting](docs/troubleshooting.md) | Common operational problems |
| [Deployment](docs/deployment.md) | Deployment guidance |
| [Production operations](ops/production-guide.md) | Ubuntu operations and backups |
| [Parallel OCR](docs/PARALLEL_OCR.md) | OCR architecture, evidence and reproduction |
| [Local OCR](docs/LOCAL_OCR.md) | Initial local OCR validation |
| [Ingestion audit](docs/ingestion-audit.md) | Dependency decisions, worker sizing and benchmarks |
| [Local validation](docs/local-validation.md) | Validation status and file inventory |
| [Medical evaluation](docs/medical-evaluation.md) | Component benchmarks, measured scores and readiness limits |

## Project status

Medibot is an actively evolving engineering project. The README distinguishes implemented workflows from planned UI previews and recorded experiments. Check the linked validation and audit documents before treating any performance, deployment or accuracy statement as a guarantee.

## License

See [LICENSE](LICENSE) for license terms.
