# Initial architecture review

This snapshot describes the application before the Medibot 2 changes. Current behavior and deployment instructions are in the architecture and operations guides.

React currently opens study chat and upload pages. FastAPI authenticates requests against SQLite or PostgreSQL. The upload handler saves files before dispatching to RQ or a daemon thread. Worker state is split between process memory and JSON. Authentication alone does not restrict reads to an owner. Parallel extraction appends chunks in completion order. The FAISS writer stages a replacement of the whole corpus. Browser chat records outlive logout and the database stores a single history blob per account.

Compose publishes PostgreSQL and a second Nginx gateway, starts a duplicate auth service and enables monitoring by default. The backend requirements install an optional CrossEncoder stack. Neither Dockerfile exercises OCR initialization.

## Implementation sequence

Consolidate Compose and OCR dependencies. Move queue status and cancellation to shared state. Normalize chat ownership, messages and expiry in SQL with a dedicated cleanup service. Isolate each account's index and original files. Preserve order through extraction, embedding and index publication. Connect progress, model selection and library navigation to the API. Validate each boundary with isolated fixtures before local integration.

Legacy global vectorstores contain no trustworthy ownership information. Preserve them separately from authenticated collections. Preserve account records and base migrated chat expiry on the original server timestamp.

## Revised lifecycle

The subsequent product briefs superseded the initial chat database proposal. Active chat lives exclusively in frontend memory. Source PDFs persist. The two-hour TTL now starts at each successful document index commit. Index-only removal, explicit re-indexing, storage preflight and temporary capacity reservations share the existing authenticated library and worker.
