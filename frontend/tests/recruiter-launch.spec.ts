import { useFormWithKeyboard } from "./support/auth";
import { signIn, signInAt } from "./support/phase4";
import { accounts, expect, fit, listingId, test } from "./support/phase5";

test.skip(process.env.COLLECTVAULT_RECRUITER_DEMO !== "1", "Set COLLECTVAULT_RECRUITER_DEMO=1 for the controlled recruiter demo checks.");

const signupClosed = process.env.NEXT_PUBLIC_COLLECTVAULT_SIGNUP_CLOSED === "true";
const checkoutPaused = process.env.NEXT_PUBLIC_COLLECTVAULT_CHECKOUT_PAUSED === "true";
const invitation = "Accounts are by invitation on this demo. You can browse without an account.";
const buyingPaused = "Buying is switched off on this demo.";

test("Auth declining sign-up switches to the same invitation message", async ({ page }) => {
  test.skip(signupClosed, "Run against the default build to exercise the provider refusal.");
  await page.goto("/sign-up");
  await page.route((url) => url.pathname === "/auth/v1/signup", async (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    await route.fulfill({
      status: 422,
      headers: { "access-control-allow-origin": new URL(page.url()).origin },
      json: { code: 422, error_code: "signup_disabled", msg: "Signups not allowed for this instance" },
    });
  });
  const signupResponse = page.waitForResponse((response) => new URL(response.url()).pathname === "/auth/v1/signup"
    && response.request().method() === "POST");
  await useFormWithKeyboard(page, "Create account", accounts.buyer.email);
  expect((await signupResponse).status()).toBe(422);
  const main = page.getByRole("main");
  await expect(main.getByRole("alert")).toHaveText(invitation);
  await expect(main.getByLabel("Email address")).toHaveCount(0);
  await expect(main.getByRole("link", { name: "Browse marketplace" })).toHaveAttribute("href", "/marketplace");
  await fit(page);
});

test("closed sign-up points guests to browsing without contacting Auth", async ({ page }) => {
  test.skip(!signupClosed, "Build with NEXT_PUBLIC_COLLECTVAULT_SIGNUP_CLOSED=true.");
  const authRequests: string[] = [];
  page.on("request", (request) => {
    const path = new URL(request.url()).pathname;
    if (path.startsWith("/auth/v1/")) authRequests.push(path);
  });
  const main = page.getByRole("main");
  for (const path of ["/", "/sign-in", "/sign-up"]) {
    await page.goto(path);
    await expect(main.getByText(invitation, { exact: true })).toBeVisible();
    await expect(main.getByRole("link", { name: "Browse marketplace", exact: true })).toHaveAttribute("href", "/marketplace");
    await expect(main.locator('a[href="/sign-up"]')).toHaveCount(0);
    await fit(page);
  }
  await expect(main.getByRole("heading", { name: "Accounts by invitation" })).toBeVisible();
  await expect(main.getByLabel("Email address")).toHaveCount(0);
  await expect(main.getByRole("button", { name: /Create account/i })).toHaveCount(0);
  await main.getByRole("link", { name: "Browse marketplace", exact: true }).press("Enter");
  await expect(main.getByRole("link", { name: /^Pikachu/ })).toBeVisible();
  expect(authRequests).toEqual([]);

  await page.goto("/sign-up");
  await main.getByRole("link", { name: "Sign in", exact: true }).press("Enter");
  await signIn(page, "buyer");
  await expect(main.getByTestId("account-id")).toHaveText(accounts.buyer.id);
});

test("paused checkout keeps the marketplace readable and removes invitations to pay", async ({ page, backend }) => {
  test.skip(!checkoutPaused, "Build with NEXT_PUBLIC_COLLECTVAULT_CHECKOUT_PAUSED=true.");
  const order = backend.addOrder();
  const main = page.getByRole("main");
  const listingPath = `/listings/${listingId}`;
  await page.goto("/marketplace");
  const banner = page.getByRole("banner");
  await expect(banner.getByText(buyingPaused, { exact: false })).toBeVisible();
  await expect(banner).not.toContainText("Checkout uses test payments");
  await expect(page.locator('meta[name="description"]')).toHaveAttribute("content",
    "Browse demo trading-card listings without an account. Buying is switched off on this demo.");
  await fit(page);
  await main.getByRole("link", { name: /^Pikachu/ }).press("Enter");
  await expect(page).toHaveURL(listingPath);
  await expect(main.getByRole("heading", { name: "Pikachu", exact: true })).toBeVisible();
  await expect(main.getByText(buyingPaused, { exact: true })).toBeVisible();
  await expect(main.getByRole("link", { name: "Sign in to buy" })).toHaveCount(0);
  await fit(page);

  await signInAt(page, "buyer", listingPath);
  await expect(main.getByText(buyingPaused, { exact: true })).toBeVisible();
  await expect(main.getByRole("link", { name: "Buy this card" })).toHaveCount(0);
  await page.goto(`/checkout/${listingId}`);
  await expect(main.getByText(buyingPaused, { exact: true })).toBeVisible();
  await expect(main.getByRole("button", { name: "Reserve" })).toHaveCount(0);
  expect(backend.callsTo("quote")).toHaveLength(0);
  expect(backend.callsTo("checkout")).toHaveLength(0);
  await fit(page);

  await page.goto("/orders");
  await expect(main.getByRole("link", { name: /Pikachu/ })).toBeVisible();
  await expect(main.getByRole("link", { name: "Resume checkout" })).toHaveCount(0);
  await page.goto(`/orders/${order.id}`);
  await expect(main.getByRole("heading", { name: "Payment paused" })).toBeVisible();
  await expect(main.getByText(buyingPaused, { exact: true })).toBeVisible();
  await expect(main.getByRole("button", { name: "Cancel order" })).toBeVisible();
  await expect(main.getByRole("button", { name: /Pay with Stripe|Return to the payment page/ })).toHaveCount(0);
  expect(backend.stripeVisits).toEqual([]);
  await fit(page);
});
