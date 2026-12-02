# Local development

Start from the quick start in the [README](../README.md). The default Compose file works on Windows with Linux containers, macOS and Ubuntu. It includes the frontend, API, worker, Redis, PostgreSQL and maintenance scheduler.

```sh
docker compose up -d --build
docker compose ps
docker compose logs -f api worker
docker compose exec api python -m backend.maintenance audit
docker compose down
```

For frontend iteration, run npm ci and npm run dev under frontend. Its development proxy targets port 8000. To use this mode, run a local Uvicorn instance on loopback with an explicit disposable SQLite configuration or deliberately configure a loopback development port. Use the Nginx frontend when validating the complete default deployment.

Keep private documents, machine-local .env files, model downloads and runtime databases outside source control. The tests use synthetic documents and isolated temporary storage.

## Frontend workspace

The dashboard, library, chat, tools and settings share the Warm Medical Paper palette, a desktop tab bar and a mobile navigation row. Both themes use locally bundled Commissioner body text and Space Grotesk headings. The public desk includes a hand-authored three-card practice deck. Private documents, storage counters, citations and generated exercises use authenticated API responses.

`components/Desk.jsx` provides the public desk, flashcards, authentication dialog and shared storage and status displays. `components/DocumentRow.jsx` handles document actions and details. The account workspace owns one conversation in React memory across routes. The chat view renders Markdown, tables and math using Markdown-it and KaTeX. It sends the selected document IDs with the request. The former conversation sidebar, gradient utilities and duplicate upload and message components were removed.

Run `npm test` in the frontend directory for controlled browser tests. With the Compose application running, use `node tests/live-browser.mjs` for a real upload and deletion and `node tests/desk-review.mjs` for registration, login, navigation, theme switching, the practice deck and responsive layouts. The live checks create synthetic accounts. Set `PLAYWRIGHT_CHROMIUM_EXECUTABLE` to an installed Chromium browser. Set `MEDIBOT_SCREENSHOTS` to a local output directory for desktop, mobile and dark-theme captures.
