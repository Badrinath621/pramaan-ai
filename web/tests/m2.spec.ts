import { test, expect, type BrowserContext } from "@playwright/test";
import type { Draft, ProfileSummary, Workspace } from "../src/api/client";

const config = { url: "https://test.supabase.co", key: "sb_publishable_test" };
const PASSAGE =
  "High training accuracy can reflect overfitting. Evaluate generalization on independent labeled examples that the model has never seen.";

async function mockM2(context: BrowserContext) {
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
      if (localStorage.getItem("m2-fixture")) return;
      localStorage.setItem("m2-fixture", "1");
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
    id: "s2",
    title: "MindCourt check",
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
  let profile: ProfileSummary = {
    mode: "simulated",
    entries: [],
    targets: [],
    tasks: [],
    recommended_task: null,
    english_retries: [],
    open_questions: [],
  };

  function makeVerdict(
    rating: 0 | 2,
    rev: number,
    state: "provisional" | "accepted" | "unresolved",
    text: string,
  ) {
    const isUnresolved = state === "unresolved";
    const r = isUnresolved ? null : rating;
    const st: "supported" | "unresolved" = isUnresolved
      ? "unresolved"
      : "supported";
    return {
      id: "v" + rev,
      turn_id: "t2",
      answer_revision: rev,
      verdict_revision: rev,
      rubric_version: "m2-v1",
      attempt_kind: "defense" as const,
      is_english_retry: false,
      dimension: "application" as const,
      rating: r,
      status: st,
      review_state: state,
      learner_words: text,
      answer_excerpt: "",
      passage_version_id: "p1",
      passage_ref: "paste-v1-b1",
      passage_location: "Paste · Block 1",
      passage_excerpt: PASSAGE,
      reason: isUnresolved
        ? "Notes cannot settle this objection."
        : r === 2
          ? "Evaluates on an independent test set."
          : "Rechecking training accuracy cannot detect overfitting.",
      input_revisions: { "1": 1, "2": rev },
      dimensions: (["understanding", "reasoning", "application"] as const).map(
        (dimension) => ({
          dimension,
          rating: r,
          status: st,
          passage_version_id: "p1",
          passage_ref: "paste-v1-b1",
          passage_location: "Paste · Block 1",
          passage_excerpt: PASSAGE,
          answer_excerpt: "",
          reason: `Reason for ${dimension}`,
          prism_choice: isUnresolved ? null : (String(r) as "0" | "2"),
          prism_agrees: isUnresolved ? null : true,
        }),
      ),
      supported_points: isUnresolved ? [] : ["Discusses evaluation."],
      missed_step: isUnresolved || r === 2 ? null : "Test on unseen data.",
      communication_feedback: "Clear explanation (clarity only).",
      prism_status: (isUnresolved ? "disabled" : "ok") as "ok" | "disabled",
      needs_review: false,
      open_question: isUnresolved ? "Supply stronger evidence." : null,
      accepted_at: state === "accepted" ? nowIso : null,
      skill_id: "unseen-data",
      created_at: nowIso,
    };
  }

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
    if (pathname.endsWith("/sessions/s2") && req.method() === "GET")
      return r.fulfill({ json: session });
    if (pathname.endsWith("/workspace")) {
      // Another attempt exists when the older verdict is accepted. Keep the
      // learner on the attempt they are reviewing through each refresh.
      const attempts = attempt ? [attempt] : [];
      if (attempt && attempt.revision >= 4) {
        attempts.push({
          ...attempt,
          id: "a2",
          attempt_order: 2,
          state: "question_failed",
          last_error: "Later question unavailable.",
          turns: [],
          turn: null,
          verdict: null,
          objections: [],
        });
      }
      return r.fulfill({
        json: {
          session,
          source,
          passages,
          attempt: attempts.at(-1) ?? null,
          attempts,
          tasks: profile.tasks,
          profile_entries: profile.entries,
          allowed_actions: ["delete"],
        },
      });
    }
    if (pathname.endsWith("/sources")) {
      const body = req.postDataJSON();
      source = {
        id: "src1",
        session_id: "s2",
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
    if (pathname.endsWith("/verify")) {
      const body = req.postDataJSON();
      const p = {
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
      passages = [p];
      if (source) source.state = "verified";
      session.topic = body.topic;
      session.concept_id = "c1";
      session.step = "verified";
      session.revision++;
      return r.fulfill({
        json: {
          concept_id: "c1",
          topic: body.topic,
          passage: p,
          session_revision: session.revision,
        },
      });
    }
    if (pathname.endsWith("/attempts")) {
      const t1 = {
        id: "t1",
        turn_order: 1,
        role: "prosecutor" as const,
        question: "99% training accuracy — ready?",
        confirmed_text: null,
        answer_revision: 0,
        confirmed_at: null,
        generation: 1,
      };
      attempt = {
        id: "a1",
        session_id: "s2",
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
        turn: t1,
        turns: [t1],
        verdict: null,
        objections: [],
        updated_at: nowIso,
      };
      session.step = "answering";
      session.revision++;
      return r.fulfill({ json: attempt });
    }
    if (pathname.endsWith("/t1/confirm")) {
      const body = req.postDataJSON();
      const t1 = {
        ...attempt!.turns![0],
        confirmed_text: body.text,
        answer_revision: 1,
        confirmed_at: nowIso,
      };
      const t2 = {
        id: "t2",
        turn_order: 2,
        role: "expert_witness" as const,
        question: "What if it memorized training data?",
        confirmed_text: null,
        answer_revision: 0,
        confirmed_at: null,
        generation: 1,
      };
      attempt = { ...attempt!, revision: 2, turn: t2, turns: [t1, t2] };
      return r.fulfill({ json: attempt });
    }
    if (pathname.endsWith("/t2/confirm")) {
      const body = req.postDataJSON();
      const t2 = {
        ...attempt!.turns![1],
        confirmed_text: body.text,
        answer_revision: 1,
        confirmed_at: nowIso,
      };
      attempt = {
        ...attempt!,
        state: "provisional_review",
        revision: 3,
        turn: t2,
        turns: [attempt!.turns![0], t2],
        verdict: makeVerdict(0, 1, "provisional", body.text),
      };
      session.step = "review";
      return r.fulfill({ json: attempt });
    }
    if (pathname.endsWith("/accept")) {
      const v = {
        ...attempt!.verdict!,
        review_state: "accepted" as const,
        accepted_at: nowIso,
      };
      attempt = {
        ...attempt!,
        state: "accepted",
        revision: attempt!.revision + 1,
        verdict: v,
      };
      session.step = "accepted";
      profile = {
        mode: "simulated",
        entries: [
          {
            id: "pe1",
            concept_id: "c1",
            topic: "Model evaluation",
            session_id: "s2",
            attempt_id: "a1",
            verdict_id: v.id,
            attempt_order: 1,
            attempt_kind: "defense",
            module: "mindcourt",
            skill_id: "unseen-data",
            dimension: "application",
            rating: 0,
            status: "Needs practice",
            hints_used: false,
            prior_answer_shown: false,
            learner_words: v.learner_words,
            passage_ref: v.passage_ref,
            passage_excerpt: v.passage_excerpt,
            accepted_at: nowIso,
          },
        ],
        targets: [],
        tasks: [
          {
            id: "tk1",
            session_id: "s2",
            concept_id: "c1",
            verdict_id: v.id,
            skill_id: "unseen-data",
            dimension: "application",
            purpose: "gap",
            destination_module: "interview",
            reason: "Test on unseen data.",
            state: "ready",
            created_at: nowIso,
          },
        ],
        recommended_task: null,
        english_retries: [],
        open_questions: [],
      };
      return r.fulfill({ json: attempt });
    }
    if (pathname.endsWith("/t2/correct")) {
      const body = req.postDataJSON();
      const t2 = {
        ...attempt!.turns![1],
        confirmed_text: body.text,
        answer_revision: 2,
        confirmed_at: nowIso,
      };
      profile = {
        mode: "simulated",
        entries: [],
        targets: [],
        tasks: [],
        recommended_task: null,
        english_retries: [],
        open_questions: [],
      };
      attempt = {
        ...attempt!,
        state: "provisional_review",
        revision: attempt!.revision + 1,
        turn: t2,
        turns: [attempt!.turns![0], t2],
        verdict: makeVerdict(2, 2, "provisional", body.text),
      };
      session.step = "review";
      return r.fulfill({ json: attempt });
    }
    if (pathname.endsWith("/object")) {
      const body = req.postDataJSON();
      profile = {
        mode: "simulated",
        entries: [],
        targets: [],
        tasks: [],
        recommended_task: null,
        english_retries: [],
        open_questions: [
          {
            session_id: "s2",
            session_title: "MindCourt check",
            verdict_id: "v3",
            open_question: body.reason,
            reason: "Insufficient evidence.",
            created_at: nowIso,
          },
        ],
      };
      attempt = {
        ...attempt!,
        state: "unresolved",
        revision: attempt!.revision + 1,
        verdict: makeVerdict(0, 3, "unresolved", body.reason),
        objections: [
          {
            id: "o1",
            verdict_id: "v2",
            reason: body.reason,
            alternate_passage_id: null,
            outcome: "unresolved",
            replacement_verdict_id: "v3",
            created_at: nowIso,
          },
        ],
      };
      session.step = "unresolved";
      return r.fulfill({ json: attempt });
    }
    return r.fulfill({ status: 404 });
  });
}

test("M2 2-turn defense, URL reload resume, accept, correct, and unsettled objection", async ({
  context,
  page,
}) => {
  await mockM2(context);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await page.getByText("MindCourt check").click();
  await expect(page).toHaveURL(/mode=simulated&session=s2/);

  await page.getByLabel("Study material").fill(PASSAGE);
  await page.getByRole("button", { name: "Save notes" }).click();
  await expect(
    page.getByRole("heading", { name: "2. Verify passage and topic" }),
  ).toBeVisible();
  await page.getByLabel("Topic", { exact: true }).fill("Model evaluation");
  await page.getByRole("button", { name: "Verify passage" }).click();
  await page.getByRole("button", { name: "Start MindCourt" }).click();

  // Turn 1 -> Turn 2
  await expect(page.getByText("99% training accuracy — ready?")).toBeVisible();
  await page
    .getByLabel(/Your answer/)
    .fill("I will check training accuracy again.");
  await page.getByRole("button", { name: "Confirm answer" }).click();
  await expect(
    page.getByText("What if it memorized training data?"),
  ).toBeVisible();

  // Turn 2 -> Provisional Judge review + reload stays directly in review (R1)
  await page.getByLabel(/Your answer/).fill("Still training set.");
  await page.getByRole("button", { name: "Confirm answer" }).click();
  await expect(page.getByText(/Provisional verdict \(v1\)/)).toBeVisible();
  await expect(page.getByText("Prism agreed")).toBeVisible();
  await page.reload();
  await expect(page.getByText(/Provisional verdict \(v1\)/)).toBeVisible();
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth),
  ).toBeLessThanOrEqual(390);

  // Accept updates profile once
  await page.getByRole("button", { name: "Accept verdict" }).click();
  await expect(
    page.getByText(/Accepted & saved to your profile/),
  ).toBeVisible();

  // Correct Turn 2 supersedes accepted verdict (A2)
  await page.getByRole("button", { name: "Correct Turn 2" }).click();
  await page
    .getByLabel("Corrected answer")
    .fill("Use an independent test set.");
  await page.getByRole("button", { name: "Save correction" }).click();
  await expect(page.getByText(/Provisional verdict \(v2\)/)).toBeVisible();
  await expect(page.getByText("2 / 2 · Supported").first()).toBeVisible();

  // Object leaves unresolved & unrated (A3)
  await page.getByRole("button", { name: "Object / Challenge" }).click();
  await page
    .getByLabel("Why are you objecting?")
    .fill("Notes cannot settle this claim.");
  await page.getByRole("button", { name: "Submit objection" }).click();
  await expect(page.getByText("Unresolved · Unrated").first()).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Accept verdict" }),
  ).toHaveCount(0);

  // My History shows open unresolved question separately from rated entries
  await page.getByRole("button", { name: "My History" }).click();
  await expect(page.getByText(/Open unresolved questions/)).toBeVisible();
  await expect(page.getByText("Notes cannot settle this claim.")).toBeVisible();
});
