# Testing

Run these commands from the checkout. The Python suite creates temporary SQLite databases and synthetic PDFs. It exercises real flat FAISS persistence with deterministic offline embeddings and mocks external generation. Scanned PDF tests additionally require Poppler, RapidOCR. The Docker image tests the OCR imports and constructs RapidOCR during build.

```sh
python -m compileall backend
python -m unittest discover -s testing/tests
cd frontend
npm ci
npm run build
npx playwright install chromium
npm test
```

Set PLAYWRIGHT_CHROMIUM_EXECUTABLE to use an installed Chromium-based browser. Browser tests exercise the UI against controlled API responses and inspect downloads, the print view, reload and storage preflight.

For full integration, start Compose and open the frontend. Use a synthetic text PDF and an image-only PDF. Confirm preflight before transferring files. Follow RQ processing to completion and ask a question. Validate the PDF page through a citation. Test with a second account. Verify that index deletion retains the original and re-indexing renews its two-hour window. Audit the resulting collection.

```sh
docker compose config --quiet
docker compose build
docker compose up -d
docker compose ps
docker compose logs --tail 80 api worker
docker compose exec api python -m backend.maintenance audit
docker compose --profile monitoring config --quiet
```

Run the live synthetic integration exercise against a fresh local stack with `python testing/compose_smoke.py`. Add `--check-chat` to send one synthetic question to the configured provider and verify the cited page. The script creates a test account and deletes its test documents after its checks.
