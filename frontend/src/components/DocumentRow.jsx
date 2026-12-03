import React from "react";
import { Link } from "react-router-dom";
import { requestApi, API_BASE } from "../api";
import { bytes as mb, Status, remaining } from "./Desk";

export default function DocumentRow({
  d,
  jobs,
  clock,
  subjects,
  token,
  action,
}) {
  const job = jobs[d.job_id];
  const batchFinished = job?.status === "completed";
  return (
    <article className="panel document" id={"doc-" + d.id}>
      <Status
        value={
          (!batchFinished && job?.stage) ||
          (d.index_status === "completed" && remaining(d, clock) === "Expired"
            ? "expired"
            : d.index_status)
        }
      />
      <h2>{d.filename}</h2>
      {d.index_status === "completed" && remaining(d, clock) !== "Expired" && (
        <Link to={"/chat?doc=" + encodeURIComponent(d.id)}>
          Study this PDF →
        </Link>
      )}
      <p>
        {mb(d.pdf_size_bytes ?? d.size_bytes)} PDF · {d.pages ?? "—"} pages ·{" "}
        {mb(d.index_size_bytes)} index
      </p>
      {d.index_status === "completed" && <p>{remaining(d, clock)}</p>}
      {["expired", "removed"].includes(d.index_status) && (
        <p>Your original PDF is available for re-indexing.</p>
      )}
      <details>
        <summary>Document details</summary>
        <p>
          Uploaded {new Date(d.created_at * 1000).toLocaleString()} ·{" "}
          {d.chunks ?? 0} chunks · {d.embeddings ?? 0} vectors
        </p>
        {d.indexed_at > 0 && (
          <p>
            Indexed {new Date(d.indexed_at * 1000).toLocaleString()} · Expires{" "}
            {new Date(d.index_expires_at * 1000).toLocaleString()}
          </p>
        )}
      </details>
      {!!d.skipped_pages?.length && (
        <details><summary>Skipped pages ({d.skipped_pages.length})</summary><p role="status">{d.skipped_pages.join(", ")}. No usable text was recovered for these pages; they are excluded from the index.</p></details>
      )}
      {d.extraction_summary?.total_pages > 0 && <details>
        <summary>Page extraction report</summary>
        <p>{d.extraction_summary.total_pages} total · {d.extraction_summary.native_pages} native · {d.extraction_summary.ocr_attempted_pages} OCR attempted · {d.extraction_summary.ocr_recovered_pages} OCR recovered · {d.extraction_summary.blank_pages.length} blank · {d.extraction_summary.skipped.length} skipped</p>
        {!!d.extraction_summary.low_confidence_pages?.length && <p>Verify low-confidence pages: {d.extraction_summary.low_confidence_pages.join(", ")}</p>}
        {!!d.extraction_summary.error_pages?.length && <p role="alert">Extraction errors on pages {d.extraction_summary.error_pages.join(", ")}. Successfully recovered pages remain indexed.</p>}
        {!!d.extraction_summary.ocr_ranges?.length && <p>{d.extraction_summary.ocr_ranges.length} OCR ranges: {d.extraction_summary.ocr_ranges.map(r => `${r.range_start ?? "?"}–${r.range_end ?? "?"} ${r.state.replaceAll("_", " ")}`).join("; ")}</p>}
        {d.extraction_summary.warnings?.map(w => <p key={w.page}>Page {w.page}: {w.warnings.join(" ")}</p>)}
      </details>}
      {batchFinished && d.status === "error" && <p role="status">No usable text was found in this PDF.</p>}
      {job && !batchFinished && (
        <p role="status">
          {jobs[d.job_id].detail}{" "}
          {jobs[d.job_id].progress != null ? jobs[d.job_id].progress + "%" : ""}
        </p>
      )}
      {job && !batchFinished && (
        <progress
          aria-label="Indexing progress"
          value={jobs[d.job_id].progress}
          max="100"
        />
      )}
      {!batchFinished && jobs[d.job_id]?.total_pages > 0 && <small>
        {job.processed_pages || 0} / {job.total_pages} pages checked ·{" "}
        {job.extracted_pages != null && <>{job.extracted_pages} extracted · {job.blank_pages} blank · {job.skipped_page_count} skipped · </>}
        {job.ocr_attempted_pages != null && <>{job.native_pages} native · {job.ocr_attempted_pages} OCR attempted · {job.ocr_recovered_pages} OCR recovered · {job.low_confidence_pages} low confidence · </>}
        {jobs[d.job_id].processed_chunks || 0} chunks ·{" "}
        {jobs[d.job_id].embedded_chunks || 0} embeddings
      </small>}
      <div className="doc-actions">
        <select
          aria-label={"Subject for " + d.filename}
          value={d.collection_id || ""}
          onChange={(e) =>
            action(() =>
              requestApi(
                token,
                "/documents/" +
                  d.id +
                  "/collection?collection=" +
                  e.target.value,
                "PUT",
              ),
            )
          }
        >
          <option value="">Unfiled</option>
          {subjects.map((c) => (
            <option key={c.id} value={c.id}>
              {c.name}
            </option>
          ))}
        </select>
        <button
          onClick={() =>
            action(async () => {
              const r = await fetch(
                API_BASE + "/api/documents/" + d.id + "/pdf",
                { headers: { Authorization: "Bearer " + token } },
              );
              if (!r.ok) throw new Error("PDF unavailable");
              const url = URL.createObjectURL(await r.blob());
              const link = document.createElement("a");
              link.href = url;
              link.download = d.filename;
              link.click();
              setTimeout(() => URL.revokeObjectURL(url), 2000);
            })
          }
        >
          Download PDF
        </button>
        {["queued", "processing"].includes(d.status) && (
          <button
            onClick={() =>
              action(() =>
                requestApi(token, "/upload/cancel/" + d.job_id, "POST"),
              )
            }
          >
            Cancel job
          </button>
        )}
        {["removed", "expired", "error", "canceled"].includes(
          d.index_status,
        ) && (
          <button
            onClick={() =>
              action(() =>
                requestApi(token, "/documents/" + d.id + "/reindex", "POST"),
              )
            }
          >
            Re-index PDF
          </button>
        )}
        {d.index_size_bytes > 0 && d.status === "completed" && (
          <button
            onClick={() => {
              if (
                window.confirm(
                  "Delete this index and its extracted text? The original PDF stays in My library.",
                )
              )
                action(() =>
                  requestApi(token, "/documents/" + d.id + "/index", "DELETE"),
                );
            }}
          >
            Delete index
          </button>
        )}
        {["completed", "removed", "expired", "error", "canceled"].includes(
          d.status,
        ) && (
          <button
            onClick={() => {
              if (
                window.confirm(
                  "Permanently delete " +
                    d.filename +
                    ", its index and extracted text?",
                )
              )
                action(() => requestApi(token, "/documents/" + d.id, "DELETE"));
            }}
          >
            Delete PDF and all data
          </button>
        )}
      </div>
    </article>
  );
}
