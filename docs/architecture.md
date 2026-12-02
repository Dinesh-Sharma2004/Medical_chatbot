# Architecture

The public entry point is the non-root Nginx frontend on port 8080. Nginx serves Vite assets and proxies /api to a single FastAPI service. The API mounts the authentication router. The worker and maintenance service run entry points from the API image.

| Component | State and responsibility |
| --- | --- |
| PostgreSQL | Accounts, subject collections, document ownership, hashes, lifecycle timestamps, usage, reservations and index deletion journals |
| Redis and RQ | Queue, worker presence, conditional job transitions, cancellation and terminal metadata TTL |
| Shared app-data volume | Per-account original PDFs and job lease files |
| Shared index volume | Per-account FAISS flat index generations, manifest pointer, extracted pages and staging directories |
| Model-cache volume | Shared CPU embedding model downloads |
| Maintenance | A single scheduled sweep for expired indexes, unconsumed reservations, abandoned ingestion and staged artifacts |
| React | In-memory session conversations, model choice, citation snapshots and on-demand local exports |

The API derives the owner from a verified bearer token. Each account has a separate filesystem root derived from its ID. Retrieval loads that account's generation, then narrows the result to indexed, unexpired documents and the selected scope. Collections are subject groups within an account.

Uploads reserve space in a database transaction. A unique owner/hash constraint prevents duplicate files within an account. Redis state updates use optimistic transactions. The worker extracts pages in bounded batches, embeds ordered chunks, serializes collection writes with a shared-volume OS lock, and publishes a validated generation by atomically replacing the manifest.

SQLite and local background execution support single-machine tests. Compose explicitly requires PostgreSQL, Redis and a registered RQ worker. Optional monitoring uses a Compose profile. Historical Kubernetes manifests are outside the supported Compose deployment.
