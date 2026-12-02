# Troubleshooting

| Symptom | Check |
| --- | --- |
| Docker command cannot connect | Start Docker Desktop in Linux-container mode on Windows, or check the Docker Engine service on Ubuntu. Open a new shell after installing the CLI. |
| Compose rejects configuration | Set POSTGRES_PASSWORD and AUTH_SECRET in the root .env and run docker compose config --quiet. |
| Ingestion returns 503 | Inspect docker compose ps and logs for Redis and the worker. Read /api/ready. Compose requires a registered worker. |
| No models in the selector | Set backend provider keys and allowed model IDs, recreate the API, and inspect /api/models while signed in. A listed model may require provider account access. |
| First upload stalls at embedding | Check outbound model download connectivity, space and model-cache volume permissions. Retry after the failed job reaches a terminal state. |
| Native text missing | Check the listed pages for embedded selectable text and verify pdftotext is installed in the worker. For image-only pages, obtain a text-bearing original. An encrypted file must be unlocked before upload. |
| Preflight reports insufficient storage | Review original and index quotas, outstanding reservations, required temporary staging and physical headroom. Select specific indexes for removal and confirm, or reduce the upload size. |
| PDF still exists after expiry | Download or re-index it from My library. The expiry applies to derived index data. |
| Unmapped old vectorstore | Run the audit. Preserve the old files and establish ownership independently before re-uploading under the correct account. |
| User chats disappear after refresh | Chat is memory-only. Export before refreshing. Use **Export chat as PDF** to download the conversation and citations. |
| Deletion fails | Inspect storage availability for a staged replacement and run audit. Keep the current generation intact. Repeat the same authorized deletion after resolving the error. |
