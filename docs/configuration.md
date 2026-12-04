# Configuration

Compose reads the repository-root .env file. .env.example and .env.production.example contain CPU defaults. Backend keys stay outside the frontend image. Use URL-safe secrets in interpolated PostgreSQL connection strings. Changing the password variable on an initialized volume does not rotate the PostgreSQL role password.

| Setting | Meaning |
| --- | --- |
| AUTH_SECRET, POSTGRES_PASSWORD | Required independent secrets. Keep AUTH_SECRET stable across replicas and restarts. |
| TURNSTILE_REQUIRED, TURNSTILE_SITE_KEY, TURNSTILE_SECRET_KEY | Set `TURNSTILE_REQUIRED=true` for public deployments and provide both Cloudflare Turnstile keys. Only the site key reaches the browser. Missing keys stop startup when required. |
| POSTGRES_DB, POSTGRES_USER | Database and role initialized on the first volume startup |
| GROQ_API_KEYS | Comma-separated Groq keys |
| NVIDIA_NIM_API_KEY | Optional server-side provider credentials |
| GROQ_BASE_URL, NVIDIA_NIM_BASE_URL | Operator-controlled OpenAI-compatible base URLs |
| DEFAULT_LLM_PROVIDER, DEFAULT_LLM_MODEL | Server defaults for requests without a selection |
| LLM_MAX_TOKENS | Maximum response tokens, default 1024. Keep generation and evaluation runs on the same cap; smaller caps can produce empty completions from reasoning models. |
| AI_MODEL_CATALOG_JSON | Allowlist of objects with provider and model_id. Optional display name, pricing, context length and rate-limit annotations. |
| MODEL_DISCOVERY_ENABLED | Refresh allowlisted catalogue metadata from configured providers. Discovery is cached. |
| EMBED_MODEL, EMBEDDING_DIMENSIONS | FastEmbed model and its dimension for capacity estimates. Changing an embedding space requires rebuilding indexes. |
| EMBED_BATCH_SIZE, EMBED_MAX_CONCURRENCY, EMBED_THREADS | Embedding batch size and CPU concurrency |
| PDF_PAGE_BATCH_SIZE, PDF_MAX_IN_FLIGHT_BATCHES, PDF_EXTRACTION_MAX_WORKERS | Pages per range, outstanding ranges and parallel native readers |
| INDEX_TTL_SECONDS | Defaults to 43200 seconds from successful publication. Retrieval checks expiry independently of sweep timing. |
| INDEX_AUTO_CLEANUP_ENABLED, INDEX_CLEANUP_INTERVAL_SECONDS | Enable scheduled physical expiry and set sweep frequency, default 300 seconds |
| DOCUMENT_MAX_FILE_SIZE_MB, DOCUMENT_MAX_COUNT_PER_USER, DOCUMENT_MAX_PAGES, MAX_UPLOAD_FILES | Defaults: 50 MiB per PDF, 50 documents per account, no page cap (`DOCUMENT_MAX_PAGES=0`), five files per batch. Positive page limits remain supported. |
| DOCUMENT_STORAGE_QUOTA_MB_PER_USER, DOCUMENT_MAX_TOTAL_STORAGE_MB | Original PDF quotas per user and globally. MAX_TOTAL_STORAGE_MB is a compatible alias. |
| INDEX_STORAGE_QUOTA_MB_PER_USER, INDEX_STORAGE_GLOBAL_QUOTA_MB | Separate permanent index allowances |
| STORAGE_RESERVED_HEADROOM_MB | Physical disk capacity withheld for the OS, databases, Docker, logs and other services |
| STORAGE_ESTIMATION_SAFETY_FACTOR, ESTIMATED_PAGE_CHARS | Estimation controls. The calculation uses vector dimension, overlap, text volume, overhead and observed owner-specific size ratios. |
| STORAGE_RESERVATION_TTL_SECONDS | Expiry of unconsumed upload tickets and minimum age before abandoned-job recovery |
| TEMP_FILE_TTL_SECONDS, STORAGE_RECONCILIATION_ENABLED | Staging cleanup grace and periodic integrity audit |
| DOCUMENT_RETENTION_DAYS | Zero retains source PDFs until explicit deletion. A positive value opts into a separate PDF age policy. |
| UPLOAD_JOB_TTL_SECONDS | Expiration of terminal Redis job metadata |
| CORS_ORIGINS | Comma-separated browser origins for separate frontend development |
| FRONTEND_HOST_PORT | Published frontend port, default 8080 |
| GRAFANA_ADMIN_PASSWORD, GRAFANA_DISABLE_INITIAL_ADMIN_CREATION | For optional monitoring, set GRAFANA_DISABLE_INITIAL_ADMIN_CREATION=false and supply a strong password to create an initial admin. |

### Provider example

The built-in catalogue displays GPT OSS 120B and Nemotron. Nemotron remains visible but unavailable until `NVIDIA_NIM_API_KEY` is set. Configure exact IDs enabled in your account when overriding the catalogue. A configured key does not verify model access. Nemotron 3.5 Lightning retains reasoning, with a 2,048-token reasoning budget and 4,096-token minimum response cap. The generic 1,024-token cap produced empty answers on medical exam questions, while direct-answer mode reduced answer quality in a diagnostic sample. Other models keep the configured cap.

```dotenv
DEFAULT_LLM_PROVIDER=groq
AI_MODEL_CATALOG_JSON='[{"provider":"groq","model_id":"openai/gpt-oss-120b","display_name":"GPT OSS 120B"},{"provider":"nvidia","model_id":"nvidia/nemotron-3.5-lightning-30b-a3b","display_name":"Nemotron"}]'
```

For explicit CPU reranking install a compatible CPU-only PyTorch build plus backend/requirements-rerank.txt in a derived image, then set CROSS_ENCODER_ENABLED=true. The default deployment uses FastEmbed and FAISS without PyTorch.

## Native PDF ingestion

For the two-vCPU, 8 GB host, start with one RQ worker, one admitted job, one extraction worker and one concurrent embedding batch. The example environments set these limits. Keep the mounted data and index volumes and the existing PostgreSQL credentials when rebuilding. The worker tries PDFium, PyMuPDF, PyPDF and Poppler in that order. Unreadable nonblank pages are skipped and listed by original page number. Files with readable pages are indexed. A file with no usable text remains available for download and has no new index. Existing completed indexes remain available.

## Optional parallel PaddleOCR

The base stack remains native-only. Merge `docker-compose.local-ocr.yml` to enable the isolated persistent OCR workers. See [the README](../README.md#ocr-configuration-and-operating-limits) for current settings and [Parallel OCR](PARALLEL_OCR.md) for measured limits and validation commands.
