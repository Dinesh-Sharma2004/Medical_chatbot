import MarkdownIt from "markdown-it";
import katex from "katex";
import "katex/dist/katex.min.css";

export function markdownTranscript(chat) {
  return [
    "# " + chat.title,
    ...chat.messages
      .filter((m) => m.content)
      .map((m) => {
        const by = m.role === "user" ? "You" : "Medibot";
        const model = [m.provider || chat.provider, m.model || chat.model]
          .filter(Boolean)
          .join(" / ");
        const sources = (m.sources || []).map(
          (s) =>
            "- " +
            s.filename +
            ", p. " +
            (s.pageLabel || s.page) +
            (s.snippet ? "\n  > " + s.snippet : ""),
        );
        return [
          "## " + by,
          [m.timestamp && new Date(m.timestamp).toISOString(), model]
            .filter(Boolean)
            .join(" · "),
          m.content,
          sources.length && "### Sources\n" + sources.join("\n"),
        ]
          .filter(Boolean)
          .join("\n\n");
      }),
  ].join("\n\n");
}

export function renderStudyText(root, text) {
  const parser = new MarkdownIt({ html: false, linkify: false });
  parser.disable("image");
  root.innerHTML = parser.render(text);
  const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const nodes = [];
  while (walk.nextNode()) nodes.push(walk.currentNode);
  for (const node of nodes) {
    if (node.parentElement.closest("code,pre")) continue;
    const parts = node.textContent.split(/(\$\$[\s\S]+?\$\$|\$[^$\n]+?\$)/g);
    if (parts.length === 1) continue;
    const frag = document.createDocumentFragment();
    parts.forEach((part, i) => {
      if (i % 2 === 0) frag.append(part);
      else {
        const span = document.createElement("span");
        const displayMode = part.startsWith("$$");
        katex.render(
          part.slice(displayMode ? 2 : 1, displayMode ? -2 : -1),
          span,
          { displayMode, throwOnError: false, trust: false },
        );
        frag.append(span);
      }
    });
    node.replaceWith(frag);
  }
}

export async function exportChat(chat, format) {
  if (!chat?.messages?.length) throw new Error("No messages to export");
  const md = markdownTranscript(chat);
  if (format === "pdf") {
    const root = document.createElement("article");
    renderStudyText(root, md);
    root.id = "chat-print";
    const style = document.createElement("style");
    style.textContent =
      "@media screen{#chat-print{display:none}} @media print{body>*:not(#chat-print){display:none!important}#chat-print{display:block;color:black;background:white;font:11pt Georgia}#chat-print h2{margin:1em 0;font-weight:bold}#chat-print pre{white-space:pre-wrap}#chat-print td,#chat-print th{padding:4px;border:1px solid #aaa}#chat-print p{margin:0.5em 0}}";
    document.head.append(style);
    document.body.append(root);
    try {
      await document.fonts.ready;
      window.print();
    } finally {
      root.remove();
      style.remove();
    }
    return;
  }
  const json = format === "json";
  const url = URL.createObjectURL(
    new Blob([json ? JSON.stringify(chat, null, 2) : md], {
      type: json ? "application/json" : "text/markdown;charset=utf-8",
    }),
  );
  try {
    const link = document.createElement("a");
    link.href = url;
    link.download = "medibot-chat." + format;
    link.click();
  } finally {
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
}
