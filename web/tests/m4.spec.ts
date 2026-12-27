import { test, expect, type BrowserContext } from "@playwright/test";
import type { Draft, Workspace } from "../src/api/client";

const config = { url: "https://test.supabase.co", key: "sb_publishable_test" };
const PASSAGE =
  "High training accuracy can reflect overfitting. Evaluate generalization on independent labeled examples that the model has never seen.";

async function mockM4(context: BrowserContext, denyMic = false) {
  const now = Math.floor(Date.now() / 1000);
  const token = [
    { alg: "ES256" },
    { exp: now + 3600, iat: now, sub: "test" },
    "stub",
  ]
    .map((x) => Buffer.from(JSON.stringify(x)).toString("base64url"))
    .join(".");

  await context.addInitScript(
    ({ token, now, denyMic }) => {
      if (!localStorage.getItem("m4-fixture")) {
        localStorage.setItem("m4-fixture", "1");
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
      }

      // Deterministic Audio stub so headless Chrome tests Play / Stop cleanly.
      class FakeAudio {
        currentTime = 0;
        onended: (() => void) | null = null;
        onerror: (() => void) | null = null;
        play() {
          return Promise.resolve();
        }
        pause() {}
      }
      (window as unknown as { Audio: typeof FakeAudio }).Audio = FakeAudio;

      // Deterministic MediaRecorder stub (or NotAllowedError when denyMic=true).
      Object.defineProperty(navigator, "mediaDevices", {
        configurable: true,
        value: {
          getUserMedia: async () => {
            if (denyMic) {
              const err = new Error("Permission denied");
              err.name = "NotAllowedError";
              throw err;
            }
            return {
              getTracks: () => [{ stop: () => {} }],
            };
          },
        },
      });

      class FakeRecorder {
        static isTypeSupported() {
          return true;
        }
        state = "inactive";
        mimeType = "audio/webm";
        ondataavailable: ((e: { data: Blob }) => void) | null = null;
        onstop: (() => void) | null = null;
        start() {
          this.state = "recording";
        }
        stop() {
          if (this.state === "inactive") return;
          this.state = "inactive";
          const bytes = new Uint8Array(256).fill(1);
          this.ondataavailable?.({
            data: new Blob([bytes], { type: "audio/webm" }),
          });
          this.onstop?.();
        }
      }
      (
        window as unknown as { MediaRecorder: typeof FakeRecorder }
      ).MediaRecorder = FakeRecorder;
    },
    { token, now, denyMic },
  );

  const nowIso = new Date().toISOString();
  const session: Draft = {
    id: "s4",
    title: "Voice check",
    mode: "simulated",
    revision: 3,
    updated_at: nowIso,
    step: "answering",
    topic: "Model evaluation",
    concept_id: "c1",
    voice_consent_granted: false,
    voice_consent_at: null,
    actions: ["resume", "delete"],
  };
  const passage = {
    id: "p1",
    source_id: "src1",
    concept_id: "c1",
    ref_code: "paste-v1-b1",
    source_label: "Pasted notes",
    location: "Paste · Block 1",
    version: 1,
    text: PASSAGE,
    created_at: nowIso,
  };
  const turn = {
    id: "t1",
    turn_order: 1,
    role: "prosecutor" as const,
    question: "How would you check whether this model generalizes?",
    confirmed_text: null,
    answer_revision: 0,
    confirmed_at: null,
    generation: 1,
  };
  const attempt: Workspace["attempt"] = {
    id: "a4",
    session_id: "s4",
    mode: "simulated",
    module: "mindcourt",
    attempt_kind: "defense",
    attempt_order: 1,
    concept_id: "c1",
    passage_version_id: "p1",
    skill_id: "unseen-data",
    target_dimension: "application",
    hints_used: false,
    prior_answer_shown: false,
    state: "awaiting_answer",
    last_error: null,
    revision: 1,
    turn,
    turns: [turn],
    verdict: null,
    objections: [],
    updated_at: nowIso,
  };

  let clipNumber = 0;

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
    if (pathname.endsWith("/sessions/s4") && req.method() === "GET")
      return r.fulfill({ json: session });
    if (pathname.endsWith("/workspace"))
      return r.fulfill({
        json: {
          session,
          source: null,
          passages: [passage],
          attempt,
          attempts: [attempt],
          tasks: [],
          profile_entries: [],
          allowed_actions: ["confirm_answer", "delete"],
        },
      });
    if (pathname.endsWith("/consent")) {
      const body = req.postDataJSON();
      session.voice_consent_granted = body.granted;
      session.voice_consent_at = body.granted ? nowIso : null;
      session.revision++;
      return r.fulfill({
        json: {
          session_id: "s4",
          voice_consent_granted: session.voice_consent_granted,
          voice_consent_at: session.voice_consent_at,
          voice_consent_withdrawn_at: body.granted ? null : nowIso,
          voice_consent_version: "m4-v1",
          session_revision: session.revision,
        },
      });
    }
    if (pathname.endsWith("/speech")) {
      // Minimal valid silent base64 header payload for stubbed Audio player
      return r.fulfill({
        json: {
          turn_id: "t1",
          role: "prosecutor",
          speaker: "shubh_enhi_ads",
          language_code: "en-IN",
          audio_base64: Buffer.alloc(128).toString("base64"),
          mime_type: "audio/wav",
          simulated: true,
        },
      });
    }
    if (pathname.endsWith("/transcribe")) {
      clipNumber++;
      return r.fulfill({
        json: {
          turn_id: "t1",
          transcript:
            clipNumber === 1
              ? "Nenu independent test set"
              : "lo evaluate chestanu.",
          language_code: "te-IN",
          duration_ms: 1200,
          simulated: true,
        },
      });
    }
    return r.fulfill({ status: 404 });
  });
}

test("M4 consent, Bulbul playback, combined Saaras codemix clips, edit, and withdraw at 390px", async ({
  context,
  page,
}) => {
  await mockM4(context, false);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/?mode=simulated&session=s4");

  await expect(page.getByText(/Sarvam Saaras v4/)).toBeVisible();
  await page.getByRole("button", { name: "Play question" }).click();
  await expect(page.getByRole("button", { name: "Stop audio" })).toBeVisible();
  await page.getByRole("button", { name: "Stop audio" }).click();
  await expect(page.getByRole("button", { name: "Replay" })).toBeVisible();

  await page.getByRole("button", { name: "Allow voice recording" }).click();
  await page.getByLabel("Speech language").selectOption("te-IN");

  await page.getByRole("button", { name: "Record answer" }).click();
  await expect(page.getByText(/Recording 0:0\d \/ 0:30/)).toBeVisible();
  await page.getByRole("button", { name: "Stop & transcribe" }).click();
  await expect(page.getByLabel(/Your answer/)).toHaveValue(
    "Nenu independent test set",
  );

  // Second clip appends cleanly without overwriting
  await page.getByRole("button", { name: "Record another clip" }).click();
  await page.getByRole("button", { name: "Stop & transcribe" }).click();
  await expect(page.getByLabel(/Your answer/)).toHaveValue(
    "Nenu independent test set lo evaluate chestanu.",
  );

  // Withdraw consent disables recording while keeping edited draft text intact
  await page.getByRole("button", { name: "Withdraw consent" }).click();
  await expect(
    page.getByRole("button", { name: "Allow voice recording" }),
  ).toBeVisible();
  await expect(page.getByLabel(/Your answer/)).toHaveValue(
    "Nenu independent test set lo evaluate chestanu.",
  );
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth),
  ).toBeLessThanOrEqual(390);
});

test("M4 denied microphone keeps turn active for typing", async ({
  context,
  page,
}) => {
  await mockM4(context, true);
  await page.goto("/?mode=simulated&session=s4");
  await page.getByRole("button", { name: "Allow voice recording" }).click();
  await page.getByRole("button", { name: "Record answer" }).click();
  await expect(
    page.getByText(/Microphone permission was denied/),
  ).toBeVisible();
  await page
    .getByLabel(/Your answer/)
    .fill("Evaluate on independent unseen labeled examples.");
  await expect(
    page.getByRole("button", { name: "Confirm answer" }),
  ).toBeEnabled();
});
