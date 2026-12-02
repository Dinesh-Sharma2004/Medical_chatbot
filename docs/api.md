# API reference

Interactive schemas are available on the internal FastAPI service at /docs. Use the Nginx /api prefix for application calls. Protected endpoints require a Bearer token.

| Method and path | Purpose |
| --- | --- |
| GET /api/live, /api/ready, /api/health | Process liveness, HTTP 503 on required infrastructure failure, and component diagnostics |
| POST /api/auth/register, /api/auth/login | Create or authenticate an account |
| GET /api/auth/me, /api/models | Authenticated identity and configured model catalogue |
| GET /api/documents, /api/documents/{id}, /api/documents/{id}/pdf | Owner's library, metadata and original |
| GET /api/storage/summary | Physical capacity, headroom, usage and reservations |
| POST /api/storage/preflight, /api/storage/prepare-upload | Estimate a file list, then reserve capacity |
| GET /api/documents/duplicate/{sha256} | Check for an identical owner-scoped source |
| POST /api/upload, /api/upload/batch | Upload PDF files. Batch accepts the reservation_id form field. |
| GET /api/ingest/{job_id} | Owner-checked progress |
| POST /api/upload/cancel/{job_id}, /api/upload/retry/{job_id} | Cooperative cancellation or retry |
| DELETE /api/documents/{id}/index | Remove index content and retain the original |
| POST /api/storage/remove-indexes | Validate selected IDs and remove their indexes |
| POST /api/documents/{id}/reindex | Reuse the retained PDF and create a new index lifetime |
| DELETE /api/documents/{id} | Remove the index, original and document record |
| GET, POST /api/collections | List or create subjects |
| PUT /api/documents/{id}/collection | Assign a subject using the collection query parameter |
| POST /api/ask, /api/ask/stream | Source-grounded generation, optional in-memory context and model/document selection |
| GET /api/source/{chunk_id}, /api/pdf/{chunk_id} | Resolve a live citation in the owner's index |
| POST /api/study | Generate a flashcard, MCQ or revision outline from retrieved evidence |

The streaming chat endpoint also accepts an optional `document_ids` array. Retrieval uses the intersection of these IDs, the authenticated user's active indexes and any supplied collection or single-document filter. Omitting the array keeps the previous selection behavior. An empty array selects zero documents.
