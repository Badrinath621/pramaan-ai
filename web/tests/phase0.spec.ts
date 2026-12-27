import { test, expect, type BrowserContext } from "@playwright/test";
import type { Draft } from "../src/api/client";

test("keyboard help, narrow layout and missing configuration", async ({
  page,
}) => {
  await page.route("**/api/v1/config", (r) =>
    r.fulfill({ status: 503, json: { detail: "Google sign-in needs setup." } }),
  );
  await page.setViewportSize({ width: 1380, height: 860 });
  await page.goto("/");
  await page.evaluate(() => document.fonts.ready);
  await page.screenshot({ path: "../.local/landing.png" });
  await page.keyboard.press("Tab");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await page.setViewportSize({ width: 390, height: 844 });
  await page.screenshot({ path: "../.local/mobile.png" });
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(
    390,
  );
  await page.getByText("Continue with Google").click();
  await expect(page.getByRole("alert")).toContainText("setup");
  await expect(page.getByRole("heading", { name: "My History" })).toHaveCount(
    0,
  );
  await expect(page.getByText("Sign out")).toHaveCount(0);
});

const config = { url: "https://test.supabase.co", key: "sb_publishable_test" };

test("redirect uses Google, PKCE and the exact app root", async ({ page }) => {
  await page.route("**/api/v1/config", (r) => r.fulfill({ json: config }));
  await page.route("https://test.supabase.co/**", (r) =>
    r.fulfill({ body: "OAuth test" }),
  );
  await page.goto("/");
  await page.getByText("Continue with Google").click();
  await page.waitForURL("https://test.supabase.co/auth/v1/authorize**");
  const query = new URL(page.url()).searchParams;
  expect(query.get("provider")).toBe("google");
  expect(query.get("redirect_to")).toBe("http://localhost:5175/");
  expect(query.get("code_challenge")).toBeTruthy();
});

async function simulated(context: BrowserContext) {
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
      if (localStorage.getItem("fixture")) return;
      localStorage.setItem("fixture", "1");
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
  const drafts: Draft[] = [];
  await context.route("https://test.supabase.co/**", (r) =>
    r.fulfill({ status: 204 }),
  );
  await context.route("**/api/v1/**", (r) => {
    const req = r.request();
    const { pathname, searchParams } = new URL(req.url());
    if (pathname.endsWith("/config")) return r.fulfill({ json: config });
    if (req.headers().authorization !== "Bearer " + token)
      return r.fulfill({ status: 401 });
    if (pathname.endsWith("/access"))
      return r.fulfill({
        json: {
          live: false,
          operator: false,
          live_practice: false,
          prism_ready: false,
        },
      });
    if (pathname.endsWith("/profile"))
      return r.fulfill({
        json: {
          mode: searchParams.get("mode") || "simulated",
          entries: [],
          targets: [],
          tasks: [],
          recommended_task: null,
          english_retries: [],
          open_questions: [],
        },
      });
    if (pathname.endsWith("/workspace"))
      return r.fulfill({
        json: {
          session: drafts[0],
          source: null,
          passages: [],
          attempt: null,
          allowed_actions: ["add_source", "delete"],
        },
      });
    if (req.method() === "POST") {
      const draft = {
        ...req.postDataJSON(),
        id: "d1",
        step: "draft",
        revision: 1,
        updated_at: new Date().toISOString(),
      };
      drafts.push(draft);
      return r.fulfill({ json: draft });
    }
    if (req.method() === "DELETE") {
      expect(searchParams.get("revision")).toBe("1");
      drafts.pop();
      return r.fulfill({ status: 204 });
    }
    if (pathname.endsWith("/d1")) return r.fulfill({ json: drafts[0] });
    return r.fulfill({
      json: drafts.filter((d) => d.mode === searchParams.get("mode")),
    });
  });
}

test("failed sign-out hides history until revocation succeeds", async ({
  page,
  context,
}) => {
  await simulated(context);
  const revocations: string[] = [];
  page.on("request", (request) => {
    if (request.url().includes("/auth/v1/logout?scope=local"))
      revocations.push(request.method());
  });
  await page.route(
    "https://test.supabase.co/auth/v1/logout**",
    (r) => r.fulfill({ status: 400, json: { message: "unavailable" } }),
    { times: 1 },
  );
  await page.goto("/");
  await page.getByText("Sign out").click();
  await expect(page.getByRole("alert")).toContainText("could not be confirmed");
  await expect(page.getByRole("heading", { name: "My History" })).toHaveCount(
    0,
  );
  await page.getByText("Retry sign-out").click();
  await expect(page.getByText("Continue with Google")).toBeVisible();
  expect(revocations).toEqual(["POST", "POST"]);
});

test("draft survives refresh, mode switch, deletion and cross-tab sign out", async ({
  context,
  page,
}) => {
  await simulated(context);
  await page.setViewportSize({ width: 375, height: 780 });
  await page.goto("/");
  await page.getByText("New draft").click();
  await page.getByLabel("Topic title").fill("Model evaluation");
  await page.getByText("Save draft").click();
  await expect(
    page.getByRole("heading", { name: "Model evaluation" }),
  ).toBeVisible();
  await page.reload();
  await page.getByRole("button", { name: "My History" }).click();
  await page.getByRole("button", { name: "Live" }).click();
  await expect(page.getByRole("status")).toContainText(
    "Sarvam access is missing",
  );
  await expect(page.getByText("Model evaluation")).toHaveCount(0);
  await page.getByText("Simulated", { exact: true }).click();
  await page.getByText("Model evaluation").click();
  await page.getByText("Delete session", { exact: true }).click();
  await page.getByText("Delete permanently").click();
  await expect(page.getByText("No simulated drafts yet")).toBeVisible();
  const tab = await context.newPage();
  await tab.goto("/");
  await expect(tab.getByText("My History")).toBeVisible();
  await tab.getByText("Sign out").click();
  await expect(tab.getByText("Continue with Google")).toBeVisible();
  await expect(page.getByText("Continue with Google")).toBeVisible();
});
