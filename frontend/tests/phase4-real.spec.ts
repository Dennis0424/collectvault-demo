import { writeFileSync } from "node:fs";
import { expect, test, type Browser, type Page, type TestInfo } from "@playwright/test";
import { fit } from "./support/auth";
import {
  cleanUp, pauseOwnListing, publishListing, register, resultOrder, sellerPath, signInWithKeyboard, signOutFromAccount,
} from "./support/marketplace";
import { fillAddress } from "./support/phase4";

// Runs against the web app on port 3000, the Phase 4 API on port 8000, local Auth, mailbox and Storage,
// with the checkout worker running. It never opens Stripe; the lead's sandbox run covers payment.
// After each test, also a failed or timed-out one, it cancels any order still open and pauses every listing it
// published, so other suites never see its listings in the marketplace.
test.skip(process.env.COLLECTVAULT_PHASE4_REAL !== "1", "Set COLLECTVAULT_PHASE4_REAL=1 with the Phase 4 API and checkout worker running.");
test.describe.configure({ timeout: 180_000 });

const amount = (value: string) => value.replace(".", "\\.");
const apiOrigin = new URL(process.env.NEXT_PUBLIC_API_ORIGIN ?? "http://127.0.0.1:8000").origin;
const checkoutRoutes = /^\/api\/v1\/(checkout$|orders\/|listings\/[^/]+\/quote$|seller\/listings\/)/;

type Seen = { actor: string; method: string; route: string; status: number; code?: string };
const seen: Seen[] = [];
let created = { listings: [] as string[], orders: new Map<string, Page>(), buyers: [] as Page[] };

// Records method, route, status and error code for checkout-related API responses. It reads a body only
// for an error envelope, so checkout URLs and addresses never reach the log.
function watch(page: Page, actor: string) {
  page.on("response", async (response) => {
    const url = new URL(response.url());
    const method = response.request().method();
    if (url.origin !== apiOrigin || method === "OPTIONS" || !checkoutRoutes.test(url.pathname)) return;
    const entry: Seen = { actor, method, route: url.pathname.replace(/[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}/gi, "{id}"), status: response.status() };
    seen.push(entry);
    const order = response.headers().location?.match(/\/api\/v1\/orders\/([0-9a-f-]{36})$/i)?.[1];
    if (method === "POST" && url.pathname === "/api/v1/checkout" && order) created.orders.set(order.toLowerCase(), page);
    if (entry.status >= 400) entry.code = await response.json().then((body) => body?.error?.code, () => undefined);
  });
}

/** Cancels the order if the buyer can still cancel it, so its hold ends and the seller can pause the listing. */
async function cancelIfOpen(buyer: Page, id: string) {
  if (buyer.isClosed()) return;
  await buyer.goto(`/orders/${id}`);
  await expect(buyer.getByRole("heading", { name: "Order details" })).toBeVisible();
  if (await buyer.getByRole("button", { name: "Cancel order" }).isVisible()) await cancelOrder(buyer);
}

test.beforeEach(({ page }) => {
  seen.length = 0;
  created = { listings: [], orders: new Map(), buyers: [] };
  watch(page, "seller");
});

test.afterEach(async ({ page }, testInfo) => {
  testInfo.setTimeout(testInfo.timeout + 120_000);
  try {
    await cleanUp([
      ...[...created.orders].map(([id, buyer]) => () => cancelIfOpen(buyer, id)),
      ...created.listings.map((id) => () => pauseOwnListing(page, id)),
    ]);
  } finally {
    for (const buyer of created.buyers) await buyer.context().close();
    await new Promise((resolve) => setTimeout(resolve, 250));
    writeFileSync(testInfo.outputPath("published.json"), JSON.stringify(created.listings));
    writeFileSync(testInfo.outputPath("api-codes.json"), JSON.stringify(seen, null, 1));
    console.log(seen.map((entry) => `${entry.actor} ${entry.method} ${entry.route} ${entry.status}${entry.code ? ` ${entry.code}` : ""}`).join("\n"));
  }
});

async function secondPage(browser: Browser, testInfo: TestInfo) {
  const context = await browser.newContext({ baseURL: testInfo.project.use.baseURL, viewport: testInfo.project.use.viewport });
  const page = await context.newPage();
  created.buyers.push(page);
  watch(page, "buyer");
  return page;
}

async function cancelOrder(page: Page) {
  await page.getByRole("button", { name: "Cancel order" }).press("Enter");
  await page.getByRole("button", { name: "Yes, cancel order" }).press("Enter");
  await expect(page.getByText(/Cancellation requested|already cancelled/)).toBeVisible();
}

test("real API: buy action, a real hold, read-only seller editor and buyer cancellation", async ({ page, browser, request }, testInfo) => {
  await register(page, request);
  const id = await publishListing(page, "Phase 4 real hold", "21.40", created.listings);
  const listingPath = `/listings/${id}`;
  await page.goto(listingPath);
  await expect(page.getByRole("heading", { name: "Your listing" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Buy this card" })).toHaveCount(0);
  const sellerQuote = page.waitForResponse((response) => new URL(response.url()).pathname === `/api/v1/listings/${id}/quote`);
  await page.goto(`/checkout/${id}`);
  const refused = await sellerQuote;
  expect(refused.status()).toBe(403);
  expect((await refused.json()).error.code).toBe("SELF_PURCHASE");
  await expect(page.getByRole("heading", { name: "This is your listing" })).toBeVisible();
  await expect(page.getByRole("button", { name: /^Reserve for/ })).toHaveCount(0);

  const buyer = await secondPage(browser, testInfo);
  const buyerEmail = await register(buyer, request);
  await signOutFromAccount(buyer);
  await buyer.goto(listingPath);
  await buyer.getByRole("link", { name: "Sign in to buy" }).press("Enter");
  await signInWithKeyboard(buyer, buyerEmail);
  await expect(buyer).toHaveURL(listingPath);
  await buyer.getByRole("link", { name: "Buy this card" }).press("Enter");
  await expect(buyer).toHaveURL(`/checkout/${id}`);
  const totals = buyer.getByLabel("Order total");
  await expect(totals).toContainText(/Subtotal\s*RM\s21\.40/);
  await expect(totals).toContainText(/Shipping \(simulated\)\s*RM\s8\.00/);
  await expect(totals).toContainText(/Total \(MYR\)\s*RM\s29\.40/);
  await fillAddress(buyer);
  await buyer.getByRole("button", { name: /^Reserve for RM\s29\.40$/ }).press("Enter");
  await expect(buyer).toHaveURL(/\/orders\/[0-9a-f-]{36}$/);
  await expect(buyer.getByRole("heading", { name: /Preparing your payment page|Ready for payment/ })).toBeVisible();
  await fit(buyer);

  await page.goto(listingPath);
  await expect(page.getByRole("heading", { name: "Unavailable" })).toBeVisible();
  const held = page.waitForResponse((response) =>
    response.request().method() === "GET" && new URL(response.url()).pathname === `/api/v1/seller/listings/${id}`);
  await page.goto(`${sellerPath}/${id}`);
  expect((await (await held).json()).availability).toBe("reserved");
  await expect(page.getByText("This listing is read-only. A buyer’s checkout is holding it.")).toBeVisible();
  await expect(page.getByRole("button", { name: /Save details|Pause listing|Upload photo/ })).toHaveCount(0);
  const marketplace = new URL("/marketplace?q=025", page.url());
  expect(await resultOrder(page, marketplace)).not.toContain(listingPath);
  await fit(page);

  await cancelOrder(buyer);
  await expect(buyer.getByRole("heading", { name: "Order cancelled" })).toBeVisible({ timeout: 120_000 });
  await expect(buyer.getByText("You cancelled this order. No payment was taken.")).toBeVisible();
  await fit(buyer);
  await page.goto(`${sellerPath}/${id}`);
  await expect(page.getByLabel("Price (MYR)")).toHaveValue("21.40");
  await expect(page.getByRole("button", { name: "Pause listing" })).toBeEnabled();
});

test("real API: a lost reservation reply is retried with the same key and body and returns the original order", async ({ page, browser, request }, testInfo) => {
  await register(page, request);
  const id = await publishListing(page, "Phase 4 real lost reply", "22.60", created.listings);
  const buyer = await secondPage(browser, testInfo);
  await register(buyer, request);
  await buyer.goto(`/checkout/${id}`);
  await fillAddress(buyer);
  const posts: { key?: string; body: unknown; status: number; order?: string }[] = [];
  await buyer.route("**/api/v1/checkout", async (route) => {
    const sent = route.request();
    if (sent.method() !== "POST") return route.continue();
    const response = await route.fetch({ maxRetries: 0 });
    const body = await response.json();
    posts.push({ key: sent.headers()["idempotency-key"], body: sent.postDataJSON(), status: response.status(), order: body.id });
    // The browser never sees the first reply, so record its order here for cleanup.
    if (typeof body.id === "string") created.orders.set(body.id.toLowerCase(), buyer);
    if (posts.length === 1) return route.abort("failed");
    return route.fulfill({ response });
  });
  await buyer.getByRole("button", { name: new RegExp(`^Reserve for RM\\s${amount("30.60")}$`) }).press("Enter");
  await expect(buyer.getByRole("heading", { name: "Your reservation isn’t confirmed yet" })).toBeVisible();
  await buyer.reload();
  await buyer.getByRole("button", { name: "Retry reservation" }).press("Enter");
  await expect(buyer).toHaveURL(/\/orders\/[0-9a-f-]{36}$/);
  const [first, retry] = posts;
  expect(posts.map((post) => post.status)).toEqual([202, 200]);
  expect(retry.key).toBe(first.key);
  expect(retry.body).toEqual(first.body);
  expect(retry.order).toBe(first.order);
  expect(new URL(buyer.url()).pathname).toBe(`/orders/${first.order}`);
  await cancelOrder(buyer);
});

test("real API: a seller price change returns QUOTE_CHANGED and the buyer reconfirms", async ({ page, browser, request }, testInfo) => {
  await register(page, request);
  const id = await publishListing(page, "Phase 4 real changed quote", "23.10", created.listings);
  const buyer = await secondPage(browser, testInfo);
  await register(buyer, request);
  await buyer.goto(`/checkout/${id}`);
  await expect(buyer.getByLabel("Order total")).toContainText(/Total \(MYR\)\s*RM\s31\.10/);
  await fillAddress(buyer);

  await page.goto(`${sellerPath}/${id}`);
  await page.getByLabel("Price (MYR)").fill("24.10");
  await page.getByRole("button", { name: "Save details" }).press("Enter");
  await expect(page.getByText("Listing details saved.")).toBeVisible();

  await buyer.getByRole("button", { name: /^Reserve for RM\s31\.10$/ }).press("Enter");
  await expect(buyer.getByRole("heading", { name: "The listing changed" })).toBeVisible();
  await expect(buyer.locator("main").getByRole("alert").filter({ hasText: "The total was" })).toContainText(/RM\s31\.10 and is now RM\s32\.10/);
  const updated = buyer.getByRole("button", { name: /^Reserve for RM\s32\.10$/ });
  await expect(updated).toBeDisabled();
  await buyer.getByRole("button", { name: /^Accept updated total/ }).press("Enter");
  await updated.press("Enter");
  await expect(buyer).toHaveURL(/\/orders\/[0-9a-f-]{36}$/);
  await expect(buyer.getByLabel("Order total")).toContainText(/Total \(MYR\)\s*RM\s32\.10/);
  await cancelOrder(buyer);
});
