# Initial Medibot 2 validation

This report records the first local acceptance run. See [the ingestion and dependency audit](ingestion-audit.md) for subsequent changes and measurements.

Validated on Windows with Docker Desktop running Linux containers. The Ubuntu deployment target uses the same Compose files. All six core services passed their health checks under the production Compose limits. Prometheus and Grafana were checked separately under the monitoring profile.

| Check | Local outcome |
| --- | --- |
| Backend suite | 26 tests passed on the host and in the Linux backend image. Coverage includes ownership, storage reservations, concurrent ingestion, worker recovery, physical storage reclamation, model adapters and OCR. |
| Frontend | Production build succeeded. Two Playwright tests passed for follow-up context, tab privacy, manual exports and upload gating. PDF export was checked through the browser print view. |
| Browser with real services | Edge confirmed that selecting a PDF sent no upload until confirmation, followed background indexing and exercised both deletion actions. |
| PostgreSQL, Redis, RQ and FAISS | Indexed native-text and scanned synthetic PDFs. The integration check advanced an index deadline in PostgreSQL, observed physical reclamation, retained the source and successfully re-indexed it through RQ. |
| Live generated answer | Groq returned HTTP 401. Retrieval and cited PDF access worked. Successful live generation, including generated study material, still needs an accepted provider credential. NVIDIA NIM and OpenRouter were tested with simulated provider responses. |

## Local operations

Open http://localhost:8080. The existing ignored root `.env` contains local credentials. Keep it private. To repeat startup in the current checkout, run:

```powershell
Set-Location 'D:\Medical_Chatbot\Medical_chatbot-main'
docker compose -f docker-compose.yml -f docker-compose.production.yml up -d --build --wait
docker compose ps
```

To restore live generation, replace `GROQ_API_KEYS` in the root `.env`, then run `docker compose -f docker-compose.yml -f docker-compose.production.yml up -d api`. Select a configured model and ask a question about an indexed PDF. The optional fallback is off by default. Selecting a fallback authorizes sending the question and its evidence to that model if the primary fails before producing text.

New conversations live in tab memory. Older installations may have historical records in their former chat table. The [security guide](security.md) covers operator-managed removal. Source PDFs and accounts use persistent volumes. See the [Ubuntu operations guide](../ops/production-guide.md) for host sizing, environment setup and backups. Deployment to AWS and publication to Git were outside this local run.

## Changed files

The following paths are relative to the repository root. The local credential file is excluded.

### Added

- `.env.example`
- `.env.production.example`
- `backend/library.py`
- `backend/maintenance.py`
- `backend/providers.py`
- `backend/requirements-rerank.txt`
- `docker-compose.production.yml`
- `docs/local-validation.md`
- `docs/medibot-2-audit.md`
- `frontend/playwright.config.js`
- `frontend/src/pages/StudyTools.jsx`
- `frontend/tests/live-browser.mjs`
- `frontend/tests/start-vite.js`
- `frontend/tests/workspace.spec.js`
- `testing/compose_smoke.py`
- `testing/tests/test_providers.py`

### Modified

- `.dockerignore`
- `.gitignore`
- `.gitlab-ci.yml`
- `README.md`
- `backend/auth_core.py`
- `backend/ingest.py`
- `backend/ingest_worker.py`
- `backend/job_store.py`
- `backend/main.py`
- `backend/queueing.py`
- `backend/rag_chain.py`
- `backend/requirements.txt`
- `docker-compose.yml`
- `docker/backend.Dockerfile`
- `docker/frontend.Dockerfile`
- `docs/api.md`
- `docs/architecture.md`
- `docs/configuration.md`
- `docs/deployment.md`
- `docs/development.md`
- `docs/rag-pipeline.md`
- `docs/security.md`
- `docs/testing.md`
- `docs/troubleshooting.md`
- `frontend/nginx/nginx.conf`
- `frontend/package-lock.json`
- `frontend/package.json`
- `frontend/src/App.jsx`
- `frontend/src/api.js`
- `frontend/src/components/AuthPanel.jsx`
- `frontend/src/components/ChatHistorySidebar.jsx`
- `frontend/src/components/ChatInput.jsx`
- `frontend/src/hooks/useAskStream.js`
- `frontend/src/hooks/useChatHistory.js`
- `frontend/src/hooks/useMultiUpload.js`
- `frontend/src/main.jsx`
- `frontend/src/pages/ChatPage.jsx`
- `frontend/src/pages/UploadPage.jsx`
- `frontend/src/services/chatStorage.js`
- `frontend/src/services/pdfExport.js`
- `frontend/src/styles/tailwind.css`
- `ops/production-guide.md`
- `ops/prometheus/prometheus.yml`
- `testing/tests/test_api.py`
- `testing/tests/test_ingest.py`

### Removed

- `Dockerfile`
- `docker-compose.ports.override.yml`
- `render.yaml`
