# Medibot

Medibot is a source-grounded medical study workspace. Students upload lecture PDFs, organize subjects, ask questions with page citations, and generate flashcards, multiple-choice questions and revision outlines. Accounts and PDFs persist. Study chats live in the open app's memory. Choose **Export chat as PDF** to download a copy before refreshing.

An index is available for two hours after a successful commit. Expiry removes its vectors and extracted page text. The original PDF stays in My library and can be re-indexed.

## Run locally

Use Docker Desktop in Linux-container mode on Windows or macOS. On Ubuntu use Docker Engine with the Compose plugin.

```powershell
git clone https://github.com/Dinesh-Sharma2004/Medical_chatbot
cd Medical_chatbot
Copy-Item .env.example .env
notepad .env
```

On Linux and macOS use `cp .env.example .env` and edit the copy. In an existing checkout with a configured `.env`, keep that file. Set independent, random, URL-safe values for `AUTH_SECRET` and `POSTGRES_PASSWORD`. For generation, configure an authorized model and its API key. The first embedding run needs internet access to download the configured CPU model.

```sh
docker compose config --quiet
docker compose up -d --build
docker compose ps
docker compose logs -f api worker maintenance
```

Open [Medibot locally](http://localhost:8080), register an account and open **My library**. Choose a PDF to preview storage impact, then confirm the upload. Follow extraction and embedding progress. In **AI study chat**, select a model and source, ask a question and open a cited page.

`docker compose down` stops services and retains named volumes. **`docker compose down --volumes` deletes this project's named volumes, including accounts and uploaded documents.**

## Operator guides

- [Architecture and ownership](docs/architecture.md)
- [Environment and model configuration](docs/configuration.md)
- [Development](docs/development.md) and [testing](docs/testing.md)
- [Ingestion, indexing and expiry](docs/rag-pipeline.md)
- [API](docs/api.md), [security](docs/security.md) and [troubleshooting](docs/troubleshooting.md)
- [Deployment](docs/deployment.md) and [Ubuntu operations and backups](ops/production-guide.md)
- [Local validation and exact file inventory](docs/local-validation.md)
- [Dependency audit, worker sizing and benchmarks](docs/ingestion-audit.md)
