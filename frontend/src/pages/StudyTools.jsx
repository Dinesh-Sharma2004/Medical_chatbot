import React from "react";
import { ArrowRight, Layers, ListChecks, NotebookPen, Sparkles } from "lucide-react";
import { Link } from "react-router-dom";

const planned = [
  {
    title: "Flashcards",
    description: "Turn key ideas from your PDFs into quick recall practice.",
    icon: Layers,
    color: "butter",
  },
  {
    title: "Practice quizzes",
    description: "Check your understanding with questions grounded in your notes.",
    icon: ListChecks,
    color: "mint",
  },
  {
    title: "Revision notes",
    description: "Pull the essentials together before your next study session.",
    icon: NotebookPen,
    color: "lilac",
  },
];

export default function StudyTools() {
  return (
    <section className="study-preview-page">
      <div className="study-preview-hero">
        <span className="study-preview-kicker"><Sparkles size={16} /> Coming soon</span>
        <h1>Study tools are taking shape.</h1>
        <p>More ways to practice with your lecture PDFs are planned.</p>
        <Link className="study-preview-link" to="/chat">
          Study in chat <ArrowRight size={16} />
        </Link>
        <div className="study-preview-decoration" aria-hidden="true">
          <span><Layers size={27} /></span>
          <span><ListChecks size={27} /></span>
          <span><NotebookPen size={27} /></span>
        </div>
      </div>
      <div className="study-preview-grid">
        {planned.map(({ title, description, icon: Icon, color }) => (
          <article className="study-preview-card" key={title}>
            <span className={"tile " + color}><Icon size={23} /></span>
            <h2>{title}</h2>
            <p>{description}</p>
          </article>
        ))}
      </div>
    </section>
  );
}
