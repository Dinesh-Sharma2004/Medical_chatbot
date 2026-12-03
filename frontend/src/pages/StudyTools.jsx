import { useMultiUpload } from "../hooks/useMultiUpload";
import { Layers, ListChecks, NotebookPen } from "lucide-react";
import { Link } from "react-router-dom";
import React, { useEffect, useState } from "react";
import { requestApi } from "../api";
export default function StudyTools({ token }) {
  const { library, error: libraryError } = useMultiUpload(token);
  const docs = (library?.documents || []).filter(
    (d) =>
      d.index_status === "completed" &&
      (!d.index_expires_at || d.index_expires_at * 1000 > Date.now()),
  );
  const [doc, setDoc] = useState(""),
    [kind, setKind] = useState("Flashcard");
  const [outline, setOutline] = useState("Lecture summary");
  const [topic, setTopic] = useState(""),
    [result, setResult] = useState(null),
    [answer, setAnswer] = useState(null);
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [mark, setMark] = useState("");
  const [models, setModels] = useState([]);
  const [chosen, setChosen] = useState("");
  useEffect(() => {
    let active = true;
    requestApi(token, "/models")
      .then((rows) => { if (active) setModels(rows); })
      .catch((e) => { if (active) setError(e.message); });
    return () => { active = false; };
  }, [token]);
  const available = models.filter((m) => m.availability === "configured");
  const model = available.find((m) => m.provider + "/" + m.model_id === chosen) || available[0];
  async function generate(e) {
    e.preventDefault();
    setBusy(true);
    setError("");
    setResult(null);
    setAnswer(null);
    setMark("");
    try {
      setResult(
        await requestApi(token, "/study", "POST", {
          kind,
          topic:
            kind === "Revision outline"
              ? [outline, topic].filter(Boolean).join(" · ")
              : topic,
          document_id: doc,
          provider: model?.provider,
          model: model?.model_id,
        }),
      );
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  const item = result?.item;
  return (
    <section className="space-y-4">
      <h1 className="text-3xl font-semibold">Study tools</h1>
      <p>Turn your indexed lectures into a revision session.</p>
      <div className="tool-tabs">
        {[
          ["Flashcard", "Flashcards", Layers],
          ["MCQ", "Practice quiz", ListChecks],
          ["Revision outline", "Revision notes", NotebookPen],
        ].map(([k, label, Icon]) => (
          <button
            key={k}
            aria-pressed={kind === k}
            disabled={busy}
            onClick={() => {
              setKind(k);
              setResult(null);
              setError("");
            }}
          >
            <Icon />
            {label}
          </button>
        ))}
      </div>
      <form className="panel tool-form" onSubmit={generate}>
        <h2>
          {kind === "MCQ"
            ? "Build a quiz question"
            : kind === "Flashcard"
              ? "Build a flashcard"
              : "Build revision notes"}
        </h2>
        <label>
          {" "}
          Source{" "}
          <select value={doc} onChange={(e) => setDoc(e.target.value)}>
            <option value="">My indexed library</option>
            {docs.map((d) => (
              <option value={d.id} key={d.id}>
                {d.filename}
              </option>
            ))}
          </select>
        </label>
        <label>
          Study model
          <select value={model ? model.provider + "/" + model.model_id : ""}
            onChange={(e) => setChosen(e.target.value)} disabled={busy}>
            {!available.length && <option value="">No configured model</option>}
            {models.map((m) => <option key={m.provider + "/" + m.model_id}
              value={m.provider + "/" + m.model_id}
              disabled={m.availability !== "configured"}>
              {m.display_name}{m.availability === "configured" ? "" : " · Add API key"}
            </option>)}
          </select>
        </label>
        {kind === "Revision outline" && (
          <label>
            Note format
            <select
              value={outline}
              onChange={(e) => setOutline(e.target.value)}
            >
              {[
                "Lecture summary",
                "Key concepts",
                "Medical terminology",
                "Comparison outline",
              ].map((v) => (
                <option key={v}>{v}</option>
              ))}
            </select>
          </label>
        )}
        <label className="block">
          Topic{" "}
          <input
            value={topic}
            onChange={(e) => setTopic(e.target.value)}
            placeholder={
              kind === "Revision outline"
                ? "e.g. Compare concepts, summarize a lecture or list key terms"
                : "Optional focus for this activity"
            }
            maxLength={500}
          />
        </label>
        <button
          disabled={
            busy || !model || !docs.length || (doc && !docs.some((d) => d.id === doc))
          }
        >
          {busy ? "Generating…" : "Generate"}
        </button>
        {!library && (
          <p role="status">{libraryError || "Loading indexed PDFs…"}</p>
        )}
        {library && !docs.length && (
          <p>
            <Link to="/upload">Index a PDF in My library</Link> to begin.
          </p>
        )}
      </form>
      {error && <p role="alert">{error}</p>}
      {item && (
        <div className="panel space-y-3">
          <h2 className="font-semibold">{item.question || item.title}</h2>
          {item.outline && (
            <p className="whitespace-pre-wrap">{item.outline}</p>
          )}
          {item.options?.map((o, i) => (
            <button
              key={i}
              disabled={answer !== null}
              onClick={() => setAnswer(i)}
            >
              {o}
            </button>
          ))}
          {kind === "Flashcard" && answer === null && (
            <button onClick={() => setAnswer(true)}>Reveal answer</button>
          )}
          {answer !== null && (
            <>
              <p>
                {item.answer ||
                  (answer === item.correct ? "Correct. " : "Correct answer: ") +
                    item.options[item.correct]}
              </p>
              <p>{item.explanation}</p>
              {kind === "Flashcard" && (
                <>
                  <button onClick={() => setMark("Known")}>Known</button>
                  <button onClick={() => setMark("Needs revision")}>
                    Needs revision
                  </button>
                  <span>{mark}</span>
                </>
              )}
            </>
          )}
          <p className="text-sm">
            Source · {result.source.filename}, p. {result.source.page}
          </p>
          <blockquote>{result.source.snippet}</blockquote>
        </div>
      )}
    </section>
  );
}
