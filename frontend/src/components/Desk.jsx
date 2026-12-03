import React, { useEffect, useRef, useState } from "react";
import {
  Activity,
  ArrowRight,
  BookOpen,
  Brain,
  ChevronLeft,
  ChevronRight,
  FileStack,
  HeartPulse,
  Layers,
  MessageCircle,
  Moon,
  RotateCcw,
  Sun,
  X,
} from "lucide-react";
import { useTheme } from "../context/ThemeContext";

export function Brand() {
  return (
    <span className="brand">
      <span className="brandmark">
        <Activity size={25} />
      </span>
      Medibot<span className="branddot">.</span>
    </span>
  );
}
export function ThemeSwitch() {
  const { theme, toggleTheme } = useTheme();
  return (
    <button
      className="iconbutton"
      title="Switch theme"
      aria-label="Switch theme"
      onClick={toggleTheme}
    >
      {theme === "dark" ? <Sun /> : <Moon />}
    </button>
  );
}
export function Modal({ title, close, children }) {
  const ref = useRef(null);
  useEffect(() => {
    const dialog = ref.current;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  return (
    <dialog
      ref={ref}
      onCancel={close}
      onClick={(e) => {
        if (e.target === ref.current) close();
      }}
      aria-label={title}
    >
      <section>
        <div className="row spread">
          <h2>{title}</h2>
          <button
            className="iconbutton"
            onClick={close}
            aria-label="Close dialog"
          >
            <X />
          </button>
        </div>
        {children}
      </section>
    </dialog>
  );
}
const cards = [
  {
    topic: "Anatomy",
    icon: HeartPulse,
    question: "Which chamber of the heart pumps blood to the body?",
    answer: "The left ventricle.",
    detail: "It pumps oxygenated blood into the aorta.",
  },
  {
    topic: "Neuroanatomy",
    icon: Brain,
    question: "Which part of the brain helps coordinate movement?",
    answer: "The cerebellum.",
    detail: "It helps fine-tune movement, posture and balance.",
  },
  {
    topic: "Histology",
    icon: Layers,
    question: "What type of tissue lines the inside of blood vessels?",
    answer: "Endothelium.",
    detail: "It is a single layer of flattened epithelial cells.",
  },
];
export function PracticeDeck() {
  const [index, setIndex] = useState(0),
    [back, setBack] = useState(false);
  const card = cards[index],
    Icon = card.icon;
  function move(n) {
    setIndex((index + n + cards.length) % cards.length);
    setBack(false);
  }
  return (
    <div className="deck-zone">
      <div className="card-stack">
        <button
          className={"practice-card " + (back ? "flipped" : "")}
          onClick={() => setBack(!back)}
          aria-label={
            back ? "Show flashcard question" : "Reveal flashcard answer"
          }
        >
          <span className="row spread">
            <span className="card-label">
              <span className="dot" /> {card.topic}
            </span>
            <Icon className="card-symbol" size={34} />
          </span>
          <strong aria-live="polite">
            {back ? card.answer : card.question}
          </strong>
          {back && <small>{card.detail}</small>}
          <span className="flip">
            <RotateCcw size={14} />
            {back ? "Back to question" : "Flip for answer"}
          </span>
        </button>
      </div>
      <div className="deck-controls">
        <button aria-label="Previous practice card" onClick={() => move(-1)}>
          <ChevronLeft />
        </button>
        <span>
          Practice deck · {index + 1} / {cards.length}
        </span>
        <button aria-label="Next practice card" onClick={() => move(1)}>
          <ChevronRight />
        </button>
      </div>
    </div>
  );
}
export const destinations = [
  {
    route: "/upload",
    title: "My library",
    desc: "Upload and organize your lecture PDFs.",
    icon: FileStack,
    color: "butter",
  },
  {
    route: "/chat",
    title: "Study chat",
    desc: "Ask questions with your notes open.",
    icon: MessageCircle,
    color: "mint",
  },
  {
    route: "/study",
    title: "Study tools",
    desc: "Flashcards, quizzes and notes are coming soon.",
    icon: Layers,
    color: "lilac",
  },
];
export function DeskHome({ user, go, children }) {
  return (
    <>
      <div className="pagehead">
        <div className="eyeline">
          <span className="dot" /> STUDY WORKSPACE
        </div>
        <h1>
          {user
            ? "Welcome back, " + (user.name || "student").split(" ")[0] + "."
            : "Your study desk"}
        </h1>
      </div>
      <section className="desk-hero">
        <div className="hero-copy">
          <span className="index-tab">
            <BookOpen size={16} /> Medical education
          </span>
          <h2>
            Your notes, <em>in practice.</em>
          </h2>
          <p>
            Bring your lecture PDFs. Ask questions, revisit tricky concepts and
            turn what you read into practice.
          </p>
          <button className="primary" onClick={() => go("/upload")}>
            Upload a PDF <ArrowRight size={16} />
          </button>
        </div>
        <PracticeDeck />
      </section>
      <div className="section-head">
        <h2>Study shortcuts</h2>
      </div>
      <div className="shortcuts">
        {destinations.map(({ route, title, desc, icon: Icon, color }) => (
          <button className="shortcut" key={route} onClick={() => go(route)}>
            <span className={"tile " + color}>
              <Icon />
            </span>
            <strong>{title}</strong>
            <span>{desc}</span>
            <ArrowRight className="shortcut-arrow" size={17} />
          </button>
        ))}
      </div>
      {children}
    </>
  );
}
export function Status({ value }) {
  const labels = {
    extracting: "Extracting native text", fallback: "Checking embedded text", text_validation: "Validating page text",
    waiting_ocr: "Waiting for OCR", ocr_processing: "Reading scanned page", ocr_retry: "Improving scan recognition",
    unextractable: "Unreadable page", chunking: "Preparing chunks", validating: "Validating index",
    embedding: "Generating embeddings",
    saving: "Building index",
    queued: "Queued",
    expired: "Expired",
    deleting: "Deleting",
    completed: "Indexed",
    error: "Failed",
    removed: "Index removed",
    processing: "Processing",
    publishing: "Publishing index",
    committing: "Publishing index",
  };
  return (
    <span className={"status s-" + value}>
      <span className="dot" />
      {labels[value] || value || "Uploaded"}
    </span>
  );
}
export const bytes = (n) =>
  n == null
    ? "—"
    : n >= 1073741824
      ? (n / 1073741824).toFixed(1) + " GiB"
      : n >= 1048576
        ? (n / 1048576).toFixed(1) + " MiB"
        : n >= 1024
          ? Math.ceil(n / 1024) + " KiB"
          : n + " B";
export function remaining(doc, now = Date.now()) {
  if (!doc.index_expires_at) return "";
  const minutes = Math.ceil((doc.index_expires_at * 1000 - now) / 60000);
  return minutes <= 0
    ? "Expired"
    : minutes >= 60
      ? Math.floor(minutes / 60) + "h " + (minutes % 60) + "m remaining"
      : minutes + " min remaining";
}
export function Storage({ data }) {
  if (!Number.isFinite(data?.physical_free))
    return <p role="status">Storage measurement unavailable.</p>;
  return (
    <dl className="metrics">
      {[
        ["Free disk space for PDFs and indexes", data.physical_free],
        ["Original PDFs", data.pdf_bytes],
        ["Active indexes", data.user_index_bytes],
        ["Reserved disk headroom", data.headroom_bytes],
        ["Index allowance after limits and reservations", data.available_index_bytes],
        ["Processing reservations", data.temporary_reserved_bytes],
      ].filter(([, n]) => Number.isFinite(n)).map(([label, n]) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{bytes(n)}</dd>
        </div>
      ))}
    </dl>
  );
}
