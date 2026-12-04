# Testing

Run these commands from the checkout. The Python suite creates temporary SQLite databases and synthetic PDFs. It exercises real flat FAISS persistence with deterministic offline embeddings and mocks external generation. The native fallback tests require PyMuPDF and Poppler pdftotext. Image-only fixtures must fail with their original page numbers.

```sh
python -m compileall backend
python -m unittest discover -s testing/tests
cd frontend
npm ci
npm run build
npx playwright install chromium
npm test
```

Set PLAYWRIGHT_CHROMIUM_EXECUTABLE to use an installed Chromium-based browser. Browser tests exercise the UI against controlled API responses and inspect the downloaded PDF, reload and storage preflight.

For full integration, start Compose and open the frontend. Use a synthetic text PDF and an image-only PDF. Confirm preflight before transferring files. Confirm the text PDF completes and the image-only PDF reports its unreadable pages. Download the retained original, then ask a question using the completed text PDF. Validate the PDF page through a citation. Test with a second account. Verify that index deletion retains the original and re-indexing renews its twelve-hour window. Audit the resulting collection.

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

For source-grounded retrieval, guardrail, context, generator, and external medical benchmark scoring, see [medical evaluation](medical-evaluation.md). Its dataset, FAISS index, and model outputs are ignored local artifacts.
