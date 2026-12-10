import type { Page } from "@playwright/test";
import { useFormWithKeyboard } from "./support/auth";
import { signIn } from "./support/phase4";
import { accounts, expect, fit, listingId, tabTo, test } from "./support/phase5";

test.skip(process.env.COLLECTVAULT_RECRUITER_DEMO !== "1", "Set COLLECTVAULT_RECRUITER_DEMO=1 for the controlled recruiter demo checks.");

async function signUp(page: Page) {
  await page.goto("/sign-up");
  const request = page.waitForRequest((request) => new URL(request.url()).pathname === "/auth/v1/signup");
  await useFormWithKeyboard(page, "Create account", accounts.buyer.email);
  const signup = await request;
  expect(new URL(signup.url()).searchParams.get("redirect_to")).toBe(new URL("/auth/callback", page.url()).href);
  await expect(page.getByRole("heading", { name: "Check your inbox" })).toBeVisible();
}

test("an expired confirmation exchange gives an honest sign-in fallback", async ({ page }) => {
  await signUp(page);
  const response = page.waitForResponse((response) => new URL(response.url()).searchParams.get("grant_type") === "pkce");
  await page.goto("/auth/callback?code=expired-demo-code");
  expect((await response).status()).toBe(400);
  await expect(page).toHaveURL("/auth/callback");
  await expect(page.getByRole("heading", { name: "We couldn’t sign you in from this link" })).toBeVisible();
  await expect(page.getByRole("main").getByRole("alert")).toContainText("Your email may already be confirmed.");
  await expect(page.getByRole("heading", { name: "Email verified" })).toHaveCount(0);
  await fit(page);

  await page.getByRole("link", { name: "Go to sign in" }).press("Enter");
  await signIn(page, "buyer");
  await expect(page).toHaveURL("/account");
  await expect(page.getByTestId("account-id")).toHaveText(accounts.buyer.id);

  await page.goto("/auth/callback?code=valid-demo-code");
  await expect(page).toHaveURL("/auth/callback");
  await expect(page.getByRole("heading", { name: "We couldn’t sign you in from this link" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Email verified" })).toHaveCount(0);
});

test("signup points only local users to the local inbox and a valid link signs in", async ({ page }) => {
  await signUp(page);
  const main = page.getByRole("main");
  const localInbox = main.getByRole("link", { name: "Open local inbox" });
  if (process.env.COLLECTVAULT_TEST_LOCAL_INBOX === "1") {
    await expect(localInbox).toBeVisible();
    await expect(localInbox).toHaveAttribute("href", "http://127.0.0.1:54324");
  } else {
    await expect(localInbox).toHaveCount(0);
    await expect(main).not.toContainText("local inbox");
  }
  await expect(main.getByRole("status")).toContainText(accounts.buyer.email);
  await fit(page);

  await page.goto("/auth/callback?code=valid-demo-code");
  await expect(page).toHaveURL("/auth/callback");
  await expect(main.getByRole("heading", { name: "Email verified" })).toBeVisible();
  await main.getByRole("link", { name: "Continue to account" }).press("Enter");
  await expect(page.getByTestId("account-id")).toHaveText(accounts.buyer.id);
});

test("header follows sign-in, reload, sign-out and account switching", async ({ page, backend }) => {
  const main = page.getByRole("main");
  const nav = page.getByRole("navigation", { name: "Main" });
  const signInLink = nav.getByRole("link", { name: "Sign in", exact: true });
  const account = nav.getByRole("link", { name: "Account", exact: true });
  await page.goto("/sign-in");
  await expect(signInLink).toBeVisible();
  await signIn(page, "buyer");
  await expect(main.getByTestId("account-id")).toHaveText(accounts.buyer.id);
  await expect(account).toBeVisible();
  await expect(signInLink).toHaveCount(0);
  await page.reload();
  await expect(main.getByTestId("account-id")).toHaveText(accounts.buyer.id);
  await expect(signInLink).toHaveCount(0);

  await main.getByRole("button", { name: "Sign out" }).press("Enter");
  await expect(page).toHaveURL("/sign-in");
  await expect(signInLink).toBeVisible();
  const reads = backend.callsTo("me").length;
  await account.press("Enter");
  await expect(main.getByRole("heading", { name: "Sign in to view your account" })).toBeVisible();
  await expect(main.getByTestId("account-id")).toHaveCount(0);
  expect(backend.callsTo("me")).toHaveLength(reads);
  await signInLink.press("Enter");
  await signIn(page, "seller");
  await expect(main.getByTestId("account-id")).toHaveText(accounts.seller.id);
  await expect(signInLink).toHaveCount(0);
  await fit(page);
});

test("the public marketplace link opens demo inventory and listing details without an account", async ({ page, backend }) => {
  const main = page.getByRole("main");
  await page.goto("/marketplace");
  await expect(main.getByRole("heading", { name: "Marketplace" })).toBeVisible();
  await expect(main.getByText("Browse demo cards without an account.")).toBeVisible();
  const sandbox = page.getByText("Sandbox demo", { exact: true });
  await expect(sandbox).toBeInViewport();
  await expect(page.getByText(/Checkout uses test payments/)).toBeVisible();
  const listing = main.getByRole("link", { name: /^Pikachu/ });
  await expect(listing).toHaveAttribute("href", `/listings/${listingId}`);
  await fit(page);
  await tabTo(page, listing);
  await page.keyboard.press("Enter");

  await expect(page).toHaveURL(`/listings/${listingId}`);
  await expect(main.getByRole("heading", { name: "Pikachu", exact: true })).toBeVisible();
  await expect(sandbox).toBeInViewport();
  const photo = main.getByRole("img", { name: "Pikachu, seller photo 1" });
  await expect.poll(() => photo.evaluate((image: HTMLImageElement) => image.naturalWidth)).toBeGreaterThan(0);
  await expect(main.getByText("Synthetic Seller", { exact: true })).toBeVisible();
  await expect(main.getByRole("link", { name: "Sign in to buy" })).toBeVisible();
  await fit(page);
  expect(backend.calls).toEqual([]);
});
