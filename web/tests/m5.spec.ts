import { test, expect, type BrowserContext } from "@playwright/test";
import type { Draft, Workspace } from "../src/api/client";

const config = { url: "https://test.supabase.co", key: "sb_publishable_test" };
const EXTRACTED =
  "High training accuracy can reflect overfitting. Evaluate generalization on independent labeled examples that the model has never seen.";

async function mockM5(context: BrowserContext) {
  const now = Math.floor(Date.now() / 1000);
  const token = [
    { alg: "ES256" },
    { exp: now + 3600, iat: now, sub: "test" },
    "stub",
  ]
    .map((x) => Buffer.from(JSON.stringify(x)).toString("base64url"))
    .join(".");
  await context.addInitScript(
    ({ token, now }) => {
      if (localStorage.getItem("m5-fixture")) return;
      localStorage.setItem("m5-fixture", "1");
      localStorage.setItem(
        "sb-test-auth-token",
        JSON.stringify({
          user: { id: "test", email: "learner@example.test" },
          expires_at: now + 3600,
          expires_in: 3600,
          token_type: "bearer",
          access_token: token,
          refresh_token: "stub",
        }),
      );
    },
    { token, now },
  );

  const nowIso = new Date().toISOString();
  const session: Draft = {
    id: "s5",
    title: "PDF notes",
    mode: "simulated",
    revision: 1,
    updated_at: nowIso,
    step: "draft",
    topic: null,
    concept_id: null,
    voice_consent_granted: false,
    actions: ["resume", "delete"],
  };
  let source: Workspace["source"] = null;
  let passages: Workspace["passages"] = [];
  let pollCalls = 0;

  await context.route("https://test.supabase.co/**", (r) =>
    r.fulfill({ status: 204 }),
  );
  await context.route("**/api/v1/**", (r) => {
    const req = r.request();
    const { pathname } = new URL(req.url());
    if (pathname.endsWith("/config")) return r.fulfill({ json: config });
    if (pathname.endsWith("/access"))
      return r.fulfill({
        json: {
          live: true,
          operator: false,
          live_practice: true,
          prism_ready: true,
          voice_tts_ready: true,
          voice_stt_ready: true,
          document_ready: true,
        },
      });
    if (pathname.endsWith("/profile"))
      return r.fulfill({
        json: {
          mode: "simulated",
          entries: [],
          targets: [],
          tasks: [],
          recommended_task: null,
          english_retries: [],
          open_questions: [],
        },
      });
    if (pathname.endsWith("/sessions") && req.method() === "GET")
      return r.fulfill({ json: [session] });
    if (pathname.endsWith("/sessions/s5") && req.method() === "GET")
      return r.fulfill({ json: session });
    if (pathname.endsWith("/workspace"))
      return r.fulfill({
        json: {
          session,
          source,
          passages,
          attempt: null,
          attempts: [],
          tasks: [],
          profile_entries: [],
          allowed_actions: ["delete"],
        },
      });
    if (pathname.endsWith("/sources/upload")) {
      source = {
        id: "src5",
        session_id: "s5",
        mode: "simulated",
        source_type: "pdf",
        label: "partial-notes.pdf",
        raw_text: "",
        state: "pending",
        blocks: [],
        partial: false,
        created_at: nowIso,
      };
      session.revision++;
      return r.fulfill({ json: source });
    }
    if (pathname.endsWith("/poll")) {
      pollCalls++;
      source = {
        ...source!,
        state: "partial",
        partial: true,
        page_count: 2,
        last_error:
          "Page 2 could not be read. Review Page 1 or paste missing text.",
        raw_text: EXTRACTED,
        blocks: [
          {
            ref_code: "doc-p1-b1",
            page_num: 1,
            block_id: "b1",
            location: "PDF · Page 1 · Block 1",
            text: EXTRACTED,
          },
        ],
      };
      session.revision++;
      return r.fulfill({ json: source });
    }
    if (pathname.endsWith("/verify")) {
      const body = req.postDataJSON();
      const p = {
        id: "p5",
        source_id: "src5",
        concept_id: "c5",
        ref_code: body.block_ref || "paste-v1-b1",
        source_label: "partial-notes.pdf",
        location: body.block_ref
          ? "PDF · Page 1 · Block 1"
          : "Paste · Verified text",
        version: 1,
        text: body.selected_text,
        created_at: nowIso,
      };
      passages = [p];
      session.step = "verified";
      session.topic = body.topic;
      session.concept_id = "c5";
      session.revision++;
      return r.fulfill({
        json: {
          concept_id: "c5",
          topic: body.topic,
          passage: p,
          session_revision: session.revision,
        },
      });
    }
    return r.fulfill({ status: 404 });
  });
  return { getPolls: () => pollCalls };
}

test("M5 PDF upload, poll, partial block review, paste warning, and deletion scope at 390px", async ({
  context,
  page,
}) => {
  await mockM5(context);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/?mode=simulated&session=s5");

  await page.getByRole("button", { name: "Upload PDF" }).click();
  await expect(page.getByText(/8 days separately/)).toBeVisible();
  await page.locator('input[type="file"]').setInputFiles({
    name: "partial-notes.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.from("%PDF-1.4\n" + "x".repeat(120)),
  });
  await page.getByRole("button", { name: "Extract text" }).click();

  await expect(page.getByText("Extracting study notes…")).toBeVisible();
  await page.getByRole("button", { name: "Check status" }).click();

  await expect(page.getByText(/Page 2 could not be read/)).toBeVisible();
  await expect(page.getByText("doc-p1-b1")).toBeVisible();

  // Editing text drops the page block citation warning clearly
  await page
    .getByLabel("Exact passage to freeze")
    .fill("High training accuracy reflects overfitting.");
  await expect(
    page.getByText(/saved as a pasted reference instead of an unverified page/),
  ).toBeVisible();

  // Re-select block to verify exact extracted passage
  await page.getByRole("button", { name: /doc-p1-b1/ }).click();
  await page.getByLabel("Topic", { exact: true }).fill("Model evaluation");
  await page.getByRole("button", { name: "Verify passage" }).click();
  await expect(page.getByText("3. Ready for MindCourt")).toBeVisible();

  // Deletion dialog clearly describes scope and 8-day provider retention
  await page.getByRole("button", { name: "Delete session" }).click();
  await expect(page.getByRole("dialog")).toContainText("Delete session?");
  await expect(page.getByRole("dialog")).toContainText("8 days");
  await expect(page.getByRole("dialog")).toContainText(
    "shared Sarvam credit ledger",
  );
  await page.keyboard.press("Escape");

  expect(
    await page.evaluate(() => document.documentElement.scrollWidth),
  ).toBeLessThanOrEqual(390);
});
