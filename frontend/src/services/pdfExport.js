import MarkdownIt from "markdown-it";
import katex from "katex";
import "katex/dist/katex.min.css";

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

export async function exportChat(chat) {
  if (!chat?.messages?.length) throw new Error("No messages to export");
  const { PDFDocument, StandardFonts, rgb } = await import("pdf-lib");
  const pdf = await PDFDocument.create();
  const regular = await pdf.embedFont(StandardFonts.Helvetica);
  const bold = await pdf.embedFont(StandardFonts.HelveticaBold);
  const title = chat.title || "Study conversation";
  pdf.setTitle(title);
  pdf.setCreator("Medibot");
  const width = 595,
    height = 842,
    margin = 46,
    available = width - margin * 2;
  let page, y;
  const canvas = document.createElement("canvas");
  const ctx = canvas.getContext("2d");
  function nextPage() {
    page = pdf.addPage([width, height]);
    y = height - margin;
    page.drawText("MEDIBOT   /   STUDY CHAT", {
      x: margin,
      y,
      size: 9,
      font: bold,
      color: rgb(0.13, 0.35, 0.28),
    });
    page.drawText(String(pdf.getPageCount()), {
      x: width - margin - 10,
      y: 26,
      size: 9,
      font: regular,
    });
    y -= 30;
  }
  async function paragraph(value, size = 11, heading = false) {
    const font = heading ? bold : regular;
    const family = (heading ? "bold " : "") + size + "px sans-serif";
    for (const source of String(value).replace(/\r\n?/g, "\n").split("\n")) {
      const clean = source
        .replace(/[\x00-\x08\x0b-\x1f]/g, "")
        .replace(/\t/g, "    ");
      let bitmap = false;
      try {
        font.encodeText(clean);
      } catch {
        bitmap = true;
      }
      ctx.font = family;
      const measure = (text) =>
        bitmap
          ? ctx.measureText(text).width
          : font.widthOfTextAtSize(text, size);
      async function draw(line) {
        if (y < margin + size) nextPage();
        if (!bitmap) page.drawText(line, { x: margin, y, size, font });
        else if (line) {
          const scale = 3;
          const w = Math.max(1, Math.ceil(measure(line)) + 2),
            h = Math.ceil(size * 1.65);
          canvas.width = w * scale;
          canvas.height = h * scale;
          ctx.scale(scale, scale);
          ctx.font = family;
          ctx.fillText(line, 0, size * 1.12);
          const image = await pdf.embedPng(canvas.toDataURL("image/png"));
          page.drawImage(image, {
            x: margin,
            y: y - h + size * 1.12,
            width: w,
            height: h,
          });
        }
        y -= size * 1.5;
      }
      let line = "";
      for (const word of clean.split(/\s+/)) {
        const combined = line ? line + " " + word : word;
        if (measure(combined) <= available) {
          line = combined;
          continue;
        }
        if (line) await draw(line);
        line = "";
        for (const ch of word) {
          if (line && measure(line + ch) > available) {
            await draw(line);
            line = "";
          }
          line += ch;
        }
      }
      await draw(line);
    }
    y -= 4;
  }
  nextPage();
  await paragraph(title, 18, true);
  for (const m of chat.messages.filter((m) => m.content)) {
    if (y < margin + 65) nextPage();
    await paragraph(m.role === "user" ? "You" : "Medibot", 13, true);
    const metadata = [
      m.timestamp && new Date(m.timestamp).toLocaleString(),
      m.provider,
      m.model,
    ].filter(Boolean);
    if (metadata.length) await paragraph(metadata.join(" · "), 9);
    await paragraph(m.content);
    if (m.sources?.length) {
      await paragraph("Sources", 10, true);
      for (const s of m.sources) {
        await paragraph(
          s.filename + ", p. " + (s.pageLabel || s.page),
          10,
          true,
        );
        if (s.snippet) await paragraph(s.snippet, 10);
      }
    }
    y -= 8;
  }
  const url = URL.createObjectURL(
    new Blob([await pdf.save()], { type: "application/pdf" }),
  );
  try {
    const link = document.createElement("a");
    link.href = url;
    link.download = "medibot-chat.pdf";
    link.click();
  } finally {
    setTimeout(() => URL.revokeObjectURL(url), 60000);
  }
}
