import React, { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import {
  BookOpen,
  MessageCircle,
  Send,
  Square,
  Trash2,
  FileText,
  Copy,
  RotateCcw,
} from "lucide-react";
import { requestApi, fetchSourcePdf } from "../api";
import { useAskStream } from "../hooks/useAskStream";
import { useMultiUpload } from "../hooks/useMultiUpload";
import { remaining } from "../components/Desk";
import { exportChat, renderStudyText } from "../services/pdfExport";
import { pushToast } from "../components/ToastContainer";

function RichText({ text }) {
  const ref = useRef(null);
  useEffect(() => {
    renderStudyText(ref.current, text);
  }, [text]);
  return <div className="prose" ref={ref} />;
}
function Evidence({ sources, token, panelRef }) {
  async function open(s) {
    try {
      const url = URL.createObjectURL(await fetchSourcePdf(s.docId, token));
      const a = document.createElement("a");
      a.href = url + "#page=" + s.page;
      a.target = "_blank";
      a.rel = "noopener";
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 60000);
    } catch (e) {
      pushToast({ title: "Source unavailable", msg: e.message, type: "error" });
    }
  }
  return (
    <details
      ref={panelRef}
      open={window.innerWidth > 850}
      className="chat-side"
    >
      <summary>
        <BookOpen size={17} /> Answer sources
      </summary>
      {sources.length ? (
        sources.map((s, i) => (
          <section key={i}>
            <button onClick={() => open(s)}>
              {s.filename} · p. {s.page}
            </button>
            <blockquote>{s.snippet}</blockquote>
          </section>
        ))
      ) : (
        <p>
          Cited pages and excerpts appear here when an answer uses your PDFs.
        </p>
      )}
    </details>
  );
}
export default function ChatPage({ token, history }) {
  const { activeChat, createNewChat, saveChat, clearAllChats } = history;
  const [params] = useSearchParams(),
    [picked, setPicked] = useState(() =>
      params.has("doc") ? [params.get("doc")] : null,
    );
  const { library, error } = useMultiUpload(token);
  const [collections, setCollections] = useState([]);
  const [collection, setCollection] = useState("");
  const docs = (library?.documents || []).filter(
    (d) =>
      d.index_status === "completed" &&
      remaining(d) !== "Expired" &&
      (!collection || d.collection_id === collection),
  );
  const [models, setModels] = useState([]),
    [modelError, setModelError] = useState(""),
    [chosen, setChosen] = useState(""),
    [backup, setBackup] = useState("");
  const [input, setInput] = useState(""),
    [draft, setDraft] = useState(null),
    [mode, setMode] = useState("basic"),
    [style, setStyle] = useState(""),
    [format, setFormat] = useState("md"),
    [sourceIndex, setSourceIndex] = useState(null);
  const { ask, isLoading, cancel } = useAskStream(token);
  const request = useRef(null),
    bottom = useRef(null);
  useEffect(() => {
    let live = true;
    requestApi(token, "/collections")
      .then((rows) => {
        if (live) setCollections(rows);
      })
      .catch((e) => {
        if (live) setModelError(e.message);
      });
    requestApi(token, "/models")
      .then((r) => {
        if (live) setModels(r);
      })
      .catch((e) => {
        if (live) setModelError(e.message);
      });
    return () => {
      live = false;
      request.current = null;
      cancel();
    };
  }, [token, cancel]);
  const modelKey = (m) => m.provider + "/" + m.model_id;
  const available = models.filter((m) => m.availability === "configured"),
    model = chosen
      ? available.find((m) => modelKey(m) === chosen)
      : available[0],
    fallback = available.find((m) => modelKey(m) === backup && m !== model);
  const turns = draft || activeChat?.messages || [];
  const panelRef = useRef(null),
    transcript = useRef(null),
    following = useRef(true);
  useEffect(() => {
    if (following.current && transcript.current)
      transcript.current.scrollTop = transcript.current.scrollHeight;
  }, [turns]);
  const evidence =
    turns[sourceIndex]?.sources ||
    [...turns].reverse().find((m) => m.sources?.length)?.sources ||
    [];
  const ids = picked?.filter((id) => docs.some((d) => d.id === id));
  const canSend = Boolean(model && docs.length && (ids == null || ids.length));
  function stop() {
    request.current = null;
    cancel();
    setDraft(null);
  }
  async function send(regenerate = false) {
    const prior = activeChat?.messages || [],
      base = regenerate ? prior.slice(0, -2) : prior;
    const question = regenerate ? prior.at(-2)?.content : input.trim();
    if (!question || !canSend || isLoading) return;
    const id = activeChat?.chatId || createNewChat(mode),
      rid = crypto.randomUUID?.() || String(Date.now());
    request.current = rid;
    setInput("");
    setSourceIndex(null);
    const selection = { provider: model.provider, model: model.model_id };
    const rows = [
      ...base,
      { role: "user", content: question, timestamp: Date.now() },
    ];
    const bot = { role: "assistant", timestamp: Date.now(), ...selection };
    const sources = (items) =>
      (items || [])
        .map((s) => ({
          ...s,
          docId: s.docId || s.doc_id,
          page: Number(s.page || s.page_number),
          snippet: s.snippet || s.text || "",
        }))
        .filter((s) => s.page && s.docId);
    saveChat(id, rows, mode, selection);
    setDraft([...rows, { ...bot, content: "", status: "streaming" }]);
    const finish = (content, status, items, used = {}) => {
      if (request.current !== rid) return;
      saveChat(
        id,
        [
          ...rows,
          {
            ...bot,
            provider: used.provider || bot.provider,
            model: used.model || bot.model,
            content,
            status,
            sources: sources(items),
          },
        ],
        mode,
        selection,
      );
      request.current = null;
      setDraft(null);
    };
    await ask(question, mode, {
      requestId: rid,
      ...selection,
      history: base,
      study_style: style,
      document_ids: ids,
      collection_id: collection || undefined,
      fallback_provider: fallback?.provider,
      fallback_model: fallback?.model_id,
      onChunk: (text, items) => {
        if (request.current === rid)
          setDraft([
            ...rows,
            {
              ...bot,
              content: text,
              status: "streaming",
              sources: sources(items),
            },
          ]);
      },
      onDone: (text, items, used) => finish(text, "completed", items, used),
      onError: (msg) => finish(msg, "failed", []),
    });
  }
  return (
    <>
      <div className="section-head">
        <div>
          <h1>Study chat</h1>
          <p>
            Questions and answers stay in this tab. Export a copy before
            refreshing.
          </p>
        </div>
      </div>
      <div className="chat-grid">
        <details open={window.innerWidth > 850} className="chat-side">
          <summary>
            <FileText size={17} /> Document context
          </summary>
          {collections.length > 0 && (
            <label>
              Subject
              <select
                value={collection}
                onChange={(e) => {
                  setCollection(e.target.value);
                  setPicked(null);
                }}
              >
                <option value="">All subjects</option>
                {collections.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}
                  </option>
                ))}
              </select>
            </label>
          )}
          <label className="check">
            <input
              type="checkbox"
              checked={picked === null}
              onChange={() => setPicked(picked === null ? [] : null)}
            />
            All indexed PDFs
          </label>
          {docs.map((d) => (
            <label className="check" key={d.id}>
              <input
                type="checkbox"
                checked={picked === null || ids.includes(d.id)}
                onChange={(e) => {
                  const list = ids || docs.map((x) => x.id);
                  setPicked(
                    e.target.checked
                      ? [...list, d.id]
                      : list.filter((x) => x !== d.id),
                  );
                }}
              />
              <span>
                {d.filename}
                <small>Indexed · {remaining(d)}</small>
              </span>
            </label>
          ))}
          {!docs.length && (
            <p>
              {error ||
                (!library ? "Loading documents…" : "No active indexes.")}{" "}
              <Link to="/upload">Open library</Link>
            </p>
          )}
        </details>
        <div className="conversation">
          <div className="chat-actions">
            <label>
              Export format{" "}
              <select
                aria-label="Export format"
                value={format}
                onChange={(e) => setFormat(e.target.value)}
              >
                <option value="md">Markdown</option>
                <option value="pdf">PDF</option>
                <option value="json">JSON</option>
              </select>
            </label>
            {activeChat?.messages.length > 0 && (
              <>
                <button
                  onClick={() =>
                    exportChat(activeChat, format).catch((e) =>
                      pushToast({ title: "Export failed", msg: e.message }),
                    )
                  }
                >
                  Export chat
                </button>
                <button
                  className="iconbutton"
                  aria-label="Clear conversation"
                  onClick={() => {
                    if (confirm("Clear this conversation?")) {
                      stop();
                      clearAllChats();
                      setSourceIndex(null);
                    }
                  }}
                >
                  <Trash2 size={16} />
                </button>
              </>
            )}
          </div>
          <div
            className="transcript"
            ref={transcript}
            onScroll={(e) => {
              const el = e.currentTarget;
              following.current =
                el.scrollHeight - el.scrollTop - el.clientHeight < 60;
            }}
          >
            {!turns.length && (
              <div className="chat-empty">
                <span className="tile mint">
                  <MessageCircle />
                </span>
                <h2>What are you studying?</h2>
                <p>
                  Choose your PDFs and ask about a concept, a comparison or a
                  page in your notes.
                </p>
                {["Explain a key concept", "Compare two concepts"].map((t) => (
                  <button
                    key={t}
                    onClick={() => setInput(t + " from my notes.")}
                  >
                    {t}
                  </button>
                ))}
              </div>
            )}
            {turns.map((m, i) => (
              <article key={i} className={"turn " + m.role}>
                <strong>{m.role === "user" ? "You" : "Medibot"}</strong>
                {m.role === "user" ? (
                  <p>{m.content}</p>
                ) : (
                  <>
                    <RichText
                      text={(m.content || "Preparing an answer…").replace(
                        /<think>[\s\S]*?(<\/think>|$)/g,
                        "",
                      )}
                    />
                    <small>
                      {m.provider} · {m.model}
                    </small>
                    <div className="row">
                      {!!m.sources?.length && (
                        <button
                          onClick={() => {
                            setSourceIndex(i);
                            panelRef.current.open = true;
                            panelRef.current.scrollIntoView({
                              block: "nearest",
                            });
                          }}
                        >
                          View {m.sources.length} sources
                        </button>
                      )}
                      {m.status !== "streaming" && (
                        <button
                          aria-label="Copy response"
                          onClick={() =>
                            navigator.clipboard.writeText(m.content).catch(() =>
                              pushToast({
                                title: "Copy unavailable",
                                msg: "Select the response to copy it.",
                              }),
                            )
                          }
                        >
                          <Copy size={15} />
                        </button>
                      )}
                      {i === turns.length - 1 && !isLoading && (
                        <button onClick={() => send(true)}>
                          <RotateCcw size={14} /> Regenerate
                        </button>
                      )}
                    </div>
                  </>
                )}
              </article>
            ))}
            <div ref={bottom} />
          </div>
          <form
            className="composer"
            onSubmit={(e) => {
              e.preventDefault();
              send();
            }}
          >
            <textarea
              aria-label="Study question"
              placeholder="Type your medical question..."
              value={input}
              maxLength={4000}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (
                  e.key === "Enter" &&
                  !e.shiftKey &&
                  !e.nativeEvent.isComposing
                ) {
                  e.preventDefault();
                  send();
                }
              }}
            />
            <div className="row spread">
              <small>
                {ids?.length ?? docs.length} PDFs ·{" "}
                {model?.model_id || "No configured model"}
              </small>
              {isLoading ? (
                <button type="button" onClick={stop}>
                  <Square size={15} /> Cancel
                </button>
              ) : (
                <button
                  className="primary"
                  disabled={!input.trim() || !canSend}
                >
                  <Send size={15} /> Send
                </button>
              )}
            </div>
          </form>
          <details className="options">
            <summary>Model and study preferences</summary>
            <label>
              Study model
              <select
                value={model ? modelKey(model) : ""}
                onChange={(e) => setChosen(e.target.value)}
                disabled={isLoading}
              >
                {!available.length && (
                  <option value="">No configured model</option>
                )}
                {models.map((m) => (
                  <option
                    key={modelKey(m)}
                    value={modelKey(m)}
                    disabled={m.availability !== "configured"}
                  >
                    {m.provider} · {m.display_name} · {m.availability}
                    {m.pricing_status && m.pricing_status !== "unknown"
                      ? " · " + m.pricing_status
                      : ""}
                    {m.context_length
                      ? " · " + m.context_length + " tokens"
                      : ""}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Fallback model
              <select
                value={fallback ? backup : ""}
                onChange={(e) => setBackup(e.target.value)}
              >
                <option value="">Off</option>
                {available
                  .filter((m) => m !== model)
                  .map((m) => (
                    <option key={modelKey(m)} value={modelKey(m)}>
                      {modelKey(m)}
                    </option>
                  ))}
              </select>
            </label>
            <label>
              Retrieval
              <select value={mode} onChange={(e) => setMode(e.target.value)}>
                <option value="basic">Basic</option>
                <option value="optimized">Optimized</option>
              </select>
            </label>
            <label>
              Study approach
              <select value={style} onChange={(e) => setStyle(e.target.value)}>
                <option value="">Standard</option>
                {[
                  "Simple explanation",
                  "Detailed explanation",
                  "Exam revision",
                  "Clinical scenario",
                  "Compare concepts",
                  "Lecture summary",
                  "Revision notes",
                  "Terminology",
                ].map((s) => (
                  <option key={s}>{s}</option>
                ))}
              </select>
            </label>
          </details>
          {modelError && <p role="alert">{modelError}</p>}
        </div>
        <Evidence panelRef={panelRef} sources={evidence} token={token} />
      </div>
    </>
  );
}
