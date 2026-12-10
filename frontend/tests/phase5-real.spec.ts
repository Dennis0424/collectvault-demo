import { writeFileSync } from "node:fs";
import { expect, test, type Browser, type Page, type TestInfo } from "@playwright/test";
import { fit } from "./support/auth";
import { cleanUp, pauseOwnListing, publishListing, register, signOutFromAccount } from "./support/marketplace";
import { fillAddress } from "./support/phase4";
import { capture } from "./support/phase5";
import type { components } from "../src/lib/api/generated/schema";

// Runs against the web app (port 3000 unless the config's baseURL is changed), the Phase 5 API on port 8000, local
// Auth, mailbox and Storage, with the checkout worker running. It never opens Stripe. After each test, also a failed
// or timed-out one, it cancels any order it opened and pauses every listing it published.
//
// Shipping uses one confirmed order per viewport. The last two fixture orders are reserved for read-only checks.
//   COLLECTVAULT_PHASE5_ORDER_IDS         eight confirmed order IDs, separated by commas
//   COLLECTVAULT_PHASE5_SELLER_EMAIL      its seller's synthetic account, and COLLECTVAULT_PHASE5_SELLER_PASSWORD
//   COLLECTVAULT_PHASE5_BUYER_EMAIL       its buyer's synthetic account, and COLLECTVAULT_PHASE5_BUYER_PASSWORD
// Passwords are typed into the sign-in form only; they are never logged or written to a file.
test.skip(process.env.COLLECTVAULT_PHASE5_REAL !== "1", "Set COLLECTVAULT_PHASE5_REAL=1 with the Phase 5 API and checkout worker running.");
test.describe.configure({ timeout: 180_000 });

const apiOrigin = new URL(process.env.NEXT_PUBLIC_API_ORIGIN ?? "http://127.0.0.1:8000").origin;
const orderRoutes = /^\/api\/v1\/(me$|checkout$|orders($|\/)|seller\/orders$)/;
const uuid = /[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}/gi;
const orderIds = process.env.COLLECTVAULT_PHASE5_ORDER_IDS?.split(",").map((id) => id.trim().toLowerCase()) ?? [];
const seller = { email: process.env.COLLECTVAULT_PHASE5_SELLER_EMAIL, password: process.env.COLLECTVAULT_PHASE5_SELLER_PASSWORD };
const buyerAccount = { email: process.env.COLLECTVAULT_PHASE5_BUYER_EMAIL, password: process.env.COLLECTVAULT_PHASE5_BUYER_PASSWORD };
const privateValues = [seller.email, seller.password, buyerAccount.email, buyerAccount.password].filter(
  (value): value is string => Boolean(value),
);

function requireOrderFixtures() {
  if (new Set(orderIds).size !== 8 || orderIds.length !== 8 || orderIds.some((id) => !/^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(id))
    || privateValues.length !== 4) {
    throw new Error("Supply eight distinct order IDs and both synthetic logins in .local/phase5-real.env.");
  }
}

type Seen = { actor: string; method: string; route: string; status: number; code?: string };
const seen: Seen[] = [];
let created = { listings: [] as string[], orders: new Map<string, Page>(), others: [] as Page[] };

// Records method, route, status and error code for order responses. It reads a body only for an error envelope,
// so checkout URLs, addresses and tracking references never reach the log.
function watch(page: Page, actor: string) {
  page.on("response", async (response) => {
    const url = new URL(response.url());
    const method = response.request().method();
    if (url.origin !== apiOrigin || method === "OPTIONS" || !orderRoutes.test(url.pathname)) return;
    const entry: Seen = { actor, method, route: url.pathname.replace(uuid, "{id}"), status: response.status() };
    seen.push(entry);
    const order = response.headers().location?.match(/\/api\/v1\/orders\/([0-9a-f-]{36})$/i)?.[1];
    if (method === "POST" && url.pathname === "/api/v1/checkout" && order) created.orders.set(order.toLowerCase(), page);
    if (entry.status >= 400) entry.code = await response.json().then((body) => body?.error?.code, () => undefined);
  });
}

async function cancelOrder(page: Page) {
  await page.getByRole("button", { name: "Cancel order" }).press("Enter");
  await page.getByRole("button", { name: "Yes, cancel order" }).press("Enter");
  await expect(page.getByText(/Cancellation requested|already cancelled/)).toBeVisible();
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
  created = { listings: [], orders: new Map(), others: [] };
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
    for (const other of created.others) await other.context().close();
    writeFileSync(testInfo.outputPath("published.json"), JSON.stringify(created.listings));
    writeFileSync(testInfo.outputPath("api-codes.json"), JSON.stringify(seen, null, 1));
    console.log(seen.map((entry) => `${entry.actor} ${entry.method} ${entry.route} ${entry.status}${entry.code ? ` ${entry.code}` : ""}`).join("\n"));
  }
});

async function secondPage(browser: Browser, testInfo: TestInfo, actor: string) {
  const context = await browser.newContext({ baseURL: testInfo.project.use.baseURL, viewport: testInfo.project.use.viewport });
  const page = await context.newPage();
  created.others.push(page);
  watch(page, actor);
  return page;
}

function rows(page: Page, region: "Your purchases" | "Your sales") {
  return page.getByRole("region", { name: region }).getByRole("article");
}

/** Signs in with a supplied synthetic account. The password goes only into the form. */
async function signInWithPassword(page: Page, path: string, account: typeof seller) {
  await page.goto(`/sign-in?next=${encodeURIComponent(path)}`);
  await page.getByLabel("Email address").focus();
  await page.keyboard.insertText(account.email!);
  await page.keyboard.press("Tab");
  await page.keyboard.insertText(account.password!);
  await page.keyboard.press("Tab");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(path);
}

test("real API: a buyer's history shows a pending order, resumes it and shows it cancelled, and only the buyer sees it", async ({ page, browser, request }, testInfo) => {
  await register(page, request);
  const id = await publishListing(page, "Phase 5 real history", "21.70", created.listings);
  await page.goto("/account");
  const displayName = page.getByLabel("Display name", { exact: true });
  await expect(displayName).toBeVisible();
  await displayName.fill("  Phase 5 Test Seller  ");
  await displayName.press("Tab");
  await expect(page.getByRole("button", { name: "Save name" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("status").filter({ hasText: "Saved." })).toContainText("Phase 5 Test Seller");
  await page.reload();
  await expect(displayName).toHaveValue("Phase 5 Test Seller");

  const buyer = await secondPage(browser, testInfo, "buyer");
  await register(buyer, request);
  await buyer.goto(`/listings/${id}`);
  await expect(buyer.locator("dt", { hasText: /^Seller$/ }).locator("+ dd")).toHaveText("Phase 5 Test Seller");
  await buyer.goto("/orders");
  await expect(buyer.getByText("You haven’t reserved or bought any cards yet.")).toBeVisible();
  await buyer.goto(`/checkout/${id}`);
  await fillAddress(buyer);
  await buyer.getByRole("button", { name: /^Reserve for RM\s29\.70$/ }).press("Enter");
  await expect(buyer).toHaveURL(/\/orders\/[0-9a-f-]{36}$/);
  const orderId = new URL(buyer.url()).pathname.split("/").pop()!;

  await buyer.goto("/orders");
  const purchases = rows(buyer, "Your purchases");
  await expect(purchases).toHaveCount(1);
  await expect(purchases.nth(0).locator("dd").nth(1)).toHaveText(/^RM\s29\.70$/);
  await expect(purchases.nth(0).locator("dd").nth(2)).toHaveText("Pending payment");
  await expect(purchases.nth(0).locator("dd").nth(3)).toHaveText("Not applicable");
  await expect(buyer.locator("main")).not.toContainText(/Demo Street|Demo Buyer/);
  await fit(buyer);
  await purchases.nth(0).getByRole("link", { name: "Resume checkout" }).press("Enter");
  await expect(buyer).toHaveURL(`/orders/${orderId}`);
  await expect(buyer.getByRole("heading", { name: /Preparing your payment page|Ready for payment/ })).toBeVisible();

  // The seller of an unpaid order sees no sale, and neither page shows the order.
  await page.goto("/seller/orders");
  await expect(page.getByText("You have no confirmed sales yet.")).toBeVisible();
  await page.goto(`/seller/orders/${orderId}`);
  await expect(page.getByRole("heading", { name: "Sale not found" })).toBeVisible();
  await page.goto(`/orders/${orderId}`);
  await expect(page.getByRole("heading", { name: "Order not found" })).toBeVisible();
  await expect(page.locator("main")).not.toContainText(/Demo Street|Demo Buyer/);

  // A member who is neither party sees neither page.
  const stranger = await secondPage(browser, testInfo, "stranger");
  await register(stranger, request);
  await stranger.goto(`/orders/${orderId}`);
  await expect(stranger.getByRole("heading", { name: "Order not found" })).toBeVisible();
  await stranger.goto(`/seller/orders/${orderId}`);
  await expect(stranger.getByRole("heading", { name: "Sale not found" })).toBeVisible();
  await expect(stranger.locator("main")).not.toContainText(/Demo Street|Demo Buyer/);

  await cancelOrder(buyer);
  await expect(buyer.getByRole("heading", { name: "Order cancelled" })).toBeVisible({ timeout: 120_000 });
  await buyer.goto("/orders");
  await expect(purchases.nth(0).locator("dd").nth(2)).toHaveText("Cancelled · you cancelled it");
  await expect(buyer.getByRole("link", { name: "Resume checkout" })).toHaveCount(0);
  await fit(buyer);
  expect(seen.filter((entry) => entry.route === "/api/v1/orders/{id}/ship")).toEqual([]);
});

test("real API: a new member's purchase and sales lists are empty, and sign-out clears them", async ({ page, request }) => {
  await register(page, request);
  await page.goto("/orders");
  await expect(page.getByText("You haven’t reserved or bought any cards yet.")).toBeVisible();
  await page.goto("/seller/orders");
  await expect(page.getByText("You have no confirmed sales yet.")).toBeVisible();
  await fit(page);
  await signOutFromAccount(page);
  await page.goto("/seller/orders");
  await expect(page.getByRole("link", { name: "Sign in to view your sales" })).toBeVisible();
  const lists = seen.filter((entry) => entry.method === "GET" && ["/api/v1/orders", "/api/v1/seller/orders"].includes(entry.route));
  expect(lists.map((entry) => entry.status)).toEqual([200, 200]);
});

test("real API: the seller ships a confirmed sale once and the buyer sees the shipment", async ({ page, browser }, testInfo) => {
  requireOrderFixtures();
  const pair = Number(process.env.COLLECTVAULT_PHASE5_SHIP_PAIR ?? 0);
  if (![0, 1, 2].includes(pair)) throw new Error("Choose ship fixture pair 0, 1 or 2.");
  const orderId = orderIds[pair * 2 + (testInfo.project.name === "360px" ? 0 : 1)];
  const reference = `DEMO-P5-${Date.now().toString(36).toUpperCase()}`;
  const salePath = `/seller/orders/${orderId}`;

  await signInWithPassword(page, "/seller/orders", seller);
  const sale = rows(page, "Your sales").filter({ has: page.locator(`a[href="${salePath}"]`) });
  await expect(sale).toHaveCount(1);
  await expect(sale.locator("dd").nth(3)).toHaveText("Not shipped yet (simulated)");

  // A second tab keeps the form open so a different reference can be sent after the first one is saved.
  const stale = await page.context().newPage();
  watch(stale, "seller-second-tab");
  await stale.goto(salePath);
  await expect(stale.getByRole("heading", { name: "Ready to ship" })).toBeVisible();

  await page.goto(`/orders/${orderId}`);
  await expect(page).toHaveURL(salePath);
  await expect(page.getByRole("heading", { name: "Ready to ship" })).toBeVisible();
  await fit(page);
  const shipPath = `/api/v1/orders/${orderId}/ship`;
  let shippedAt: string | null = null;
  await page.route(`**${shipPath}`, async (route) => {
    const response = await route.fetch({ maxRetries: 0 });
    console.log(`First ship request ${orderId}: HTTP ${response.status()}`);
    expect(response.status()).toBe(200);
    const order: components["schemas"]["OrderDetail"] = await response.json();
    expect(order.id).toBe(orderId);
    expect(order.fulfilment_status).toBe("shipped");
    expect(order.tracking_reference).toBe(reference);
    shippedAt = order.shipped_at;
    return route.abort("failed");
  }, { times: 1 });
  await page.getByLabel("Tracking reference (optional, demo)").fill(`  ${reference}  `);
  await page.getByRole("button", { name: "Mark as shipped" }).press("Enter");
  const retry = page.getByRole("button", { name: "Send again with the same reference" });
  await expect(retry).toBeVisible();
  const replay = page.waitForResponse((response) => response.request().method() === "POST" && new URL(response.url()).pathname === shipPath);
  await retry.press("Enter");
  const reply = await replay;
  expect(reply.status()).toBe(200);
  const replayed: components["schemas"]["OrderDetail"] = await reply.json();
  expect(replayed.id).toBe(orderId);
  expect(replayed.tracking_reference).toBe(reference);
  expect(shippedAt).toBeTruthy();
  expect(replayed.shipped_at).toBe(shippedAt);
  await expect(page.getByText(`Marked as shipped with tracking reference ${reference}.`)).toBeVisible();
  await expect(page.getByLabel("Tracking reference (optional, demo)")).toHaveCount(0);

  await stale.getByLabel("Tracking reference (optional, demo)").fill(`${reference}-B`);
  await stale.getByRole("button", { name: "Mark as shipped" }).press("Enter");
  await expect(stale.getByText("This sale was already marked shipped with a different tracking reference, so nothing changed.", { exact: false })).toBeVisible();
  await expect(stale.locator("dt", { hasText: "Tracking reference (demo)" }).locator("+ dd")).toHaveText(reference);
  await stale.close();
  await page.goto("/seller/orders");
  await expect(sale.locator("dd").nth(3)).toHaveText("Shipped (simulated)");

  const buyer = await secondPage(browser, testInfo, "buyer");
  await signInWithPassword(buyer, "/orders", buyerAccount);
  const purchase = rows(buyer, "Your purchases").filter({ has: buyer.locator(`a[href="/orders/${orderId}"]`) });
  await expect(purchase.locator("dd").nth(3)).toHaveText("Shipped (simulated)");
  await purchase.getByRole("link").press("Enter");
  await expect(buyer).toHaveURL(`/orders/${orderId}`);
  await expect(buyer.getByRole("heading", { name: "Shipped", exact: true })).toBeVisible();
  await expect(buyer.locator("dt", { hasText: "Tracking reference (demo)" }).locator("+ dd")).toHaveText(reference);
  await fit(buyer);
  await buyer.goto(salePath);
  await expect(buyer).toHaveURL(`/orders/${orderId}`);

  const ships = seen.filter((entry) => entry.route === "/api/v1/orders/{id}/ship").map((entry) => `${entry.status}${entry.code ? ` ${entry.code}` : ""}`);
  expect(ships).toEqual(["200", "409 INVALID_STATE"]);
});

test("real API CV-10: eight pages fit and captures cover delivery details", async ({ page, browser }, testInfo) => {
  requireOrderFixtures();
  const orderId = orderIds[7];
  const save = (view: Page, name: string) => capture(view, testInfo, name, privateValues);

  await page.goto("/catalog");
  await expect(page.getByRole("heading", { name: "Catalogue" })).toBeVisible();
  await expect(page.getByRole("region", { name: "Printings" }).locator('a[href^="/catalog/variants/"]').first()).toBeVisible();
  await save(page, "catalogue");

  await page.goto("/marketplace");
  await page.getByRole("region", { name: "Available listings" }).locator('a[href^="/listings/"]').first().press("Enter");
  await expect(page.getByRole("region", { name: "Seller photos" })).toBeVisible();
  await expect(page.locator("dt", { hasText: /^Seller$/ }).locator("+ dd")).toBeVisible();
  await save(page, "listing");

  await signInWithPassword(page, "/seller/orders", seller);
  await expect(rows(page, "Your sales").filter({ has: page.locator(`a[href="/seller/orders/${orderId}"]`) })).toBeVisible();
  await save(page, "seller-orders");
  await page.goto(`/seller/orders/${orderId}`);
  await expect(page.getByRole("heading", { name: "Ready to ship" })).toBeVisible();
  await expect(page.locator("[data-delivery-details]")).toBeVisible();
  await save(page, "seller-order-detail");

  await page.goto("/account");
  await expect(page.getByLabel("Display name", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Save name" })).toBeVisible();
  await save(page, "account");

  const buyer = await secondPage(browser, testInfo, "buyer");
  await signInWithPassword(buyer, "/vault", buyerAccount);
  await expect(buyer.getByLabel("Vault totals")).toBeVisible();
  const copies = buyer.getByRole("region", { name: "Your copies" });
  await expect(copies.locator(".vault-list").or(copies.getByText(/Your vault is empty/))).toBeVisible();
  await save(buyer, "vault");

  await buyer.goto("/orders");
  await expect(rows(buyer, "Your purchases").filter({ has: buyer.locator(`a[href="/orders/${orderId}"]`) })).toBeVisible();
  await save(buyer, "orders");

  // The order was confirmed through the lead's sandbox checkout. Open its return destination directly.
  await buyer.goto(`/orders/${orderId}`);
  await expect(buyer.getByRole("heading", { name: "Payment confirmed" })).toBeVisible();
  await expect(buyer.locator("[data-delivery-details]")).toBeVisible();
  await save(buyer, "checkout-return-confirmed");
});
