import { inflateSync } from "node:zlib";
import { test, expect } from "@playwright/test";
import { PDFDocument } from "pdf-lib";
import fs from "node:fs/promises";

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem("medibot_auth_token", "test");
    localStorage.setItem("medibot_chats_legacy", "sensitive legacy message");
  });
  await page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url()).pathname;
    const payload = {
      "/api/auth/me": {
        user: { id: "a", name: "Student", email: "a@example.org" },
      },
      "/api/models": [
        {
          provider: "groq",
          model_id: "test",
          display_name: "test",
          availability: "configured",
          pricing_status: "unknown",
        },
      ],
      "/api/health": { status: "ok" },
      "/api/collections": [],
      "/api/documents": {
        documents: [
          {
            id: "doc",
            filename: "Lecture.pdf",
            status: "completed",
            index_status: "completed",
            size_bytes: 1000,
            storage_bytes: 4000,
            index_size_bytes: 3000,
            created_at: 1,
            pages: 1,
            chunks: 1,
            embeddings: 1,
          },
        ],
        used_bytes: 4000,
        reserved_bytes: 0,
        limit_bytes: 1000000,
      },
      "/api/storage/summary": {
        pdf_bytes: 1000,
        user_index_bytes: 3000,
        available_index_bytes: 10000,
        physical_free: 10000000,
        headroom_bytes: 1000,
        temporary_reserved_bytes: 0,
      },
    };
    if (url.includes("/duplicate/"))
      return route.fulfill({ json: { document: null } });
    if (url in payload) return route.fulfill({ json: payload[url] });
    return route.fulfill({
      status: 404,
      json: { detail: "Unexpected API route" },
    });
  });
});
test("dashboard card text stays readable on hover in both themes", async ({ page }) => {
  for (const theme of ["light", "dark"]) {
    await page.addInitScript((value) => localStorage.setItem("medibot-theme", value), theme);
    await page.goto("/");
    for (const selector of [".practice-card", ".shortcut"]) {
      const card = page.locator(selector).first();
      await card.hover();
      const contrast = await card.evaluate((node) => {
        const rgb = (value) => getComputedStyle(value).color.match(/[\d.]+/g).slice(0, 3).map(Number);
        const channels = (value) => value.map((v) => {
          const x = v / 255;
          return x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4;
        });
        const luminance = (value) => {
          const [r, g, b] = channels(value);
          return 0.2126 * r + 0.7152 * g + 0.0722 * b;
        };
        const foreground = luminance(rgb(node.querySelector("strong")));
        const background = luminance(getComputedStyle(node).backgroundColor.match(/[\d.]+/g).slice(0, 3).map(Number));
        return (Math.max(foreground, background) + 0.05) / (Math.min(foreground, background) + 0.05);
      });
      expect(contrast).toBeGreaterThan(4.5);
    }
  }
});
test("sign-in waits for the challenge and sends its token", async ({ page }) => {
  await page.addInitScript(() => {
    window.turnstile = {
      render: (_node, options) => { window.completeChallenge = options.callback; return "test-widget"; },
      remove: () => {},
      reset: () => {},
    };
  });
  await page.route("**/api/auth/config", (route) => route.fulfill({ json: {
    google_client_id: "", turnstile_site_key: "public-test-key",
  } }));
  let submitted;
  await page.route("**/api/auth/login", (route) => {
    submitted = route.request().postDataJSON();
    return route.fulfill({ json: { token: "new-session", user: {
      id: "a", name: "Student", email: "a@example.org",
    } } });
  });
  await page.goto("/");
  await page.getByRole("link", { name: "Account settings" }).click();
  await page.getByRole("button", { name: "Sign out" }).click();
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  const form = page.locator(".auth-box form");
  await expect(page.locator(".turnstile-widget")).toBeAttached();
  await expect.poll(() => page.evaluate(() => typeof window.completeChallenge)).toBe("function");
  await expect(form.getByRole("button", { name: "Sign in" })).toBeDisabled();
  await page.evaluate(() => window.completeChallenge("verified-token"));
  await form.getByLabel("Email").fill("a@example.org");
  await form.locator('input[type="password"]').fill("example-password");
  await form.getByRole("button", { name: "Sign in" }).click();
  expect(submitted.captcha_token).toBe("verified-token");
});
test("library distinguishes a full disk from an unavailable measurement", async ({ page }) => {
  const summary = "**/api/storage/summary";
  await page.route(summary, (route) => route.fulfill({ json: { physical_free: 0 } }));
  await page.goto("/upload");
  const storage = page.getByRole("heading", { name: "Storage availability" }).locator("..");
  await expect(storage.getByText("0 B", { exact: true })).toBeVisible();
  await page.route(summary, (route) => route.fulfill({ status: 503 }));
  await page.reload();
  await expect(storage.getByRole("status")).toHaveText("Storage measurement unavailable.");
  await expect(storage.locator("dd")).toHaveCount(0);
});

test("chat context, manual exports and refresh privacy", async ({ page }) => {
  const requests = [];
  await page.route("**/api/ask/stream", (route) => {
    requests.push(route.request().postDataJSON());
    const lines = [
      {
        type: "sources",
        sources: [
          {
            doc_id: "d1",
            filename: "Lecture.pdf",
            page: 1,
            snippet: "Snapshot evidence",
          },
        ],
      },
      { type: "partial", text: "Study response" },
      { type: "done" },
    ];
    return route.fulfill({
      contentType: "application/x-ndjson",
      body: lines.map((x) => JSON.stringify(x)).join("\n") + "\n",
    });
  });
  await page.goto("/chat");
  const input = page.getByPlaceholder("Type your medical question...");
  await input.fill("Private study question");
  await input.press("Enter");
  await expect(page.getByRole("button", { name: "Export chat" })).toBeVisible();
  await input.fill("Explain further");
  await input.press("Enter");
  await expect.poll(() => requests.length).toBe(2);
  expect(requests[1].history.map((m) => m.content)).toEqual([
    "Private study question",
    "Study response",
  ]);
  const waiting = page.waitForEvent("download");
  await page.getByRole("button", { name: "Export chat as PDF" }).click();
  const download = await waiting;
  expect(download.suggestedFilename()).toBe("medibot-chat.pdf");
  const bytes = await fs.readFile(await download.path());
  expect(bytes.subarray(0, 5).toString()).toBe("%PDF-");
  const pdf = await PDFDocument.load(bytes);
  expect(pdf.getPageCount()).toBeGreaterThan(0);
  const streams = pdf.context
    .enumerateIndirectObjects()
    .map(([, obj]) => obj.getContents?.())
    .filter(Boolean)
    .flatMap((bytes) => {
      try {
        return [inflateSync(bytes).toString("latin1")];
      } catch {
        return [];
      }
    })
    .join("");
  for (const value of [
    "Private study question",
    "Study response",
    "Lecture.pdf",
    "Snapshot evidence",
    "groq",
    "test",
  ])
    expect(streams.toLowerCase()).toContain(Buffer.from(value).toString("hex"));
  expect(
    await page.evaluate(() => JSON.stringify([localStorage, sessionStorage])),
  ).not.toContain("Private study question");
  expect(
    await page.evaluate(() => localStorage.getItem("medibot_chats_legacy")),
  ).toBeNull();
  await page.reload();
  await expect(input).toBeVisible();
  await expect(page.getByRole("button", { name: "Export chat" })).toHaveCount(
    0,
  );
});
test("insufficient preflight blocks file transfer and starts with no selections", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  let uploads = 0;
  await page.route("**/api/upload/batch", (r) => {
    uploads++;
    return r.abort();
  });
  await page.route("**/api/storage/preflight", (r) =>
    r.fulfill({
      json: {
        fits: false,
        available_index_bytes: 1000,
        user_index_bytes: 3000,
        estimated_index_low: 2000,
        estimated_index_high: 3000,
        pdf_required: 15,
        temporary_bytes: 4000,
        shortfall: 2000,
      },
    }),
  );
  await page.goto("/upload");
  const sample = await PDFDocument.create();
  sample.addPage();
  await page.locator("input[type=file]").setInputFiles({
    name: "test.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.from(await sample.save()),
  });
  await expect(
    page.getByText("Free up storage to continue"),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Confirm upload" }),
  ).toBeDisabled();
  const box = page.getByRole("checkbox");
  await expect(box).not.toBeChecked();
  await box.check();
  await expect(
    page.getByRole("button", { name: "Review and delete selected indexes" }),
  ).toBeEnabled();
  let released = [];
  await page.route("**/api/storage/prepare-upload", (r) => {
    released = r.request().postDataJSON().remove_index_ids;
    return r.fulfill({
      json: {
        reservation_id: "reservation",
        expires_at: Date.now() / 1000 + 120,
        estimate: {
          fits: true,
          available_index_bytes: 12000,
          user_index_bytes: 0,
          estimated_index_low: 2000,
          estimated_index_high: 3000,
          pdf_required: 15,
          temporary_bytes: 4000,
        },
      },
    });
  });
  page.once("dialog", (d) => d.accept());
  await page
    .getByRole("button", { name: "Review and delete selected indexes" })
    .click();
  await expect(
    page.getByRole("button", { name: "Confirm upload" }),
  ).toBeEnabled();
  expect(released).toEqual(["doc"]);
  expect(uploads).toBe(0);
});

test("uses the chosen model and document subset and reveals the cited excerpt", async ({
  page,
}) => {
  await page.route("**/api/documents", (r) =>
    r.fulfill({
      json: {
        documents: ["first", "second"].map((id) => ({
          id,
          filename: id + ".pdf",
          index_status: "completed",
        })),
      },
    }),
  );
  await page.route("**/api/models", (r) =>
    r.fulfill({
      json: ["first", "second"].map((model_id) => ({
        provider: "groq",
        model_id,
        display_name: model_id,
        availability: "configured",
      })),
    }),
  );
  let sent;
  await page.route("**/api/ask/stream", (r) => {
    sent = r.request().postDataJSON();
    return r.fulfill({
      contentType: "application/x-ndjson",
      body:
        [
          {
            type: "sources",
            sources: [
              {
                doc_id: "c",
                page: 2,
                filename: "first.pdf",
                snippet: "An excerpt on page two.",
              },
            ],
          },
          { type: "partial", text: "**Grounded explanation**" },
          { type: "done", provider: "groq", model: "second" },
        ]
          .map((item) => JSON.stringify(item))
          .join("\n") + "\n",
    });
  });
  await page.goto("/chat");
  await expect(page.locator(".composer .model-send-controls").getByLabel("Study model")).toBeVisible();
  await page.getByText("Retrieval settings").click();
  await expect(page.getByRole("combobox", { name: "Retrieval" })).toBeVisible();
  await expect(page.getByText("Fallback model")).toHaveCount(0);
  await expect(page.getByText("Study approach")).toHaveCount(0);
  await page.locator(".source-picker summary").click();
  await page.getByLabel("second.pdf").uncheck();
  await page.getByLabel("Study model").selectOption("groq/second");
  await page.getByLabel("Study question").fill("Explain this page");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await page.getByText("[1] first.pdf · p. 2", { exact: true }).click();
  await expect(page.getByText("An excerpt on page two.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Open cited page" })).toBeVisible();
  await expect(page.locator(".prose strong")).toHaveText(
    "Grounded explanation",
  );
  expect(sent.document_ids).toEqual(["first"]);
  expect(sent.model).toBe("second");
  expect(sent).not.toHaveProperty("fallback_model");
  expect(sent).not.toHaveProperty("study_style");
});
test("study tools shows planned features without a live generator", async ({ page }) => {
  let requests = 0;
  await page.route("**/api/study", (route) => { requests++; return route.abort(); });
  await page.goto("/study");
  await expect(page.getByRole("heading", { name: "Study tools are taking shape." })).toBeVisible();
  await expect(page.locator(".study-preview-card")).toHaveCount(3);
  await expect(page.getByRole("link", { name: "Study in chat" })).toHaveAttribute("href", "/chat");
  await expect(page.getByRole("button", { name: "Generate" })).toHaveCount(0);
  expect(requests).toBe(0);
});

test("upload selection responds to drag and shows the real file size", async ({ page }) => {
  await page.route("**/api/storage/preflight", (route) => route.fulfill({ json: {
    fits: true, available_index_bytes: 1000000, estimated_index_low: 1000,
    estimated_index_high: 2000, pdf_required: 100, temporary_bytes: 3000,
  } }));
  await page.goto("/upload");
  const zone = page.locator(".dropzone");
  await zone.dispatchEvent("dragenter", { dataTransfer: await page.evaluateHandle(() => new DataTransfer()) });
  await expect(zone).toHaveClass(/is-dragging/);
  await zone.dispatchEvent("dragleave", { relatedTarget: null });
  await expect(zone).not.toHaveClass(/is-dragging/);
  const pdf = await PDFDocument.create();
  pdf.addPage();
  const buffer = Buffer.from(await pdf.save());
  await page.locator("input[type=file]").setInputFiles({ name: "Lecture.pdf", mimeType: "application/pdf", buffer });
  await expect(page.locator(".upload-file")).toContainText("Lecture.pdf");
  await expect(page.locator(".upload-file small")).toContainText("pages");
  await expect(page.getByRole("heading", { name: "Ready to upload" })).toBeVisible();
  await expect(page.getByText("Enough space to upload")).toBeVisible();
  await expect(page.getByRole("button", { name: "Confirm upload" })).toBeEnabled();
  await page.getByRole("button", { name: "Change PDFs" }).click();
  await expect(page.getByRole("heading", { name: "Ready to upload" })).toHaveCount(0);
});

test("retains an expired PDF and recovers the indexing job after refresh", async ({
  page,
}) => {
  let status = "expired";
  const doc = () => ({
    id: "doc",
    filename: "Retained.pdf",
    index_status: status,
    status,
    job_id: "job",
    size_bytes: 1024,
    index_size_bytes: 0,
    created_at: 1,
    index_expires_at: 2,
  });
  await page.route("**/api/documents", (r) =>
    r.fulfill({ json: { documents: [doc()] } }),
  );
  await page.route("**/api/documents/doc/reindex", (r) => {
    status = "processing";
    return r.fulfill({ json: { job_id: "job" } });
  });
  await page.route("**/api/upload/status/job", (r) =>
    r.fulfill({
      json: status === "error" ? {
        stage: "error", detail: "Native text extraction could not recover readable text from pages 2, 3.",
      } : {
        stage: "embedding",
        detail: "Embedding 2 / 4 chunks",
        progress: 54,
      },
    }),
  );
  await page.goto("/upload");
  await expect(
    page.getByText("Your original PDF is available for re-indexing."),
  ).toBeVisible();
  await page.getByRole("button", { name: "Re-index PDF" }).click();
  await expect(page.getByRole("progressbar")).toHaveAttribute("value", "54");
  await page.reload();
  await expect(page.getByText("Embedding 2 / 4 chunks 54%")).toBeVisible();
  status = "error";
  await page.reload();
  await expect(page.getByText(/could not recover readable text from pages 2, 3/)).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Re-index PDF" }),
  ).toBeVisible();
  status = "completed";
  await page.route("**/api/documents", (route) => route.fulfill({
    json: { documents: [{ ...doc(), index_expires_at: Date.now() / 1000 + 3600, skipped_pages: [45],
      extraction_summary: { total_pages: 45, native_pages: 2, ocr_attempted_pages: 43, ocr_recovered_pages: 42,
        blank_pages: [], skipped: [45], low_confidence_pages: [12], warnings: [{page: 12, warnings: ["Uncertain numerical text"]}] }
    }] },
  }));
  await page.reload();
  await page.getByText("Skipped pages (1)", {exact: true}).click();
  await expect(page.getByRole("status").filter({ hasText: /45.*No usable text/ })).toBeVisible();
  await page.getByText("Page extraction report", {exact: true}).click();
  await expect(page.getByText(/42 OCR recovered/)).toBeVisible();
  await expect(page.getByText("Verify low-confidence pages: 12")).toBeVisible();
  await expect(page.getByRole("link", { name: /Study this PDF/ })).toBeVisible();
});


test("server validates PDFs that the browser cannot count", async ({ page }) => {
  let metadata;
  await page.route("**/api/storage/preflight", (route) => {
    metadata = route.request().postDataJSON().files[0];
    return route.fulfill({ json: { fits: true, available_index_bytes: 1000000,
      estimated_index_low: 1000, estimated_index_high: 2000, temporary_bytes: 4000,
      pdf_required: 100, shortfall: 0 } });
  });
  await page.route("**/api/storage/prepare-upload", (route) => route.fulfill({
    json: { reservation_id: "test", expires_at: Date.now() / 1000 + 120 } }));
  await page.route("**/api/upload/batch", (route) => route.fulfill({
    status: 400, json: { detail: "Invalid or unreadable PDF" } }));
  await page.goto("/upload");
  await page.locator("input[type=file]").setInputFiles({ name: "Different lecture.PDF",
    mimeType: "application/octet-stream", buffer: Buffer.from("%PDF-1.7\ninvalid") });
  await expect(page.getByRole("button", { name: "Confirm upload" })).toBeEnabled();
  expect(metadata.filename).toBe("Different lecture.PDF");
  expect(metadata.pages).toBeUndefined();
  await page.getByRole("button", { name: "Confirm upload" }).click();
  await expect(page.getByText("Invalid or unreadable PDF", { exact: true }).first()).toBeVisible();
});
