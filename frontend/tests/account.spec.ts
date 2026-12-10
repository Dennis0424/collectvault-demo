import { expect, test } from "@playwright/test";
import { authOrigin, fit, syntheticEmail, useFormWithKeyboard, verifyEmail } from "./support/auth";

const accountApi = "http://127.0.0.1:8000/api/v1/me";
const realApi = process.env.COLLECTVAULT_REAL_API === "1";

test("verified accounts stay private through reload, sign-out and account switch", async ({ page, request }) => {
  const main = page.getByRole("main");
  let fault: { status: number; code: string } | undefined;
  let delay: { started: () => void; until: Promise<void>; settled: () => void } | undefined;
  if (!realApi) {
    await page.route(accountApi, async (route) => {
      if (fault) {
        const response = fault;
        if (response.status === 401) fault = undefined;
        await route.fulfill({ status: response.status, json: apiError(response.code) });
        return;
      }
      const held = delay;
      delay = undefined;
      const credential = route.request().headers().authorization;
      expect(credential).toMatch(/^Bearer /);
      const userResponse = await request.get(authOrigin + "/auth/v1/user", {
        headers: authHeaders(credential),
      });
      if (!userResponse.ok()) {
        await route.fulfill({ status: 401, json: apiError("UNAUTHENTICATED") });
        return;
      }
      const user = await userResponse.json();
      if (held) {
        held.started();
        await held.until;
      }
      const delivery = route.fulfill({
        json: { id: user.id, display_name: "Demo collector", is_moderator: false },
      });
      if (held) await delivery.catch(() => undefined).finally(held.settled);
      else await delivery;
    });
  }

  await page.goto("/");
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  await fit(page);
  await page.goto("/account");
  await expect(page.getByRole("heading", { name: "Sign in to view your account" })).toBeVisible();
  await page.goto("/sign-up");
  await fit(page);
  const email = syntheticEmail();
  await useFormWithKeyboard(page, "Create account", email);
  await expect(page.getByRole("heading", { name: "Check your inbox" })).toBeVisible();
  await page.goto("/sign-in");
  await useFormWithKeyboard(page, "Sign in", email);
  await expect(main.getByRole("alert")).toContainText("Verify your email");
  await verifyEmail(page, request, email);

  const idLabel = page.getByTestId("account-id");
  await expect(idLabel).toHaveText(/^[0-9a-f-]{36}$/);
  const accountId = await idLabel.innerText();
  const details = page.getByRole("region", { name: "Account details" });
  await expect(details.locator("dd").first()).toHaveText(realApi ? /\S/ : "Demo collector");
  await expect(details.getByText("Member", { exact: true })).toBeVisible();
  await fit(page);
  await page.reload();
  await expect(idLabel).toHaveText(accountId);

  // Leave an actual signed-in account document in the browser's history.
  await page.goto("/account?view=details");
  await expect(idLabel).toHaveText(accountId);
  await page.getByRole("button", { name: "Sign out" }).focus();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL("/sign-in");
  await page.goBack();
  await expect(page).toHaveURL("/account");
  await expect(main.getByRole("heading", { name: "Sign in to view your account" })).toBeVisible();
  await expect(idLabel).toHaveCount(0);
  await page.goto("/account");
  await expect(page.getByRole("heading", { name: "Sign in to view your account" })).toBeVisible();
  await page.goto("/sign-in");
  await fit(page);
  await useFormWithKeyboard(page, "Sign in", email);
  await expect(idLabel).toHaveText(accountId);

  if (!realApi) {
    fault = { status: 503, code: "SERVICE_UNAVAILABLE" };
    await page.reload();
    await expect(main.getByRole("alert")).toContainText("couldn’t load your account");
    await expect(main.getByText("Request ID fixture-request")).toBeVisible();
    await expect(idLabel).toHaveCount(0);
    fault = undefined;
    await page.getByRole("button", { name: "Try again" }).click();
    await expect(idLabel).toHaveText(accountId);

    for (const [code, message] of [
      ["EMAIL_UNVERIFIED", "Verify your email"],
      ["ACCOUNT_DISABLED", "This account is disabled"],
    ]) {
      fault = { status: 403, code };
      await page.reload();
      await expect(main.getByRole("alert")).toContainText(message);
      await expect(idLabel).toHaveCount(0);
    }

    fault = { status: 401, code: "UNAUTHENTICATED" };
    const refresh = page.waitForRequest(
      (request) => request.url().includes("/auth/v1/token?grant_type=refresh_token"),
    );
    await page.reload();
    await refresh;
    await expect(idLabel).toHaveText(accountId);
  }

  const blocked = Promise.withResolvers<void>();
  const release = Promise.withResolvers<void>();
  const settled = Promise.withResolvers<void>();
  try {
    if (!realApi) {
      delay = { started: blocked.resolve, until: release.promise, settled: settled.resolve };
      await page.reload();
      await blocked.promise;
      await expect(main.getByRole("status")).toHaveText("Loading your account…");
    }

    await page.getByRole("button", { name: "Sign out" }).click();
    await expect(page).toHaveURL("/sign-in");
    await page.goto("/sign-up");
    const secondEmail = syntheticEmail();
    await useFormWithKeyboard(page, "Create account", secondEmail);
    await expect(page.getByRole("heading", { name: "Check your inbox" })).toBeVisible();
    await verifyEmail(page, request, secondEmail);
    await expect(idLabel).toHaveText(/^[0-9a-f-]{36}$/);
    const secondId = await idLabel.innerText();
    expect(secondId).not.toBe(accountId);
    release.resolve();
    if (!realApi) await settled.promise;
    await expect(idLabel).toHaveText(secondId);
    await expect(main.getByText(accountId, { exact: true })).toHaveCount(0);
  } finally {
    release.resolve();
  }
});

function authHeaders(authorization: string) {
  return {
    authorization,
    apikey: process.env.NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY ?? "",
  };
}

function apiError(code: string) {
  return { error: { code, message: "Fixture error", details: {}, request_id: "fixture-request" } };
}
