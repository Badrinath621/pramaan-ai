import { test, expect, type BrowserContext } from "@playwright/test";
import type { Draft, Workspace } from "../src/api/client";

const config = { url: "https://test.supabase.co", key: "sb_publishable_test" };
const PASSAGE =
  "High training accuracy can reflect overfitting. Evaluate generalization on independent labeled examples that the model has never seen.";

async function mockM1(context: BrowserContext, failFirstConfirm = false) {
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
      if (localStorage.getItem("m1-fixture")) return;
      localStorage.setItem("m1-fixture", "1");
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
    id: "s1",
    title: "Overfitting check",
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
  let attempt: Workspace["attempt"] = null;
  let confirmCalls = 0;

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
          prism_ready: false,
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
    if (pathname.endsWith("/sessions/s1") && req.method() === "GET")
      return r.fulfill({ json: session });
    if (pathname.endsWith("/workspace"))
      return r.fulfill({
        json: {
          session,
          source,
          passages,
          attempt,
          attempts: attempt ? [attempt] : [],
          tasks: [],
          profile_entries: [],
          allowed_actions: ["delete"],
        },
      });
    if (pathname.endsWith("/sources") && req.method() === "POST") {
      const body = req.postDataJSON();
      source = {
        id: "src1",
        session_id: "s1",
        mode: "simulated",
        source_type: "paste",
        label: body.label,
        raw_text: body.text,
        state: "ready",
        blocks: [],
        partial: false,
        created_at: nowIso,
      };
      session.revision++;
      return r.fulfill({ json: source });
    }
    if (pathname.endsWith("/verify") && req.method() === "POST") {
      const body = req.postDataJSON();
      const passage = {
        id: "p1",
        source_id: "src1",
        concept_id: "c1",
        ref_code: "paste-v1-b1",
        source_label: "Pasted notes",
        location: body.location,
        version: 1,
        text: body.selected_text,
        created_at: nowIso,
      };
      passages = [passage];
      if (source) source.state = "verified";
      session.topic = body.topic;
      session.concept_id = "c1";
      session.step = "verified";
      session.revision++;
      return r.fulfill({
        json: {
          concept_id: "c1",
          topic: body.topic,
          passage,
          session_revision: session.revision,
        },
      });
    }
    if (pathname.endsWith("/attempts") && req.method() === "POST") {
      attempt = {
        id: "a1",
        session_id: "s1",
        mode: "simulated",
        module: "mindcourt",
        attempt_kind: "defense",
        attempt_order: 1,
        hints_used: false,
        prior_answer_shown: false,
        concept_id: "c1",
        passage_version_id: "p1",
        skill_id: "unseen-data",
        target_dimension: "application",
        state: "awaiting_answer",
        last_error: null,
        revision: 1,
        turn: {
          id: "t1",
          turn_order: 1,
          role: "prosecutor",
          question:
            "A model hits 99% training accuracy. How would you check generalization?",
          confirmed_text: null,
          answer_revision: 0,
          confirmed_at: null,
          generation: 1,
        },
        verdict: null,
        objections: [],
        turns: [
          {
            id: "t1",
            turn_order: 1,
            role: "prosecutor",
            question:
              "A model hits 99% training accuracy. How would you check generalization?",
            confirmed_text: null,
            answer_revision: 0,
            confirmed_at: null,
            generation: 1,
          },
        ],
        updated_at: nowIso,
      };
      session.step = "answering";
      session.revision++;
      return r.fulfill({ json: attempt });
    }
    if (pathname.endsWith("/confirm") && req.method() === "POST") {
      confirmCalls++;
      const body = req.postDataJSON();
      if (failFirstConfirm && confirmCalls === 1) {
        attempt = {
          ...attempt!,
          state: "assessment_failed",
          last_error:
            "Simulated network error. Your confirmed answer is saved.",
          revision: 2,
          turn: {
            ...attempt!.turn!,
            confirmed_text: body.text,
            answer_revision: 1,
            confirmed_at: nowIso,
          },
          turns: [
            {
              ...attempt!.turn!,
              confirmed_text: body.text,
              answer_revision: 1,
              confirmed_at: nowIso,
            },
          ],
          verdict: null,
        };
        session.step = "assessment_failed";
        session.revision++;
        return r.fulfill({ json: attempt });
      }
      attempt = {
        ...attempt!,
        state: "provisional_review",
        last_error: null,
        revision: 2,
        turn: {
          ...attempt!.turn!,
          confirmed_text: body.text,
          answer_revision: 1,
          confirmed_at: nowIso,
        },
        turns: [
          {
            ...attempt!.turn!,
            confirmed_text: body.text,
            answer_revision: 1,
            confirmed_at: nowIso,
          },
        ],
        verdict: {
          id: "v1",
          turn_id: "t1",
          answer_revision: 1,
          verdict_revision: 1,
          rubric_version: "m1-v1",
          attempt_kind: "defense",
          is_english_retry: false,
          dimension: "application",
          rating: 0,
          status: "supported",
          review_state: "provisional",
          learner_words: body.text,
          answer_excerpt: "training accuracy again",
          passage_version_id: "p1",
          passage_ref: "paste-v1-b1",
          passage_location: "Paste · Block 1",
          passage_excerpt: PASSAGE,
          reason:
            "Rechecking training accuracy cannot detect overfitting on unseen examples.",
          input_revisions: { "1": 1 },
          dimensions: [],
          supported_points: [],
          prism_status: "disabled",
          needs_review: false,
          skill_id: "unseen-data",
          created_at: nowIso,
        },
      };
      session.step = "review";
      session.revision++;
      return r.fulfill({ json: attempt });
    }
    if (pathname.endsWith("/retry") && req.method() === "POST") {
      const confirmed = attempt!.turn!.confirmed_text!;
      attempt = {
        ...attempt!,
        state: "provisional_review",
        last_error: null,
        revision: 3,
        verdict: {
          id: "v1",
          turn_id: "t1",
          answer_revision: 1,
          verdict_revision: 1,
          rubric_version: "m1-v1",
          attempt_kind: "defense",
          is_english_retry: false,
          dimension: "application",
          rating: 0,
          status: "supported",
          review_state: "provisional",
          learner_words: confirmed,
          answer_excerpt: "training accuracy again",
          passage_version_id: "p1",
          passage_ref: "paste-v1-b1",
          passage_location: "Paste · Block 1",
          passage_excerpt: PASSAGE,
          reason: "Recovered verdict using saved confirmed answer.",
          input_revisions: { "1": 1 },
          dimensions: [],
          supported_points: [],
          prism_status: "disabled",
          needs_review: false,
          skill_id: "unseen-data",
          created_at: nowIso,
        },
      };
      session.step = "review";
      session.revision++;
      return r.fulfill({ json: attempt });
    }
    return r.fulfill({ status: 404 });
  });
}

test("M1 paste, verify, answer, provisional verdict, evidence dialog and mobile layout", async ({
  context,
  page,
}) => {
  await mockM1(context, false);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await page.getByText("Overfitting check").click();

  await page.getByLabel("Study material").fill(PASSAGE);
  await page.getByRole("button", { name: "Save notes" }).click();

  await expect(
    page.getByRole("heading", { name: "2. Verify passage and topic" }),
  ).toBeVisible();
  await page.getByLabel("Topic", { exact: true }).fill("Model evaluation");
  await page.getByRole("button", { name: "Verify passage" }).click();

  await page.getByRole("button", { name: "Start MindCourt" }).click();
  await expect(page.getByText("99% training accuracy")).toBeVisible();
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth),
  ).toBeLessThanOrEqual(390);

  await page
    .getByLabel(/Your answer/)
    .fill("I will check training accuracy again.");
  await page.getByRole("button", { name: "Confirm answer" }).click();

  await expect(page.getByText("Provisional verdict")).toBeVisible();
  await expect(page.getByText("0 / 2 · Needs practice")).toBeVisible();
  await page
    .getByRole("button", { name: "Open exact verified passage" })
    .click();
  await expect(page.getByRole("dialog")).toContainText("paste-v1-b1");
  await expect(page.getByRole("dialog")).toContainText(PASSAGE);
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
});

test("M1 failed assessment preserves confirmed answer and retries cleanly", async ({
  context,
  page,
}) => {
  await mockM1(context, true);
  await page.goto("/");
  await page.getByText("Overfitting check").click();
  await page.getByLabel("Study material").fill(PASSAGE);
  await page.getByRole("button", { name: "Save notes" }).click();
  await expect(
    page.getByRole("heading", { name: "2. Verify passage and topic" }),
  ).toBeVisible();
  await page.getByLabel("Topic", { exact: true }).fill("Model evaluation");
  await page.getByRole("button", { name: "Verify passage" }).click();
  await page.getByRole("button", { name: "Start MindCourt" }).click();
  await page
    .getByLabel(/Your answer/)
    .fill("I will check training accuracy again.");
  await page.getByRole("button", { name: "Confirm answer" }).click();

  await expect(page.getByText("Judge needs a retry")).toBeVisible();
  await expect(
    page.getByText("I will check training accuracy again."),
  ).toBeVisible();
  await page.getByRole("button", { name: "Retry assessment" }).click();
  await expect(page.getByText("Provisional verdict")).toBeVisible();
  await expect(
    page.getByText("Recovered verdict using saved confirmed answer."),
  ).toBeVisible();
});
