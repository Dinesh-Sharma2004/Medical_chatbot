import { chromium } from "@playwright/test";
import { randomUUID } from "node:crypto";
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import path from "node:path";

const base = process.env.MEDIBOT_LIVE_URL || "http://localhost:8080";
const output = process.env.MEDIBOT_SCREENSHOTS;
if (output) await fs.mkdir(output, { recursive: true });
const browser = await chromium.launch({
  executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE,
});
try {
  const page = await browser.newPage({
    viewport: { width: 1440, height: 950 },
    reducedMotion: "reduce",
    colorScheme: "light",
  });
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const snap = async (name) => {
    if (output)
      await page.screenshot({
        path: path.join(output, name + ".png"),
        fullPage: true,
      });
  };
  await page.goto(base);
  await page.getByRole("heading", { name: "Your study desk" }).waitFor();
  await snap("welcome-desktop");
  await page.getByLabel("Reveal flashcard answer").click();
  await page.getByText("The left ventricle.").waitFor();
  await page.getByLabel("Next practice card").click();
  await page.getByText("Neuroanatomy", { exact: true }).waitFor();
  await page.getByLabel("Switch theme").click();
  assert(
    await page.locator("html").evaluate((e) => e.classList.contains("dark")),
  );
  await snap("welcome-dark");
  await page.getByLabel("Switch theme").click();
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("button", { name: "Create account" }).click();
  const email = randomUUID() + "@example.invalid",
    password = randomUUID();
  await dialog.getByLabel("Name", { exact: true }).fill("Desk Review");
  await dialog.getByLabel("Email").fill(email);
  await dialog.getByLabel("Password", { exact: true }).fill(password);
  await dialog
    .locator("form")
    .getByRole("button", { name: "Create account" })
    .click();
  await page.getByRole("heading", { name: "Welcome back, Desk." }).waitFor();
  for (const width of [1440, 1280, 1024, 768, 390, 360]) {
    await page.setViewportSize({ width, height: width < 800 ? 844 : 950 });
    const nav = page.getByRole("navigation", {
      name: width <= 850 ? "Mobile navigation" : "Workspace navigation",
    });
    for (const [section, heading, slug] of [
      ["Dashboard", "Welcome back, Desk.", "dashboard"],
      ["My library", "My library", "library"],
      ["Study chat", "Study chat", "chat"],
      ["Study tools", "Study tools are taking shape.", "tools"],
      ["Settings", "Settings", "settings"],
    ]) {
      await nav.getByRole("link", { name: section, exact: true }).click();
      await page.getByRole("heading", { name: heading, exact: true }).waitFor();
      if (slug === "library")
        await page
          .getByText("Your library is ready for its first PDF.")
          .waitFor();
      if (slug === "dashboard")
        await page.getByRole("heading", { name: "Recent documents" }).waitFor();
      assert(
        await page.evaluate(
          () => document.documentElement.scrollWidth <= innerWidth,
        ),
        slug + " overflows at " + width,
      );
      if (width <= 850)
        assert(
          await page.evaluate(() => {
            const a = document
              .querySelector(".surface")
              .getBoundingClientRect();
            const b = document
              .querySelector(".mobile-nav")
              .getBoundingClientRect();
            return a.bottom <= b.top + 1 && b.bottom <= innerHeight + 1;
          }),
          "Navigation overlaps " + slug,
        );
      if (width === 1440 || width === 390) await snap(slug + "-" + width);
    }
  }
  await page.getByRole("button", { name: "Sign out" }).click();
  await page.getByRole("heading", { name: "Your study desk" }).waitFor();
  await snap("welcome-mobile");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await dialog.getByLabel("Email").fill(email);
  await dialog.getByLabel("Password", { exact: true }).fill(password);
  await dialog.locator("form").getByRole("button", { name: "Sign in" }).click();
  await page.getByRole("heading", { name: "Welcome back, Desk." }).waitFor();
  assert.deepEqual(errors, []);
  console.log(
    "Verified real registration, login, theme, flashcards and all five routes at six viewport widths.",
  );
} finally {
  await browser.close();
}
