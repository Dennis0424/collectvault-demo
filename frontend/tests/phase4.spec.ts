import type { Locator, Page } from "@playwright/test";
import { fit } from "./support/auth";
import {
  accounts, expect, expectFocusRing, fillAddress, hide, listingId, signIn, signInAt, signOut, storageText, storedCheckoutKeys,
  test, type ControlledBackend,
} from "./support/phase4";

// Controlled responses for FastAPI, Supabase Auth and Stripe. See tests/support/phase4.ts.
test.skip(process.env.COLLECTVAULT_PHASE4 !== "1", "Set COLLECTVAULT_PHASE4=1 for the controlled Phase 4 checks.");

const uuidV4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const checkoutPath = `/checkout/${listingId}`;
const listingPath = `/listings/${listingId}`;
const expectedBody = {
  listing_id: listingId,
  expected_listing_version: 4,
  expected_total_minor: 85800,
  shipping_address: {
    recipient_name: "Demo Buyer", line1: "01 Demo Street", line2: "Unit 9 Example Block", city: "Demo City",
    state: "Selangor", postal_code: "40000", country: "MY",
  },
};

async function tabTo(page: Page, target: Locator, limit = 45) {
  for (let step = 0; step < limit; step++) {
    if (await target.evaluate((element) => element === document.activeElement)) {
      await expectFocusRing(page);
      return;
    }
    await page.keyboard.press("Tab");
    await expectFocusRing(page);
  }
  throw new Error("The control could not be reached with Tab.");
}

function reserveButton(page: Page, total = "858.00") {
  return page.getByRole("button", { name: new RegExp(`^Reserve for RM\\s${total.replace(".", "\\.")}$`) });
}

async function reserve(page: Page, total?: string) {
  await reserveButton(page, total).press("Enter");
}

function orderIdFrom(page: Page) {
  return new URL(page.url()).pathname.split("/").pop()!;
}

async function waitForOrderPage(page: Page, backend: ControlledBackend) {
  await expect(page).toHaveURL(/\/orders\/[0-9a-f-]{36}$/);
  const id = orderIdFrom(page);
  expect(backend.orders.has(id)).toBe(true);
  return id;
}

test("listing buy action: a guest returns after sign-in, the seller gets none and a reserved card is unavailable", async ({ page, backend }) => {
  await page.goto(listingPath);
  await expect(page.getByRole("heading", { name: "Pikachu" })).toBeVisible();
  const signInToBuy = page.getByRole("link", { name: "Sign in to buy" });
  await expect(signInToBuy).toBeVisible();
  await expect(page.getByRole("link", { name: "Buy this card" })).toHaveCount(0);
  await fit(page);
  await signInToBuy.press("Enter");
  await signIn(page, "buyer");
  await expect(page).toHaveURL(listingPath);
  const buy = page.getByRole("link", { name: "Buy this card" });
  await expect(buy).toHaveAttribute("href", checkoutPath);
  expect(backend.callsTo("seller-get").map((call) => call.account)).toEqual(["buyer"]);
  await fit(page);

  await signOut(page);
  await signInAt(page, "seller", listingPath);
  await expect(page.getByRole("heading", { name: "Your listing" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Manage this listing" })).toHaveAttribute("href", `/seller/listings/${listingId}`);
  await expect(page.getByRole("link", { name: "Buy this card" })).toHaveCount(0);
  await fit(page);
  await page.goto(checkoutPath);
  await expect(page.getByRole("heading", { name: "This is your listing" })).toBeVisible();
  await expect(page.getByRole("button", { name: /Reserve/ })).toHaveCount(0);

  backend.listing().availability = "reserved";
  await page.goto(listingPath);
  await expect(page.getByRole("heading", { name: "Unavailable" })).toBeVisible();
  await expect(page.getByText("Reserved", { exact: true }).filter({ visible: true })).toBeVisible();
  await expect(page.getByRole("link", { name: /Buy this card|Sign in to buy|Manage this listing/ })).toHaveCount(0);
  await signOut(page);
  await page.goto(listingPath);
  await expect(page.getByRole("heading", { name: "Unavailable" })).toBeVisible();
  await expect(page.getByRole("link", { name: /Buy this card|Sign in to buy/ })).toHaveCount(0);
  await fit(page);
  expect(backend.ssrReads.filter((read) => read.endsWith(listingId)).length).toBeGreaterThanOrEqual(4);
});

test("keyboard-only buyer goes from review through address errors to the order status and payment", async ({ page, backend }, testInfo) => {
  await signInAt(page, "buyer", listingPath);
  await tabTo(page, page.getByRole("link", { name: "Buy this card" }));
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(checkoutPath);

  const review = page.getByRole("region", { name: "Review your card" });
  for (const text of ["Pikachu", "Synthetic Demo Set", "#025", "Reverse holo", "Near Mint", "English"]) {
    await expect(review).toContainText(text);
  }
  const totals = page.getByLabel("Order total");
  await expect(totals).toContainText(/Subtotal\s*RM\s850\.00/);
  await expect(totals).toContainText(/Shipping \(simulated\)\s*RM\s8\.00/);
  await expect(totals).toContainText(/Tax\s*RM\s0\.00/);
  await expect(totals).toContainText(/Total \(MYR\)\s*RM\s858\.00/);
  await expect(page.getByRole("heading", { name: "Demo checkout · use made-up details" })).toBeVisible();
  await expect(page.getByText("Use made-up details only.")).toBeVisible();
  await fit(page);

  await tabTo(page, reserveButton(page));
  await page.keyboard.press("Enter");
  const recipient = page.getByLabel("Recipient name");
  await expect(recipient).toBeFocused();
  await expectFocusRing(page);
  await expect(recipient).toHaveAttribute("aria-invalid", "true");
  await expect(page.getByText("Enter a made-up recipient name.")).toBeVisible();
  await expect(page.getByText("Choose a Malaysian state or federal territory.")).toBeVisible();
  await expect(page.getByText("Enter a 5-digit Malaysian postcode, for example 40000.")).toBeVisible();
  expect(backend.callsTo("checkout")).toHaveLength(0);
  await fit(page);
  await page.screenshot({ path: testInfo.outputPath("checkout-review-errors.png"), fullPage: true });

  await page.keyboard.insertText("Demo Buyer");
  await page.keyboard.press("Tab");
  await expect(page.getByLabel("Address line 1")).toBeFocused();
  await page.keyboard.insertText("01 Demo Street");
  await page.keyboard.press("Tab");
  await page.keyboard.insertText("Unit 9 Example Block");
  await page.keyboard.press("Tab");
  await page.keyboard.insertText("Demo City");
  await page.keyboard.press("Tab");
  const state = page.getByLabel("State or federal territory");
  await expect(state).toBeFocused();
  await page.keyboard.type("Sel");
  await expect(state).toHaveValue("Selangor");
  await page.keyboard.press("Tab");
  await expect(page.getByLabel("Postcode")).toBeFocused();
  await page.keyboard.insertText("4000");
  await page.keyboard.press("Tab");
  await expect(reserveButton(page)).toBeFocused();
  await expectFocusRing(page);
  await page.keyboard.press("Enter");
  await expect(page.getByLabel("Postcode")).toBeFocused();
  await expect(page.getByText("Enter a 5-digit Malaysian postcode, for example 40000.")).toBeVisible();
  await expect(page.getByText("Enter a made-up recipient name.")).toHaveCount(0);
  await page.keyboard.press("End");
  await page.keyboard.insertText("0");
  await page.keyboard.press("Tab");
  await page.keyboard.press("Enter");

  const orderId = await waitForOrderPage(page, backend);
  const [post] = backend.callsTo("checkout");
  expect(post.key).toMatch(uuidV4);
  expect(post.body).toEqual(expectedBody);
  await expect(page.getByRole("heading", { name: "Preparing your payment page" })).toBeVisible();
  await expect(page.getByRole("button", { name: /Pay with Stripe/ })).toHaveCount(0);
  await fit(page);

  backend.updateOrder(orderId, { state: "ready", expires_at: "2026-12-04T06:45:00Z" });
  const pay = page.getByRole("button", { name: "Pay with Stripe (test mode)" });
  await expect(pay).toBeVisible({ timeout: 10_000 });
  await expect(page.getByText("Payment window closes")).toBeVisible();
  expect(backend.stripeVisits).toEqual([]);
  await expect(page.locator("body")).not.toContainText("checkout.stripe.com");
  expect(await page.locator("body").innerHTML()).not.toContain("checkout.stripe.com");
  expect(await storageText(page)).not.toContain("checkout.stripe.com");
  await fit(page);
  await page.screenshot({ path: testInfo.outputPath("order-ready.png"), fullPage: true });
  const reads = backend.callsTo("view").length;
  await tabTo(page, pay);
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: "Synthetic Stripe stand-in" })).toBeVisible();
  expect(backend.callsTo("view").length).toBeGreaterThan(reads);
  expect(backend.stripeVisits).toEqual([`https://checkout.stripe.com/c/pay/cs_test_phase4_${orderId.slice(0, 8)}`]);
});

test("a changed quote shows the new total and needs an explicit reconfirmation", async ({ page, backend }, testInfo) => {
  await signInAt(page, "buyer", checkoutPath);
  await expect(page.getByLabel("Order total")).toContainText(/RM\s858\.00/);
  await fillAddress(page);
  Object.assign(backend.listing(), { price_minor: 90000, version: 5 });
  await reserve(page);

  const changed = page.getByRole("heading", { name: "The listing changed" });
  await expect(changed).toBeFocused();
  await expect(page.locator("main").getByRole("alert").filter({ hasText: "The total was" })).toContainText(/RM\s858\.00 and is now RM\s908\.00/);
  await expect(page.getByLabel("Order total")).toContainText(/Total \(MYR\)\s*RM\s908\.00/);
  const updated = reserveButton(page, "908.00");
  await expect(updated).toBeDisabled();
  await expect(page.getByLabel("Recipient name")).toHaveValue("Demo Buyer");
  expect(backend.callsTo("checkout")).toHaveLength(1);
  await fit(page);
  await page.screenshot({ path: testInfo.outputPath("quote-changed.png"), fullPage: true });

  await page.getByRole("button", { name: /^Accept updated total of RM\s908\.00$/ }).press("Enter");
  await expect(updated).toBeFocused();
  await expect(page.getByText("Updated total accepted.")).toBeVisible();
  await page.keyboard.press("Enter");
  await waitForOrderPage(page, backend);
  const [first, second] = backend.callsTo("checkout");
  expect(second.key).toMatch(uuidV4);
  expect(second.key).not.toBe(first.key);
  expect(second.body).toEqual({ ...expectedBody, expected_listing_version: 5, expected_total_minor: 90800 });
});

test("a lost reservation reply survives reload and is retried with the same key and body", async ({ page, backend }, testInfo) => {
  await signInAt(page, "buyer", checkoutPath);
  await fillAddress(page);
  backend.inject("checkout", { commitThenAbort: true });
  await reserve(page);
  await expect(page.getByRole("heading", { name: "Your reservation isn’t confirmed yet" })).toBeFocused();
  await expect(page.locator("main").getByRole("alert")).toContainText("may or may not be reserved");
  expect(backend.orders.size).toBe(1);
  expect(await storedCheckoutKeys(page)).toEqual([`collectvault:checkout:${accounts.buyer.id}:${listingId}`]);

  await page.reload();
  await expect(page.getByRole("heading", { name: "Your reservation isn’t confirmed yet" })).toBeVisible();
  await expect(page.getByText("Demo Buyer")).toBeVisible();
  await expect(page.getByLabel("Total you confirmed")).toContainText(/RM\s858\.00/);
  await expect(page.getByRole("button", { name: "Retry reservation" })).toBeVisible();
  expect(backend.callsTo("checkout")).toHaveLength(1);
  await fit(page);
  await page.screenshot({ path: testInfo.outputPath("reservation-unconfirmed.png"), fullPage: true });

  await page.getByRole("button", { name: "Retry reservation" }).press("Enter");
  const orderId = await waitForOrderPage(page, backend);
  const [first, retry] = backend.callsTo("checkout");
  expect(retry.key).toBe(first.key);
  expect(retry.body).toEqual(first.body);
  expect(first.body).toEqual(expectedBody);
  expect([...backend.orders.keys()]).toEqual([orderId]);
  expect(await storedCheckoutKeys(page)).toEqual([]);
});

test("paused checkout and 429 keep the same request and honour Retry-After", async ({ page, backend }) => {
  await page.clock.install();
  await signInAt(page, "buyer", checkoutPath);
  await fillAddress(page);
  backend.paused = true;
  await reserve(page);
  await expect(page.locator("main").getByRole("alert")).toContainText("Checkout is paused or temporarily unavailable");
  await expect(page.getByText(/^Request ID [0-9a-f-]{36}$/)).toBeVisible();
  await fit(page);

  backend.paused = false;
  backend.inject("checkout", { status: 429, code: "RATE_LIMITED", headers: { "Retry-After": "20" } });
  const retry = page.getByRole("button", { name: "Retry reservation" });
  await retry.press("Enter");
  await expect(page.locator("main").getByRole("alert")).toContainText("Wait 20 seconds before trying again.");
  await expect(retry).toBeDisabled();
  await page.clock.fastForward(21_000);
  await expect(retry).toBeEnabled();
  await retry.press("Enter");
  await waitForOrderPage(page, backend);
  const posts = backend.callsTo("checkout");
  expect(posts).toHaveLength(3);
  expect(new Set(posts.map((post) => post.key)).size).toBe(1);
  for (const post of posts) expect(post.body).toEqual(expectedBody);
});

test("definitive rejections give a recovery path and a fresh key: field errors, self-purchase, unavailable and reused key", async ({ page, backend }) => {
  await signInAt(page, "buyer", checkoutPath);
  await fillAddress(page);
  // The API reports field paths as dotted strings, for example body.shipping_address.city.
  backend.inject("checkout", {
    status: 422, code: "VALIDATION_FAILED",
    details: { fields: [{ path: "body.shipping_address.city", message: "Use a synthetic city name" }] },
  });
  await reserve(page);
  const city = page.getByLabel("City or town");
  await expect(city).toBeFocused();
  await expect(city).toHaveAttribute("aria-invalid", "true");
  await expect(page.getByText("Check this field: Use a synthetic city name")).toBeVisible();
  await expect(page.locator("main").getByText("Correct the highlighted fields and reserve again.")).toBeVisible();
  expect(await storedCheckoutKeys(page)).toEqual([]);
  await fit(page);

  backend.inject("checkout", { status: 403, code: "SELF_PURCHASE" });
  await reserve(page);
  await expect(page.getByRole("heading", { name: "This is your listing" })).toBeFocused();
  await expect(page.getByRole("link", { name: "Manage this listing" })).toBeVisible();
  expect(await storedCheckoutKeys(page)).toEqual([]);
  await fit(page);

  await page.goto(checkoutPath);
  await fillAddress(page);
  backend.listing().availability = "reserved";
  await reserve(page);
  await expect(page.getByRole("heading", { name: "This card is no longer available" })).toBeFocused();
  await expect(page.getByRole("link", { name: "Browse the marketplace" })).toBeVisible();
  await expect(page.getByRole("button", { name: /Retry|Load the latest price/ })).toHaveCount(0);
  expect(await storedCheckoutKeys(page)).toEqual([]);
  await fit(page);

  backend.listing().availability = "available";
  await page.goto(checkoutPath);
  await fillAddress(page);
  backend.inject("checkout", { status: 409, code: "IDEMPOTENCY_KEY_REUSED" });
  await reserve(page);
  await expect(page.getByRole("heading", { name: "This request can’t be sent again" })).toBeFocused();
  expect(await storedCheckoutKeys(page)).toEqual([]);
  await fit(page);
  await page.getByRole("button", { name: "Start a new checkout" }).press("Enter");
  await expect(page.getByLabel("Recipient name")).toHaveValue("Demo Buyer");
  await reserve(page);
  await waitForOrderPage(page, backend);
  const keys = backend.callsTo("checkout").map((post) => post.key);
  expect(keys).toHaveLength(5);
  expect(new Set(keys).size).toBe(5);
});

test("order status covers each checkout state, a Stripe return while pending and every closed reason", async ({ page, backend }) => {
  const order = backend.addOrder({ state: "preparing" });
  await signInAt(page, "buyer", `/orders/${order.id}`);
  await expect(page.getByRole("heading", { name: "Preparing your payment page" })).toBeVisible();
  await expect(page.getByText("Payment window closes")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Cancel order" })).toBeVisible();
  await expect(page.getByText("Demo Buyer")).toBeVisible();
  await expect(page.getByLabel("Order total")).toContainText(/Total \(MYR\)\s*RM\s858\.00/);
  await fit(page);

  backend.updateOrder(order.id, { state: "ready", expires_at: "2026-12-04T06:45:00Z" });
  await page.goto(`/orders/${order.id}?session_id=cs_test_phase4_return&redirect_status=succeeded&paid=true#paid`);
  await expect(page.getByRole("heading", { name: "Ready for payment" })).toBeVisible();
  await expect(page).toHaveURL(`/orders/${order.id}`);
  await expect(page.getByRole("heading", { name: "Payment confirmed" })).toHaveCount(0);
  await expect(page.getByText("Payment window closes")).toBeVisible();
  await fit(page);

  const transitions = [
    { patch: { state: "review" as const }, heading: "Payment being checked", cancel: true },
    { patch: { state: "closing" as const }, heading: "Payment window closing", cancel: false },
    { patch: { status: "cancelled" as const, state: "closed" as const, closed_reason: "expired" as const }, heading: "Order cancelled", cancel: false },
  ];
  for (const { patch, heading, cancel } of transitions) {
    backend.updateOrder(order.id, patch);
    await expect(page.getByRole("heading", { name: heading })).toBeVisible({ timeout: 10_000 });
    await expect(page.getByRole("button", { name: /Pay with Stripe/ })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Cancel order" })).toHaveCount(cancel ? 1 : 0);
    await fit(page);
  }
  await expect(page.getByText("The payment window ended before payment was completed. No payment was taken.")).toBeVisible();
  await expect(page.getByText("Payment window closes")).toHaveCount(0);
  const reads = backend.callsTo("view").length;
  await page.waitForTimeout(3_000);
  expect(backend.callsTo("view").length).toBe(reads);

  const reasons = [
    { patch: { status: "cancelled" as const, state: "closed" as const, closed_reason: "moderated" as const }, text: "A moderator removed this listing, so the order was cancelled. No payment was taken." },
    { patch: { status: "cancelled" as const, state: "closed" as const, closed_reason: "setup_timeout" as const }, text: "The payment page couldn’t be prepared in time, so the order was cancelled. No payment was taken." },
    { patch: { status: "cancelled" as const, state: "closed" as const, closed_reason: "buyer_cancelled" as const }, text: "You cancelled this order. No payment was taken." },
    { patch: { status: "confirmed" as const, state: "closed" as const, confirmed_at: "2026-12-04T06:20:00Z" }, text: "CollectVault verified your payment with Stripe on" },
  ];
  for (const { patch, text } of reasons) {
    const closed = backend.addOrder(patch);
    await page.goto(`/orders/${closed.id}`);
    await expect(page.getByText(text)).toBeVisible();
    await expect(page.getByRole("button", { name: /Pay with Stripe|Cancel order|Refresh status/ })).toHaveCount(0);
  }
  await expect(page.getByText("Not shipped yet (simulated)")).toBeVisible();
  await fit(page);
  expect(backend.stripeVisits).toEqual([]);
});

test("status polling starts at two seconds, backs off to ten, pauses while hidden and offers a manual refresh after a minute", async ({ page, backend }) => {
  test.setTimeout(90_000);
  const order = backend.addOrder({ state: "preparing" });
  await signInAt(page, "buyer", listingPath);
  await page.clock.install();
  await page.goto(`/orders/${order.id}`);
  await expect(page.getByRole("heading", { name: "Preparing your payment page" })).toBeVisible();
  const reads = () => backend.callsTo("view").length;
  await expect.poll(reads).toBe(1);
  await page.clock.pauseAt(await page.evaluate(() => Date.now() + 50));

  const step = 250;
  let elapsed = 0;
  const stamps: number[] = [];
  async function advance(total: number) {
    for (let spent = 0; spent < total; spent += step) {
      const before = reads();
      await page.clock.runFor(step);
      elapsed += step;
      await page.waitForTimeout(25);
      if (reads() > before) stamps.push(elapsed);
    }
  }

  await advance(2_000);
  expect(stamps).toHaveLength(1);
  await advance(35_000);
  const intervals = stamps.slice(1).map((stamp, index) => stamp - stamps[index]);
  const expected = [3_000, 4_500, 6_750, 10_000, 10_000];
  expect(intervals.slice(0, expected.length)).toHaveLength(expected.length);
  expected.forEach((value, index) => expect(Math.abs(intervals[index] - value)).toBeLessThanOrEqual(step * 2));
  const refresh = page.getByRole("button", { name: "Refresh status" });
  await expect(refresh).toHaveCount(0);

  backend.updateOrder(order.id, { state: "ready", expires_at: "2026-12-04T06:45:00Z" });
  const beforeChange = stamps.length;
  await advance(10_500);
  expect(stamps.length).toBeGreaterThan(beforeChange);
  await expect(page.getByRole("heading", { name: "Ready for payment" })).toBeVisible();
  const changedAt = stamps[beforeChange];
  await advance(2_500);
  expect(stamps[beforeChange + 1] - changedAt).toBeLessThanOrEqual(2_000 + step * 2);

  await hide(page, true);
  const hiddenReads = reads();
  await advance(15_000);
  expect(reads()).toBe(hiddenReads);
  await hide(page, false);
  await expect.poll(reads).toBe(hiddenReads + 1);

  await advance(1_000);
  await expect(refresh).toBeVisible();
  await expect(page.getByText("Still waiting? Refresh to check the latest status.")).toBeVisible();
  const manual = reads();
  await refresh.press("Enter");
  await expect.poll(reads).toBe(manual + 1);
  await fit(page);
});

test("cancellation handles 202 requested, 200 already cancelled and 409 already paid", async ({ page, backend }) => {
  const requested = backend.addOrder({ state: "ready", expires_at: "2026-12-04T06:45:00Z" });
  await signInAt(page, "buyer", `/orders/${requested.id}`);
  await page.getByRole("button", { name: "Cancel order" }).press("Enter");
  await expect(page.locator("p").filter({ hasText: "Cancel this order?" })).toBeFocused();
  await fit(page);
  await page.keyboard.press("Tab");
  await expect(page.getByRole("button", { name: "Yes, cancel order" })).toBeFocused();
  await expectFocusRing(page);
  await page.keyboard.press("Enter");
  await expect(page.getByText("Cancellation requested. The card stays reserved until Stripe confirms that no payment was taken.")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Cancelling your order" })).toBeVisible();
  await expect(page.getByRole("button", { name: /Pay with Stripe|Cancel order/ })).toHaveCount(0);
  await fit(page);
  backend.updateOrder(requested.id, { status: "cancelled", state: "closed", closed_reason: "buyer_cancelled" });
  await expect(page.getByRole("heading", { name: "Order cancelled" })).toBeVisible({ timeout: 10_000 });
  await expect(page.getByText("You cancelled this order. No payment was taken.")).toBeVisible();
  expect(backend.callsTo("cancel")).toHaveLength(1);

  const expired = backend.addOrder({ state: "ready", expires_at: "2026-12-04T06:45:00Z" });
  backend.inject("cancel", { effect: () => backend.updateOrder(expired.id, { status: "cancelled", state: "closed", closed_reason: "expired" }) });
  await page.goto(`/orders/${expired.id}`);
  await page.getByRole("button", { name: "Cancel order" }).press("Enter");
  await page.getByRole("button", { name: "Yes, cancel order" }).press("Enter");
  await expect(page.getByText("This order was already cancelled.")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Order cancelled" })).toBeVisible();
  await expect(page.getByText("The payment window ended before payment was completed. No payment was taken.")).toBeVisible();

  const paid = backend.addOrder({ state: "ready", expires_at: "2026-12-04T06:45:00Z" });
  backend.inject("cancel", { effect: () => backend.updateOrder(paid.id, { status: "confirmed", state: "closed", confirmed_at: "2026-12-04T06:20:00Z" }) });
  await page.goto(`/orders/${paid.id}`);
  await page.getByRole("button", { name: "Cancel order" }).press("Enter");
  await page.getByRole("button", { name: "Yes, cancel order" }).press("Enter");
  await expect(page.getByText("This order can’t be cancelled because its payment is already confirmed.")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Payment confirmed" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Cancel order" })).toHaveCount(0);
  await fit(page);
  expect(backend.callsTo("cancel").map((call) => call.path)).toEqual([
    `/api/v1/orders/${requested.id}/cancel`, `/api/v1/orders/${expired.id}/cancel`, `/api/v1/orders/${paid.id}/cancel`,
  ]);
});

test("sign-out and account switching clear checkout state and hide another buyer's order", async ({ page, backend }) => {
  const order = backend.addOrder({ state: "ready", expires_at: "2026-12-04T06:45:00Z" });
  await signInAt(page, "buyer", checkoutPath);
  await fillAddress(page);
  backend.inject("checkout", { abort: true });
  await reserve(page);
  await expect(page.getByRole("heading", { name: "Your reservation isn’t confirmed yet" })).toBeVisible();
  expect(await storedCheckoutKeys(page)).toHaveLength(1);
  await page.goto(`/orders/${order.id}`);
  await expect(page.getByRole("heading", { name: "Ready for payment" })).toBeVisible();
  await expect(page.getByText("Demo Buyer")).toBeVisible();
  expect(await storageText(page)).not.toContain("checkout.stripe.com");

  // Leave by client-side navigation so any retained route markup would still be in this document.
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Account" }).press("Enter");
  await expect(page).toHaveURL("/account");
  await page.getByRole("button", { name: "Sign out" }).press("Enter");
  await expect(page).toHaveURL("/sign-in");
  await expect(page.getByText("Demo Buyer")).toHaveCount(0);
  expect(await page.content()).not.toContain("Demo Buyer");
  expect(await storedCheckoutKeys(page)).toEqual([]);
  expect(await storageText(page)).not.toContain("Demo Buyer");
  await page.goBack();
  await expect(page).toHaveURL(`/orders/${order.id}`);
  await expect(page.getByRole("link", { name: "Sign in to view your order" })).toBeVisible();
  await expect(page.getByText("Demo Buyer")).toHaveCount(0);
  await page.getByRole("link", { name: "Sign in to view your order" }).press("Enter");
  await signIn(page, "other");
  await expect(page).toHaveURL(`/orders/${order.id}`);
  await expect(page.getByRole("heading", { name: "Order not found" })).toBeVisible();
  await expect(page.getByText("Demo Buyer")).toHaveCount(0);
  await fit(page);

  await page.goto(checkoutPath);
  await expect(page.getByLabel("Recipient name")).toHaveValue("");
  await expect(page.getByRole("heading", { name: "Your reservation isn’t confirmed yet" })).toHaveCount(0);
  await fillAddress(page, { recipient_name: "Other Demo Buyer", line1: "02 Demo Street", city: "Demo Town", state: "Johor", postal_code: "80000" });
  backend.inject("checkout", { abort: true });
  await reserve(page);
  await expect(page.getByRole("heading", { name: "Your reservation isn’t confirmed yet" })).toBeVisible();
  expect(await storedCheckoutKeys(page)).toEqual([`collectvault:checkout:${accounts.other.id}:${listingId}`]);

  // Switch accounts without signing out first.
  await page.goto(`/sign-in?next=${encodeURIComponent(checkoutPath)}`);
  await signIn(page, "buyer");
  await expect(page).toHaveURL(checkoutPath);
  await expect(page.getByLabel("Recipient name")).toHaveValue("");
  expect(await storedCheckoutKeys(page)).toEqual([]);
  expect(backend.stripeVisits).toEqual([]);
});

test("seller editor: a hold that starts during an edit leaves the listing read-only", async ({ page, backend }) => {
  await signInAt(page, "seller", `/seller/listings/${listingId}`);
  const price = page.getByLabel("Price (MYR)");
  await expect(price).toHaveValue("850.00");
  backend.inject("seller-patch", { effect: () => { backend.listing().availability = "reserved"; } });
  await price.fill("860.00");
  await page.getByRole("button", { name: "Save details" }).press("Enter");
  await expect(page.locator("main").getByRole("alert")).toContainText("Load the latest listing");
  await page.getByRole("button", { name: "Load latest listing" }).press("Enter");
  await expect(page.getByText("This listing is read-only. A buyer’s checkout is holding it.")).toBeVisible();
  await expect(page.getByText("It becomes editable again only if that checkout ends without payment.")).toBeVisible();
  await expect(page.getByText(/Active\s*·\s*Reserved/)).toBeVisible();
  await expect(page.getByRole("button", { name: /Save details|Pause listing|Upload photo/ })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Refresh listing" })).toBeVisible();
  expect(backend.listing().price_minor).toBe(85000);
  await fit(page);
});
