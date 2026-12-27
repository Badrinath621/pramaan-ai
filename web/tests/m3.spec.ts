import { test, expect, type BrowserContext } from "@playwright/test";
import type { Draft, ProfileSummary, Workspace } from "../src/api/client";

const config = { url: "https://test.supabase.co", key: "sb_publishable_test" };
const PASSAGE =
  "High training accuracy can reflect overfitting. Evaluate generalization on independent labeled examples that the model has never seen.";

async function mockM3(context: BrowserContext) {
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
      if (localStorage.getItem("m3-fixture")) return;
      localStorage.setItem("m3-fixture", "1");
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
    id: "s3",
    title: "Model evaluation",
    mode: "simulated",
    revision: 5,
    updated_at: nowIso,
    step: "accepted",
    topic: "Model evaluation",
    concept_id: "c1",
    target_role: null,
    voice_consent_granted: false,
    actions: ["resume", "delete"],
  };
  const passage = {
    id: "p1",
    source_id: "src1",
    concept_id: "c1",
    ref_code: "paste-v1-b1",
    source_label: "Notes",
    location: "Paste · Block 1",
    version: 1,
    text: PASSAGE,
    created_at: nowIso,
  };
  const baseEntry = {
    id: "pe1",
    concept_id: "c1",
    topic: "Model evaluation",
    session_id: "s3",
    attempt_id: "a1",
    verdict_id: "v1",
    attempt_order: 1,
    attempt_kind: "defense" as const,
    module: "mindcourt" as const,
    scenario: "MindCourt overfitting",
    skill_id: "unseen-data",
    dimension: "application" as const,
    rating: 0 as const,
    status_before: null,
    status: "Needs practice" as const,
    evidence_reason: "First accepted rating 0/2 sets Needs practice.",
    learner_words: "I will check training accuracy again.",
    passage_ref: "paste-v2-b1",
    passage_excerpt: PASSAGE,
    communication_feedback: "Direct answer (clarity only).",
    hints_used: false,
    prior_answer_shown: false,
    accepted_at: nowIso,
  };
  const recTask = {
    id: "tk1",
    session_id: "s3",
    concept_id: "c1",
    verdict_id: "v1",
    source_attempt_id: "a1",
    skill_id: "unseen-data",
    dimension: "application" as const,
    purpose: "gap" as const,
    destination_module: "interview" as const,
    reason:
      "Proposed checking training accuracy again instead of unseen emails.",
    origin_answer_excerpt: "I will check training accuracy again.",
    origin_passage_ref: "paste-v2-b1",
    origin_passage_text: PASSAGE,
    state: "ready" as const,
    created_at: nowIso,
  };
  const profile: ProfileSummary = {
    mode: "simulated",
    entries: [baseEntry],
    targets: [
      {
        concept_id: "c1",
        topic: "Model evaluation",
        skill_id: "unseen-data",
        dimension: "application",
        latest_rating: 0,
        current_status: "Needs practice",
        independent_check_pending: false,
        supporting_verdict_ids: ["v1"],
        history: [baseEntry],
      },
    ],
    tasks: [recTask],
    recommended_task: recTask,
    english_retries: [
      {
        session_id: "other",
        attempt_id: "other-retry",
        retry_parent_attempt_id: "other-attempt",
        verdict_id: "other-verdict",
        skill_id: "unseen-data",
        learner_words: "Another topic.",
        communication_feedback: "Feedback from a different topic.",
        accepted_at: nowIso,
      },
      {
        session_id: "s3",
        attempt_id: "a-en",
        retry_parent_attempt_id: "a1",
        verdict_id: "v-en",
        skill_id: "unseen-data",
        learner_words: "I check unseen labeled emails.",
        communication_feedback:
          "Clear explanation; technical progress is unchanged.",
        accepted_at: nowIso,
      },
    ],
    open_questions: [],
  };

  let attempts: NonNullable<Workspace["attempts"]> = [
    {
      id: "a1",
      session_id: "s3",
      mode: "simulated",
      module: "mindcourt",
      attempt_kind: "defense",
      attempt_order: 1,
      scenario: "MindCourt overfitting",
      concept_id: "c1",
      passage_version_id: "p1",
      skill_id: "unseen-data",
      target_dimension: "application",
      hints_used: false,
      prior_answer_shown: false,
      why_question: null,
      state: "accepted",
      last_error: null,
      revision: 3,
      turn: null,
      turns: [],
      verdict: null,
      objections: [],
      updated_at: nowIso,
    },
  ];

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
        },
      });
    if (pathname.endsWith("/profile")) return r.fulfill({ json: profile });
    if (pathname.endsWith("/sessions") && req.method() === "GET")
      return r.fulfill({ json: [session] });
    if (pathname.endsWith("/workspace"))
      return r.fulfill({
        json: {
          session,
          source: null,
          passages: [
            { ...passage, id: "p2", version: 2, ref_code: "paste-v2-b1" },
            passage,
          ],
          attempt: attempts[attempts.length - 1],
          attempts,
          tasks: profile.tasks,
          profile_entries: profile.entries,
          allowed_actions: ["delete"],
        },
      });
    if (pathname.endsWith("/attempts") && req.method() === "POST") {
      const body = req.postDataJSON();
      session.target_role = body.target_role;
      session.step = "answering";
      const t1 = {
        id: "t-iv-1",
        turn_order: 1,
        role: "interviewer" as const,
        question:
          "As a Machine learning engineer, how would you choose unseen emails to test a spam filter?",
        confirmed_text: null,
        answer_revision: 0,
        confirmed_at: null,
        generation: 1,
      };
      const iv = {
        id: "a2",
        session_id: "s3",
        mode: "simulated" as const,
        module: "interview" as const,
        attempt_kind: "interview" as const,
        attempt_order: 2,
        scenario: "Spam filter evaluation",
        concept_id: "c1",
        passage_version_id: body.passage_version_id,
        skill_id: "unseen-data",
        target_dimension: "application" as const,
        origin_verdict_id: "v1",
        origin_task_id: "tk1",
        hints_used: false,
        prior_answer_shown: false,
        why_question: {
          source_answer: "I will check training accuracy again.",
          source_passage_ref: "paste-v2-b1",
          source_passage_text: PASSAGE,
          missed_step: "Proposed checking training accuracy again.",
          reason:
            "Selected from your accepted gap on unseen-data (application).",
        },
        state: "awaiting_answer" as const,
        last_error: null,
        revision: 1,
        turn: t1,
        turns: [t1],
        verdict: null,
        objections: [],
        updated_at: nowIso,
      };
      attempts = [...attempts, iv];
      return r.fulfill({ json: iv });
    }
    return r.fulfill({ status: 404 });
  });
}

test("M3 profile recommendation, comparison, English retry separation, and InterviewMitra launch", async ({
  context,
  page,
}) => {
  await mockM3(context);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");

  await expect(page.getByText(/Recommended next exercise/)).toBeVisible();
  await expect(
    page.getByText(/English retries \(communication feedback only/),
  ).toBeVisible();

  await page.getByRole("button", { name: "Compare" }).press("Enter");
  await expect(page.getByRole("dialog")).toContainText(
    "Attempt comparison & evidence",
  );
  await expect(page.getByRole("dialog")).toContainText(
    "Linked English retries",
  );
  await expect(page.getByRole("dialog")).not.toContainText("different topic");
  await expect(page.getByRole("dialog")).toContainText(
    "I will check training accuracy again.",
  );
  await expect(page.getByRole("dialog")).toContainText(PASSAGE);
  expect(
    await page
      .getByRole("dialog")
      .evaluate((d) => d.scrollWidth <= d.clientWidth),
  ).toBe(true);
  await page.keyboard.press("Escape");

  await page.getByRole("button", { name: "Start InterviewMitra" }).click();
  await expect(page.getByRole("dialog")).toContainText(
    "Target role or project",
  );
  await page.getByRole("button", { name: "Start interview" }).click();

  await expect(
    page.getByRole("heading", { name: /spam filter/i }),
  ).toBeVisible();
  await expect(page.getByText("Why this question?")).toBeVisible();
  await expect(
    page.getByRole("button", { name: /Inspect verified passage/ }),
  ).toContainText("paste-v2-b1");
  await page.getByText("Why this question?").click();
  await expect(
    page.getByText(/I will check training accuracy again/),
  ).toBeVisible();
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth),
  ).toBeLessThanOrEqual(390);
});
