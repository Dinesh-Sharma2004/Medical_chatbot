import React, { useState, useEffect, useRef } from "react";
import { useMultiUpload } from "../hooks/useMultiUpload";
import { requestApi, API_BASE } from "../api";

import DocumentRow from "../components/DocumentRow";
import { UploadCloud, FolderOpen, FileText, CheckCircle2, AlertCircle } from "lucide-react";
import { bytes as mb, Storage } from "../components/Desk";
export default function UploadPage({ token }) {
  const {
    library,
    jobs,
    uploadFiles,
    cancelTransfer,
    transfer,
    error,
    reload,
  } = useMultiUpload(token);
  const [message, setMessage] = useState("");
  const [filter, setFilter] = useState("");
  const [subject, setSubject] = useState("");
  const [subjects, setSubjects] = useState([]);
  const [name, setName] = useState("");
  useEffect(() => {
    requestApi(token, "/collections")
      .then(setSubjects)
      .catch((e) => setMessage(e.message));
  }, [token]);
  async function action(fn) {
    try {
      await fn();
      reload();
    } catch (e) {
      setMessage(e.message);
    }
  }
  const pagesByFile = useRef(new WeakMap());
  const [pending, setPending] = useState([]);
  const [ticket, setTicket] = useState(null);
  const [estimate, setEstimate] = useState(null);
  const [selected, setSelected] = useState([]);
  const [busy, setBusy] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [clock, setClock] = useState(Date.now());
  useEffect(() => {
    const timer = setInterval(() => setClock(Date.now()), 10000);
    return () => clearInterval(timer);
  }, []);
  function metadata(files) {
    return files.map((f) => ({
      filename: f.name,
      size_bytes: f.size,
      pages: pagesByFile.current.get(f),
    }));
  }
  async function inspect(files) {
    if (!files.length) return;
    setBusy(true);
    setTicket(null);
    setMessage("");
    setEstimate(null);
    setSelected([]);
    setPending([]);
    try {
      const fresh = [],
        reused = [];
      for (const file of Array.from(files)) {
        if (file.size > (library?.max_file_bytes || Infinity))
          throw new Error(file.name + " exceeds the upload limit");
        if (!file.name.toLowerCase().endsWith(".pdf"))
          throw new Error(file.name + " is not a PDF");
        const bytes = await file.arrayBuffer();
        const { PDFDocument } = await import("pdf-lib");
        try {
          pagesByFile.current.set(
            file,
            (
              await PDFDocument.load(bytes, { updateMetadata: false })
            ).getPageCount(),
          );
        } catch {
          // Browser parsing estimates page count; server validation is authoritative.
          pagesByFile.current.delete(file);
        }
        if (globalThis.crypto?.subtle) {
          const digest = new Uint8Array(
            await crypto.subtle.digest("SHA-256", bytes),
          );
          const hash = Array.from(digest, (b) =>
            b.toString(16).padStart(2, "0"),
          ).join("");
          const existing = await requestApi(
            token,
            "/documents/duplicate/" + hash,
          );
          if (existing.document) {
            reused.push(existing.document.filename);
            continue;
          }
        }
        fresh.push(file);
      }
      if (reused.length)
        setMessage(
          "Already in your library: " +
            reused.join(", ") +
            ". Re-index a retained PDF below if its index expired.",
        );
      if (fresh.length) {
        setEstimate(
          await requestApi(token, "/storage/preflight", "POST", {
            files: metadata(fresh),
          }),
        );
        setPending(fresh);
      }
    } catch (e) {
      setMessage(e.message);
    } finally {
      setBusy(false);
    }
  }
  async function upload() {
    setBusy(true);
    try {
      const ready =
        ticket && ticket.expires_at * 1000 > Date.now()
          ? ticket
          : await requestApi(token, "/storage/prepare-upload", "POST", {
              files: metadata(pending),
            });
      setTicket(null);
      const res = await uploadFiles(pending, ready.reservation_id);
      setMessage(
        res.reused?.length
          ? "Identical PDFs reused"
          : "Upload received. Indexing is queued.",
      );
      setPending([]);
      setEstimate(null);
    } catch (e) {
      setMessage(e.message);
      if (pending.length)
        try {
          setEstimate(
            await requestApi(token, "/storage/preflight", "POST", {
              files: metadata(pending),
            }),
          );
        } catch (refreshError) {
          setEstimate(null);
          setMessage(refreshError.message);
        }
    } finally {
      setBusy(false);
    }
  }
  const eligible =
    library?.documents.filter(
      (d) =>
        ["completed", "expired"].includes(d.index_status) &&
        d.index_size_bytes > 0,
    ) || [];
  const reclaimed = eligible
    .filter((d) => selected.includes(d.id))
    .reduce((n, d) => n + d.index_size_bytes, 0);
  const projected = estimate
    ? Math.max(
        0,
        Math.min(
          estimate.user_index_free + reclaimed,
          estimate.global_index_free + reclaimed,
          estimate.managed_free +
            reclaimed -
            estimate.temporary_bytes -
            estimate.pdf_required,
        ),
      )
    : 0;
  async function removeSelected() {
    if (
      !window.confirm(
        "Only the selected PDF indexes, chunks, and associated extracted indexing data will be deleted. The original PDF files will remain available in My Library and can be indexed again later.",
      )
    )
      return;
    setBusy(true);
    try {
      const ready = await requestApi(token, "/storage/prepare-upload", "POST", {
        files: metadata(pending),
        remove_index_ids: selected,
      });
      setTicket(ready);
      setSelected([]);
      setEstimate(ready.estimate);
      reload();
    } catch (e) {
      setMessage(e.message);
      setSelected([]);
      reload();
      try {
        const updated = await requestApi(token, "/storage/preflight", "POST", {
          files: metadata(pending),
        });
        setEstimate(updated);
      } catch (refreshError) {
        setEstimate(null);
        setMessage(refreshError.message);
      }
    } finally {
      setBusy(false);
    }
  }
  const rows = (library?.documents || []).filter(
    (d) =>
      d.filename.toLowerCase().includes(filter.toLowerCase()) &&
      (!subject || d.collection_id === subject),
  );
  return (
    <section className="library-page">
      <div className="pagehead">
        <div className="eyeline">
          <FolderOpen size={15} /> DOCUMENT WORKSPACE
        </div>
        <h1>My library</h1>
        <p>Upload PDFs, then study from their indexed pages.</p>
      </div>
      <div className="workflow">
        <span aria-current={!pending.length ? "step" : undefined}>
          1 · Choose PDFs
        </span>
        <span aria-current={pending.length ? "step" : undefined}>
          2 · Check storage
        </span>
        <span>3 · Index documents</span>
      </div>
      <div
        className={"dropzone" + (dragging ? " is-dragging" : "")}
        onDragEnter={(e) => { e.preventDefault(); setDragging(true); }}
        onDragLeave={(e) => { if (!e.currentTarget.contains(e.relatedTarget)) setDragging(false); }}
        onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
        onDrop={(e) => {
          e.preventDefault();
          setDragging(false);
          if (!busy) inspect(e.dataTransfer.files);
        }}
      >
        <span className="tile mint">
          <UploadCloud />
        </span>
        <label className="picker">
          Choose PDFs{" "}
          <input
            type="file"
            multiple
            accept=".pdf,application/pdf"
            disabled={busy}
            onChange={(e) => {
              inspect(e.target.files);
              e.target.value = "";
            }}
          />
        </label>
        <p>{busy && transfer === null ? "Checking PDFs…" : "Drop PDFs here"}</p>
        {library?.max_file_bytes && <small>Up to {mb(library.max_file_bytes)} per PDF</small>}
        <small>Scanned pages use OCR.</small>
        {transfer !== null && (
          <div className="upload-transfer">
            <div className="row spread">
              <p role="status">{transfer < 0 ? "Uploading…" : `Uploading ${transfer}%`}</p>
              <button type="button" onClick={cancelTransfer}>Cancel</button>
            </div>
            <progress aria-label="PDF upload progress" value={transfer >= 0 ? transfer : undefined} max="100" />
          </div>
        )}
      </div>
      {library && (
        <section className="panel">
          <h2>Storage availability</h2>
          <Storage data={library.summary} />
        </section>
      )}
      {estimate && (
        <section className="panel upload-review" aria-labelledby="upload-review-title">
          <div className="upload-review-heading">
            <div>
              <h2 id="upload-review-title">Ready to upload</h2>
              <p>Review your PDFs and available storage.</p>
            </div>
            <span className="upload-review-count">{pending.length} {pending.length === 1 ? "PDF" : "PDFs"}</span>
          </div>
          <div className="upload-selection">
            {pending.map((f) => <div className="upload-file" key={f.name + f.size}>
              <FileText size={20} aria-hidden="true" />
              <strong>{f.name}</strong>
              <small>{mb(f.size)}{pagesByFile.current.has(f) ? ` · ${pagesByFile.current.get(f)} pages` : ""}</small>
            </div>)}
          </div>
          <div className="upload-review-summary">
            <span>Estimated index <strong>{mb(estimate.estimated_index_low)}–{mb(estimate.estimated_index_high)}</strong></span>
            <span>Available <strong>{mb(estimate.available_index_bytes)}</strong></span>
          </div>
          <div className={"upload-review-status " + (estimate.fits ? "fits" : "needs-space")} role="status">
            {estimate.fits ? <CheckCircle2 size={18} aria-hidden="true" /> : <AlertCircle size={18} aria-hidden="true" />}
            <span>{estimate.fits ? "Enough space to upload" : "Free up storage to continue"}</span>
          </div>
          {!estimate.fits && (
            <fieldset>
              <legend>Free up index storage</legend>
              {eligible.map((d) => (
                <label key={d.id} className="block">
                  <input
                    type="checkbox"
                    checked={selected.includes(d.id)}
                    onChange={(e) =>
                      setSelected(
                        e.target.checked
                          ? [...selected, d.id]
                          : selected.filter((id) => id !== d.id),
                      )
                    }
                  />
                  {d.filename} · {mb(d.index_size_bytes)} index ·{" "}
                  {mb(d.size_bytes)} PDF · {d.index_status} · expires{" "}
                  {new Date(d.index_expires_at * 1000).toLocaleString()}
                </label>
              ))}
              <p>
                Estimated reclamation {mb(reclaimed)} · projected available{" "}
                {mb(projected)} · remaining shortfall{" "}
                {mb(
                  Math.max(
                    0,
                    estimate.estimated_index_high - projected,
                    estimate.pdf_required - estimate.pdf_free,
                  ),
                )}
              </p>
              <button
                disabled={busy || !selected.length}
                onClick={removeSelected}
              >
                Review and delete selected indexes
              </button>
            </fieldset>
          )}
          <div className="upload-review-actions">
            <button type="button" disabled={busy} onClick={() => { setPending([]); setEstimate(null); setSelected([]); setTicket(null); }}>
              Change PDFs
            </button>
            <button type="button" className="primary" disabled={busy || !estimate.fits} onClick={upload}>
              <UploadCloud size={17} aria-hidden="true" /> Confirm upload
            </button>
          </div>
        </section>
      )}
      {message && <p role="status">{message}</p>}
      {error && <p role="alert">{error}</p>}
      <div className="section-head">
        <h2>Documents</h2>
        {library && <span>{library.documents.length} PDFs</span>}
      </div>
      <div className="filters">
        <input
          aria-label="Search documents"
          placeholder="Search documents"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
        />
        <select
          aria-label="Filter by subject"
          value={subject}
          onChange={(e) => setSubject(e.target.value)}
        >
          <option value="">All subjects</option>
          {subjects.map((c) => (
            <option key={c.id} value={c.id}>
              {c.name}
            </option>
          ))}
        </select>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            action(async () => {
              const data = new FormData();
              data.append("name", name);
              const r = await fetch(API_BASE + "/api/collections", {
                method: "POST",
                headers: { Authorization: "Bearer " + token },
                body: data,
              });
              if (!r.ok) throw new Error("Could not create subject");
              setSubjects(await r.json());
              setName("");
            });
          }}
        >
          <input
            placeholder="New subject name"
            aria-label="New subject name"
            value={name}
            required
            maxLength={80}
            onChange={(e) => setName(e.target.value)}
          />
          <button>Add subject</button>
        </form>
      </div>
      {!library && !error && <p>Loading library…</p>}
      {library && !rows.length && (
        <div className="empty">
          <FolderOpen />
          <h3>
            {library.documents.length
              ? "No matching documents."
              : "Your library is ready for its first PDF."}
          </h3>
          <p>
            {library.documents.length
              ? "Try a different search or subject."
              : "Choose a lecture PDF above to start indexing."}
          </p>
        </div>
      )}
      {rows.map((d) => (
        <DocumentRow
          key={d.id}
          {...{ d, jobs, clock, subjects, token, action }}
        />
      ))}
    </section>
  );
}
