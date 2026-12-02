# PDF ingestion and retrieval

1. The browser submits filenames, sizes and any available page estimates to preflight. The API combines user/global quotas, physical free space, headroom, reservations, estimated text/chunks, flat vector width and temporary rebuild space.
2. The student confirms the estimate. A short-lived SQL reservation holds capacity. Upload validation checks PDF structure, encryption, actual size, page count and a streamed SHA-256. An identical hash can be reused within that account.
3. RQ receives paths to private originals. The worker attempts native PDFium extraction, PyPDF fallback and OCR for missing pages. It processes bounded page batches and aligns embedding batches by original offset.
4. The writer locks the tenant, loads the latest flat FAISS generation, merges chunks, saves and reloads staging, verifies membership, and atomically switches the manifest. The manifest maps document IDs to chunk IDs, positions and extracted pages. Permanent storage includes index files, manifest and fulltext. Shared index bytes are allocated across member documents by vector count.
5. The commit records indexed_at and index_expires_at for newly indexed documents. Existing members retain their expiry. The API filters expired evidence immediately. Maintenance physically removes the expired member and its page files under the same lock. Original PDFs remain available for download and re-indexing.
6. Retrieval uses FastEmbed, FAISS and the hybrid dense and BM25 reranking. Sources include filename, human page, snippet and evidence rank. The generation gateway receives the same retrieved evidence for each enabled provider. Failed streams surface an error.

Deletion writes a validated replacement generation for surviving vectors, then removes the obsolete generation. Manual index removal and full PDF deletion use distinct actions. A cleanup job checks expected expiry while holding the tenant lock so an obsolete task cannot delete a newer index.
