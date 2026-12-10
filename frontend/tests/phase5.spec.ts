import type { Page } from "@playwright/test";
import { fillAddress, signIn, signInAt, signOut, storageText, storedCheckoutKeys } from "./support/phase4";
import {
  accounts, capture, expect, expectFocusRing, expectTextLabels, fit, listingId, tabTo, test, variant,
} from "./support/phase5";

// Controlled responses for FastAPI, Supabase Auth and a local Stripe stand-in. See tests/support/phase5.ts.
test.skip(process.env.COLLECTVAULT_PHASE5 !== "1", "Set COLLECTVAULT_PHASE5=1 for the controlled Phase 5 checks.");

const address = /Demo Street|Example Block|Demo City|Demo Buyer/;
const shippedAt = "2026-12-04T07:30:00Z";

function rowsIn(page: Page, region: "Your purchases" | "Your sales") {
  return page.getByRole("region", { name: region }).getByRole("article");
}

function shipButton(page: Page) {
  return page.getByRole("button", { name: /^(Mark as shipped|Send again with the same reference)$/ });
}

function referenceField(page: Page) {
  return page.getByLabel("Tracking reference (optional, demo)");
}

test("buyer history lists every order state newest first, pages older orders and resumes a pending order", async ({ page, backend }) => {
  backend.pageSize = 4;
  const cancelled = (closed_reason: "setup_timeout" | "expired" | "moderated" | "buyer_cancelled", card: string) =>
    backend.addOrder({ card, status: "cancelled", state: "closed", closed_reason, expires_at: null });
  cancelled("setup_timeout", "Mew");
  cancelled("expired", "Snorlax");
  cancelled("moderated", "Eevee");
  cancelled("buyer_cancelled", "Squirtle");
  const shipped = backend.addSale({ card: "Charmander", shipped_at: shippedAt, tracking_reference: "DEMO-SHIPPED-1" });
  backend.addSale({ card: "Bulbasaur" });
  const pending = backend.addOrder({ card: "Pikachu" });
  backend.addOrder({ buyer: "other", card: "Ditto" });

  await page.goto("/orders");
  await expect(page.getByRole("heading", { level: 1, name: "Your orders" })).toBeVisible();
  await expect(page.getByText("Sign in to see the cards you’ve bought and resume a pending order.")).toBeVisible();
  expect(backend.callsTo("orders")).toHaveLength(0);
  await fit(page);
  await page.getByRole("link", { name: "Sign in to view your orders" }).press("Enter");
  await signIn(page, "buyer");
  await expect(page).toHaveURL("/orders");

  const rows = rowsIn(page, "Your purchases");
  await expect(rows).toHaveCount(4);
  expect(await rows.locator("h3").allInnerTexts()).toEqual(["Pikachu", "Bulbasaur", "Charmander", "Squirtle"]);
  const expected = [
    { order: "Pending payment", shipment: "Not applicable" },
    { order: "Confirmed", shipment: "Not shipped yet (simulated)" },
    { order: "Confirmed", shipment: "Shipped (simulated)" },
    { order: "Cancelled · you cancelled it", shipment: "Not applicable" },
  ];
  for (const [index, { order, shipment }] of expected.entries()) {
    await expect(rows.nth(index).locator("dd").nth(1)).toHaveText(/^RM\s858\.00$/);
    await expect(rows.nth(index).locator("dd").nth(2)).toHaveText(order);
    await expect(rows.nth(index).locator("dd").nth(3)).toHaveText(shipment);
  }
  await expect(page.getByRole("link", { name: "Resume checkout" })).toHaveCount(1);
  await expect(rows.nth(0).getByRole("link", { name: "Resume checkout" })).toHaveAttribute("href", `/orders/${pending.id}`);
  await expect(page.locator("main")).not.toContainText(address);
  await expect(page.locator("main")).not.toContainText("Ditto");
  await fit(page);

  await page.getByRole("button", { name: "Load older orders" }).press("Enter");
  await expect(rows).toHaveCount(7);
  expect(await rows.locator("h3").allInnerTexts()).toEqual(["Pikachu", "Bulbasaur", "Charmander", "Squirtle", "Eevee", "Snorlax", "Mew"]);
  await expect(rows.nth(4).locator("dd").nth(2)).toHaveText("Cancelled · a moderator removed the listing");
  await expect(rows.nth(5).locator("dd").nth(2)).toHaveText("Cancelled · the payment window ended");
  await expect(rows.nth(6).locator("dd").nth(2)).toHaveText("Cancelled · the payment page couldn’t be prepared");
  await expect(page.getByRole("button", { name: "Load older orders" })).toHaveCount(0);
  const reads = backend.callsTo("orders");
  expect(reads).toHaveLength(2);
  expect(reads[0].query.cursor).toBeUndefined();
  expect(reads[1].query.cursor).toBeTruthy();
  expect(reads.every((call) => call.account === "buyer")).toBe(true);
  await fit(page);

  await rows.nth(2).getByRole("link", { name: "Charmander" }).press("Enter");
  await expect(page).toHaveURL(`/orders/${shipped.id}`);
  await expect(page.getByRole("heading", { name: "Shipped" })).toBeVisible();
  await expect(page.getByText("The seller marked this card shipped on")).toBeVisible();
  await expect(page.locator("dt", { hasText: "Tracking reference (demo)" }).locator("+ dd")).toHaveText("DEMO-SHIPPED-1");
  await page.getByRole("link", { name: "← Your orders" }).press("Enter");
  await expect(page).toHaveURL("/orders");

  await rowsIn(page, "Your purchases").nth(0).getByRole("link", { name: "Resume checkout" }).press("Enter");
  await expect(page).toHaveURL(`/orders/${pending.id}`);
  await expect(page.getByRole("heading", { name: "Ready for payment" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Pay with Stripe (test mode)" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Cancel order" })).toBeVisible();
  await fit(page);
  expect(backend.stripeVisits).toEqual([]);
});

test("order and sale lists show loading, empty, error, Retry-After, expired cursor and sign-in-again states", async ({ page, backend }) => {
  await signInAt(page, "other", "/orders");
  const empty = page.getByText("You haven’t reserved or bought any cards yet.");
  await expect(empty).toBeVisible();
  await expect(page.getByRole("link", { name: "Browse the marketplace" })).toBeVisible();
  await fit(page);

  const gate = Promise.withResolvers<void>();
  backend.inject("orders", { hold: gate.promise });
  await page.reload();
  await expect(page.getByText("Loading your orders…")).toBeVisible();
  await expect(empty).toHaveCount(0);
  gate.resolve();
  await expect(empty).toBeVisible();

  const alert = page.locator("main").getByRole("alert");
  const tryAgain = page.getByRole("button", { name: "Try again" });
  backend.inject("orders", { status: 503, code: "SERVICE_UNAVAILABLE" });
  await page.reload();
  await expect(alert).toHaveText("Orders are temporarily unavailable. Try again in a moment.");
  await expect(empty).toHaveCount(0);
  await expect(page.getByText(/^Request ID [0-9a-f-]{36}$/)).toBeVisible();
  await tryAgain.press("Enter");
  await expect(empty).toBeVisible();

  backend.inject("orders", { status: 429, code: "RATE_LIMITED", headers: { "retry-after": "2" } });
  await page.reload();
  await expect(alert).toHaveText("Too many requests. Wait 2 seconds before trying again.");
  await expect(tryAgain).toBeDisabled();
  await expect(alert).toHaveText("The wait has ended. You can try again.", { timeout: 6_000 });
  await expect(tryAgain).toBeEnabled();
  await tryAgain.press("Enter");
  await expect(empty).toBeVisible();

  backend.inject("orders", { status: 403, code: "EMAIL_UNVERIFIED" });
  await page.reload();
  await expect(alert).toHaveText("Verify your email to see your orders.");
  await expect(tryAgain).toHaveCount(0);

  backend.inject("orders", { status: 401, code: "UNAUTHENTICATED" }, { status: 401, code: "UNAUTHENTICATED" });
  await page.reload();
  await expect(alert).toHaveText("Your session has ended. Sign in again to continue.");
  await expect(page.getByRole("link", { name: "Sign in again" })).toHaveAttribute("href", "/sign-in?next=%2Forders");
  await fit(page);

  backend.pageSize = 2;
  for (const card of ["Mew", "Snorlax", "Eevee"]) backend.addSale({ seller: "other", buyer: "buyer", card });
  await page.goto("/seller/orders");
  const sales = rowsIn(page, "Your sales");
  await expect(sales).toHaveCount(2);
  backend.inject("sales", { status: 400, code: "INVALID_CURSOR" });
  await page.getByRole("button", { name: "Load older sales" }).press("Enter");
  await expect(alert).toHaveText("These results have expired. Restart from the newest orders.");
  await page.getByRole("button", { name: "Restart from the newest" }).press("Enter");
  await expect(sales).toHaveCount(2);
  await expect(alert).toHaveCount(0);
  await page.getByRole("button", { name: "Load older sales" }).press("Enter");
  await expect(sales).toHaveCount(3);
  expect(await sales.locator("h3").allInnerTexts()).toEqual(["Eevee", "Snorlax", "Mew"]);
  await fit(page);

  backend.orders.clear();
  await page.reload();
  await expect(page.getByText("You have no confirmed sales yet.")).toBeVisible();
  await expect(page.getByRole("link", { name: "Manage your listings" })).toBeVisible();
});

test("seller lists confirmed sales, opens one with made-up delivery details and marks it shipped once", async ({ page, backend }) => {
  backend.addOrder({ card: "Eevee" });
  backend.addOrder({ card: "Snorlax", status: "cancelled", state: "closed", closed_reason: "expired", expires_at: null });
  backend.addSale({ card: "Charmander", shipped_at: shippedAt, tracking_reference: null });
  const noReference = backend.addSale({ card: "Squirtle" });
  const sale = backend.addSale({ card: "Bulbasaur" });
  backend.addSale({ seller: "other", card: "Ditto" });

  await signInAt(page, "seller", "/seller/orders");
  const rows = rowsIn(page, "Your sales");
  await expect(rows).toHaveCount(3);
  expect(await rows.locator("h3").allInnerTexts()).toEqual(["Bulbasaur", "Squirtle", "Charmander"]);
  await expect(rows.nth(0).locator("dd").nth(3)).toHaveText("Not shipped yet (simulated)");
  await expect(rows.nth(2).locator("dd").nth(3)).toHaveText("Shipped (simulated)");
  await expect(rows.nth(2).getByRole("link", { name: "Mark as shipped" })).toHaveCount(0);
  await expect(page.locator("main")).not.toContainText(address);
  await expect(page.locator("main")).not.toContainText(/Eevee|Snorlax|Ditto/);
  await fit(page);

  await rows.nth(0).getByRole("link", { name: "Mark as shipped" }).press("Enter");
  await expect(page).toHaveURL(`/seller/orders/${sale.id}`);
  await expect(page.getByRole("heading", { name: "Ready to ship" })).toBeVisible();
  const details = page.getByRole("region", { name: "Sale details" });
  await expect(details.getByLabel("Card")).toContainText("Bulbasaur");
  await expect(page.getByLabel("Sale total")).toContainText(/Total \(MYR\)\s*RM\s858\.00/);
  await expect(details.getByRole("heading", { name: "Deliver to (made-up details)" })).toBeVisible();
  await expect(details.locator("[data-delivery-details]")).toContainText("Demo Buyer");
  await fit(page);

  const field = referenceField(page);
  await field.fill("X".repeat(81));
  await shipButton(page).press("Enter");
  await expect(field).toBeFocused();
  await expect(field).toHaveAttribute("aria-invalid", "true");
  await expect(page.getByText("Use 80 characters or fewer, or leave it empty.")).toBeVisible();
  await field.fill("DEMO\t01");
  await shipButton(page).press("Enter");
  await expect(page.getByText("Remove tabs and other control characters.")).toBeVisible();
  expect(backend.callsTo("ship")).toHaveLength(0);

  backend.inject("ship", { status: 422, code: "VALIDATION_FAILED", details: { fields: [{ path: "body.tracking_reference", message: "String should have at most 80 characters" }] } });
  await field.fill("DEMO-0001");
  await expect(field).not.toHaveAttribute("aria-invalid");
  await shipButton(page).press("Enter");
  await expect(page.getByText("Check the reference: String should have at most 80 characters")).toBeVisible();
  await expect(field).toBeFocused();
  await expect(field).toHaveValue("DEMO-0001");

  await field.fill("  DEMO-0001  ");
  await shipButton(page).press("Enter");
  const status = page.getByRole("heading", { name: "Shipped", exact: true });
  await expect(status).toBeFocused();
  await expect(page.getByText("Marked as shipped with tracking reference DEMO-0001.")).toBeVisible();
  await expect(field).toHaveCount(0);
  await expect(shipButton(page)).toHaveCount(0);
  await expect(details.locator("dt", { hasText: "Tracking reference (demo)" }).locator("+ dd")).toHaveText("DEMO-0001");
  expect(backend.callsTo("ship").map((call) => call.body)).toEqual([{ tracking_reference: "DEMO-0001" }, { tracking_reference: "DEMO-0001" }]);
  expect(backend.orders.get(sale.id)!.tracking_reference).toBe("DEMO-0001");
  await fit(page);

  await page.reload();
  await expect(status).toBeVisible();
  await expect(field).toHaveCount(0);
  await page.getByRole("link", { name: "← Your sales" }).press("Enter");
  await expect(page).toHaveURL("/seller/orders");
  await expect(rows.nth(0).locator("dd").nth(3)).toHaveText("Shipped (simulated)");
  await expect(rows.nth(0).getByRole("link", { name: "Mark as shipped" })).toHaveCount(0);

  await rows.nth(1).getByRole("link", { name: "Mark as shipped" }).press("Enter");
  await expect(page).toHaveURL(`/seller/orders/${noReference.id}`);
  await field.fill("   ");
  await shipButton(page).press("Enter");
  await expect(page.getByText("Marked as shipped without a tracking reference.")).toBeVisible();
  await expect(details.locator("dt", { hasText: "Tracking reference (demo)" }).locator("+ dd")).toHaveText("None given");
  expect(backend.callsTo("ship").at(-1)!.body).toEqual({});

  await signOut(page);
  await signInAt(page, "buyer", `/orders/${sale.id}`);
  await expect(page.getByRole("heading", { name: "Shipped", exact: true })).toBeVisible();
  await expect(page.locator("dt", { hasText: "Tracking reference (demo)" }).locator("+ dd")).toHaveText("DEMO-0001");
  await expect(page.locator("dt", { hasText: /^Shipment$/ }).locator("+ dd")).toHaveText("Shipped (simulated)");
  await fit(page);
});

test("a lost ship reply is resent with the same reference, and a different reference after shipping gets 409 and the saved state", async ({ page, backend }) => {
  const lost = backend.addSale({ card: "Bulbasaur" });
  await signInAt(page, "seller", `/seller/orders/${lost.id}`);
  const field = referenceField(page);
  const alert = page.locator("form").getByRole("alert");
  backend.inject("ship", { commitThenAbort: true });
  await field.fill("DEMO-LOST-7");
  await shipButton(page).press("Enter");
  await expect(alert).toHaveText("We didn’t get a reply, so this sale may already be marked shipped. Send it again with the same reference to find out. It can’t be shipped twice.");
  await expect(page.getByRole("button", { name: "Send again with the same reference" })).toBeVisible();
  await expect(field).toHaveValue("DEMO-LOST-7");
  await expect(field).toHaveAttribute("readonly", "");
  await expect(page.getByText("Kept as sent until we know whether it was saved.")).toBeVisible();
  const committedAt = backend.orders.get(lost.id)!.shipped_at;
  expect(committedAt).toBeTruthy();
  await field.press("End");
  await page.keyboard.type("X");
  await expect(field).toHaveValue("DEMO-LOST-7");
  await fit(page);

  backend.inject("ship", { status: 503, code: "SERVICE_UNAVAILABLE" });
  await shipButton(page).press("Enter");
  await expect(alert).toHaveText("The service is temporarily unavailable. Send it again with the same reference in a moment.");
  backend.inject("ship", { status: 429, code: "RATE_LIMITED", headers: { "retry-after": "2" } });
  await shipButton(page).press("Enter");
  await expect(alert).toHaveText("Too many requests. Wait 2 seconds before trying again.");
  await expect(shipButton(page)).toBeDisabled();
  await expect(alert).toHaveText("The wait has ended. You can try again.", { timeout: 6_000 });
  await expect(shipButton(page)).toBeEnabled();
  await shipButton(page).press("Enter");
  await expect(page.getByText("Marked as shipped with tracking reference DEMO-LOST-7.")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Shipped", exact: true })).toBeFocused();
  await expect(field).toHaveCount(0);
  expect(backend.callsTo("ship").map((call) => call.body)).toEqual(Array(4).fill({ tracking_reference: "DEMO-LOST-7" }));
  expect(backend.orders.get(lost.id)!.shipped_at).toBe(committedAt);

  const raced = backend.addSale({ card: "Charmander" });
  await page.goto(`/seller/orders/${raced.id}`);
  await expect(page.getByRole("heading", { name: "Ready to ship" })).toBeVisible();
  // Another tab ships it first with a different reference.
  backend.updateOrder(raced.id, { shipped_at: shippedAt, tracking_reference: "DEMO-FIRST" });
  await field.fill("DEMO-SECOND");
  await shipButton(page).press("Enter");
  await expect(page.getByText("This sale was already marked shipped with a different tracking reference, so nothing changed. The saved shipment is shown here.")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Shipped", exact: true })).toBeFocused();
  await expect(page.locator("dt", { hasText: "Tracking reference (demo)" }).locator("+ dd")).toHaveText("DEMO-FIRST");
  await expect(page.locator("main")).not.toContainText("DEMO-SECOND");
  await expect(field).toHaveCount(0);
  expect(backend.orders.get(raced.id)!.tracking_reference).toBe("DEMO-FIRST");
  const tail = backend.calls.slice(-2).map((call) => `${call.name} ${call.path}`);
  expect(tail).toEqual([`ship /api/v1/orders/${raced.id}/ship`, `order /api/v1/orders/${raced.id}`]);
  await fit(page);
});

test("non-parties, the seller of an unpaid order and guests can't open an order or a sale, and a refused ship is reported", async ({ page, backend }) => {
  const sale = backend.addSale({ card: "Bulbasaur" });
  const pending = backend.addOrder({ card: "Eevee" });
  const prompts: [string, string][] = [
    ["/orders", "Sign in to view your orders"],
    ["/seller/orders", "Sign in to view your sales"],
    [`/orders/${sale.id}`, "Sign in to view your order"],
    [`/seller/orders/${sale.id}`, "Sign in to view this sale"],
  ];
  for (const [path, action] of prompts) {
    await page.goto(path);
    const link = page.getByRole("link", { name: action, exact: true });
    await expect(link).toBeVisible();
    await expect(link).toHaveAttribute("href", `/sign-in?next=${encodeURIComponent(path)}`);
    await expect(page.locator("main")).not.toContainText(/Bulbasaur|Eevee/);
    await expect(page.locator("main")).not.toContainText(address);
    await fit(page);
  }
  expect(backend.calls.filter((call) => call.name !== "me")).toEqual([]);
  await page.getByRole("link", { name: "Sign in to view this sale" }).press("Enter");
  await signIn(page, "seller");
  await expect(page).toHaveURL(`/seller/orders/${sale.id}`);
  await expect(page.getByRole("heading", { name: "Ready to ship" })).toBeVisible();

  backend.inject("ship", { status: 404, code: "NOT_FOUND" });
  await referenceField(page).fill("DEMO-0002");
  await shipButton(page).press("Enter");
  await expect(page.locator("main").getByRole("alert")).toHaveText("This sale can’t be shipped from this account.");
  await expect(referenceField(page)).not.toHaveAttribute("readonly");
  await expect(page.getByRole("button", { name: "Mark as shipped" })).toBeEnabled();
  expect(backend.orders.get(sale.id)!.shipped_at).toBeNull();

  await page.goto(`/seller/orders/${pending.id}`);
  await expect(page.getByRole("heading", { name: "Sale not found" })).toBeVisible();
  await expect(page.getByText("This sale doesn’t exist, isn’t confirmed yet or belongs to another account.")).toBeVisible();
  await expect(page.locator("main")).not.toContainText(address);
  await page.goto(`/orders/${pending.id}`);
  await expect(page.getByRole("heading", { name: "Order not found" })).toBeVisible();
  await expect(page.locator("main").getByRole("link", { name: "Your orders", exact: true })).toBeVisible();
  await expect(page.locator("main")).not.toContainText(address);
  await fit(page);
  await signOut(page);

  await signInAt(page, "other", `/orders/${sale.id}`);
  await expect(page.getByRole("heading", { name: "Order not found" })).toBeVisible();
  await expect(page.locator("main")).not.toContainText(/Bulbasaur|Demo Buyer/);
  await page.goto(`/seller/orders/${sale.id}`);
  await expect(page.getByRole("heading", { name: "Sale not found" })).toBeVisible();
  await expect(page.locator("main")).not.toContainText(/Bulbasaur|Demo Buyer/);
  await expect(referenceField(page)).toHaveCount(0);
  await fit(page);
  await signOut(page);

  // The buyer who opens the seller's address for their own order is taken to their order page.
  await page.goto(`/sign-in?next=${encodeURIComponent(`/seller/orders/${sale.id}`)}`);
  await signIn(page, "buyer");
  await expect(page).toHaveURL(`/orders/${sale.id}`);
  await expect(page.getByRole("heading", { name: "Payment confirmed" })).toBeVisible();
  await expect(referenceField(page)).toHaveCount(0);
  expect(backend.callsTo("ship").filter((call) => call.account !== "seller")).toEqual([]);
});

test("N3: the seller of a confirmed order who opens the order page is taken to the sale", async ({ page, backend }) => {
  const sale = backend.addSale({ card: "Bulbasaur" });
  await page.goto(`/sign-in?next=${encodeURIComponent(`/orders/${sale.id}`)}`);
  await signIn(page, "seller");
  await expect(page).toHaveURL(`/seller/orders/${sale.id}`);
  await expect(page.getByRole("heading", { name: "Ready to ship" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Order not found" })).toHaveCount(0);
  const reads = backend.calls.filter((call) => call.account === "seller" && ["view", "order"].includes(call.name)).map((call) => call.name);
  expect(reads.slice(0, 2)).toEqual(["view", "order"]);
  await fit(page);

  await referenceField(page).fill("DEMO-N3");
  await shipButton(page).press("Enter");
  await expect(page.getByText("Marked as shipped with tracking reference DEMO-N3.")).toBeVisible();
  await page.goto(`/orders/${sale.id}`);
  await expect(page).toHaveURL(`/seller/orders/${sale.id}`);
  await expect(page.getByRole("heading", { name: "Shipped", exact: true })).toBeVisible();
});

test("N4: back from Stripe while confirmation is delayed, the order says the payment is being checked and doesn't lead with paying again", async ({ page, backend }) => {
  const order = backend.addOrder({ card: "Pikachu" });
  await signInAt(page, "buyer", `/orders/${order.id}`);
  await expect(page.getByRole("heading", { name: "Ready for payment" })).toBeVisible();
  await page.getByRole("button", { name: "Pay with Stripe (test mode)" }).press("Enter");
  await expect(page.getByRole("heading", { name: "Synthetic Stripe stand-in" })).toBeVisible();
  expect(backend.stripeVisits).toHaveLength(1);

  // Stripe sends the buyer back to the same order page. The payment notice hasn't been processed yet.
  await page.goto(`/orders/${order.id}`);
  await expect(page.getByRole("heading", { name: "Checking your payment" })).toBeVisible();
  await expect(page.getByText("You’re back from Stripe. If you paid, CollectVault is now confirming the payment with Stripe.")).toBeVisible();
  await expect(page.getByText("Don’t pay again.", { exact: false })).toBeVisible();
  await expect(page.getByRole("button", { name: "Pay with Stripe (test mode)" })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Payment confirmed" })).toHaveCount(0);
  await expect(page.getByText("Left Stripe without paying? The same payment page is still open until the window closes.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Return to the payment page" })).toBeVisible();
  expect(await storedCheckoutKeys(page)).toEqual([`collectvault:checkout:${accounts.buyer.id}:payment:${order.id}`]);
  expect(await storageText(page)).not.toContain("stripe.com");
  await fit(page);

  // A return parameter never sets a paid state, and a tab that didn't go to Stripe keeps the usual wording.
  const other = await page.context().newPage();
  await other.goto(`/orders/${order.id}?redirect_status=succeeded&paid=true`);
  await expect(other.getByRole("heading", { name: "Ready for payment" })).toBeVisible();
  await expect(other.getByText("If you’ve already paid, don’t pay again", { exact: false })).toBeVisible();
  await expect(other.getByRole("heading", { name: "Payment confirmed" })).toHaveCount(0);
  await other.close();
  await page.goto(`/orders/${order.id}?redirect_status=succeeded&paid=true`);
  await expect(page.getByRole("heading", { name: "Checking your payment" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Payment confirmed" })).toHaveCount(0);

  backend.updateOrder(order.id, { status: "confirmed", state: "closed", confirmed_at: "2026-12-04T06:20:00Z" });
  await expect(page.getByRole("heading", { name: "Payment confirmed" })).toBeVisible({ timeout: 10_000 });
  await expect(page.getByRole("button", { name: /Return to the payment page|Pay with Stripe/ })).toHaveCount(0);
  await expect.poll(() => storedCheckoutKeys(page)).toEqual([]);
  expect(backend.stripeVisits).toHaveLength(1);
});

test("N4: signing out clears the record of a visit to Stripe", async ({ page, backend }) => {
  const order = backend.addOrder({ card: "Pikachu" });
  await signInAt(page, "buyer", `/orders/${order.id}`);
  await page.getByRole("button", { name: "Pay with Stripe (test mode)" }).press("Enter");
  await expect(page.getByRole("heading", { name: "Synthetic Stripe stand-in" })).toBeVisible();
  await page.goto(`/orders/${order.id}`);
  await expect(page.getByRole("heading", { name: "Checking your payment" })).toBeVisible();
  await signOut(page);
  expect(await storedCheckoutKeys(page)).toEqual([]);
  await signInAt(page, "buyer", `/orders/${order.id}`);
  await expect(page.getByRole("heading", { name: "Ready for payment" })).toBeVisible();
});

test("N5: after an uncertain reservation reply the request is kept and the buyer is pointed to their orders", async ({ page, backend }) => {
  await signInAt(page, "buyer", `/checkout/${listingId}`);
  await fillAddress(page);
  backend.inject("checkout", { commitThenAbort: true });
  await page.getByRole("button", { name: /^Reserve for RM\s858\.00$/ }).press("Enter");
  await expect(page.getByRole("heading", { name: "Your reservation isn’t confirmed yet" })).toBeFocused();
  await expect(page.getByRole("button", { name: "Edit details instead" })).toHaveCount(0);
  await expect(page.getByText("If this request went through, the card is already held for you and the order is listed in your orders as pending.", { exact: false })).toBeVisible();
  const attemptKey = `collectvault:checkout:${accounts.buyer.id}:${listingId}`;
  expect(await storedCheckoutKeys(page)).toEqual([attemptKey]);
  expect(backend.orders.size).toBe(1);
  const [committed] = [...backend.orders.values()];
  await fit(page);

  await page.getByRole("link", { name: "Check your orders" }).press("Enter");
  await expect(page).toHaveURL("/orders");
  const banner = page.getByRole("region", { name: "Unconfirmed reservation in this tab" });
  await expect(banner).toBeVisible();
  const back = banner.getByRole("link", { name: /^Return to checkout for Pikachu \(RM\s858\.00\)$/ });
  await expect(back).toHaveAttribute("href", `/checkout/${listingId}`);
  const rows = rowsIn(page, "Your purchases");
  await expect(rows).toHaveCount(1);
  await expect(rows.nth(0).locator("dd").nth(2)).toHaveText("Pending payment");
  expect(await storedCheckoutKeys(page)).toEqual([attemptKey]);
  await expect(page.locator("main")).not.toContainText(address);
  await fit(page);
  await page.reload();
  await expect(banner).toBeVisible();

  await back.press("Enter");
  await expect(page).toHaveURL(`/checkout/${listingId}`);
  await expect(page.getByRole("heading", { name: "Your reservation isn’t confirmed yet" })).toBeVisible();
  await page.getByRole("button", { name: "Retry reservation" }).press("Enter");
  await expect(page).toHaveURL(`/orders/${committed.id}`);
  const [first, retry] = backend.callsTo("checkout");
  expect(retry.key).toBe(first.key);
  expect(retry.body).toEqual(first.body);
  expect(backend.orders.size).toBe(1);
  expect(await storedCheckoutKeys(page)).toEqual([]);
  await page.goto("/orders");
  await expect(rows).toHaveCount(1);
  await expect(banner).toHaveCount(0);
});

test("navigation reaches orders and sales at this width, and sign-out or an account switch clears them", async ({ page, backend }) => {
  backend.addSale({ card: "Bulbasaur" });
  await page.goto("/");
  const nav = page.getByRole("navigation", { name: "Main" });
  const ordersLink = nav.getByRole("link", { name: "Orders", exact: true });
  const salesLink = nav.getByRole("link", { name: "Sales", exact: true });
  await expect(ordersLink).toBeInViewport();
  await expect(salesLink).toBeInViewport();
  await fit(page);
  // The longer navigation still fits on the account pages that earlier suites check against the shared Auth service.
  for (const path of ["/sign-in", "/sign-up", "/account"]) {
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await expect(ordersLink).toBeInViewport();
    await fit(page);
  }
  await page.goto("/");
  await tabTo(page, ordersLink);
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL("/orders");
  await page.getByRole("link", { name: "Sign in to view your orders" }).press("Enter");
  await signIn(page, "buyer");
  await expect(page).toHaveURL("/orders");
  await expect(rowsIn(page, "Your purchases")).toHaveCount(1);
  await expect(page.locator("main")).toContainText("Bulbasaur");
  await page.goto("/account");
  await expect(page.getByRole("link", { name: "Your orders", exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: "Your sales", exact: true })).toBeVisible();
  await fit(page);
  await ordersLink.press("Enter");
  await expect(page).toHaveURL("/orders");

  await salesLink.press("Enter");
  await expect(page).toHaveURL("/seller/orders");
  await expect(page.getByText("You have no confirmed sales yet.")).toBeVisible();
  await ordersLink.press("Enter");
  await expect(page).toHaveURL("/orders");
  await expect(rowsIn(page, "Your purchases")).toHaveCount(1);

  // Leave by client-side navigation so any retained route markup or cache would still be in this document.
  await nav.getByRole("link", { name: "Account", exact: true }).press("Enter");
  await expect(page).toHaveURL("/account");
  await page.getByRole("button", { name: "Sign out" }).press("Enter");
  await expect(page).toHaveURL("/sign-in");
  expect(await page.content()).not.toContain("Bulbasaur");
  await ordersLink.press("Enter");
  await expect(page).toHaveURL("/orders");
  await expect(page.getByRole("link", { name: "Sign in to view your orders" })).toBeVisible();
  expect(await page.content()).not.toContain("Bulbasaur");

  await page.getByRole("link", { name: "Sign in to view your orders" }).press("Enter");
  await signIn(page, "other");
  await expect(page).toHaveURL("/orders");
  await expect(page.getByText("You haven’t reserved or bought any cards yet.")).toBeVisible();
  expect(await page.content()).not.toContain("Bulbasaur");
  expect(backend.callsTo("orders").at(-1)!.account).toBe("other");

  // Switch to the seller without signing out first.
  await page.goto(`/sign-in?next=${encodeURIComponent("/seller/orders")}`);
  await signIn(page, "seller");
  await expect(page).toHaveURL("/seller/orders");
  await expect(rowsIn(page, "Your sales")).toHaveCount(1);
  await ordersLink.press("Enter");
  await expect(page).toHaveURL("/orders");
  await expect(page.getByText("You haven’t reserved or bought any cards yet.")).toBeVisible();
  expect(await page.content()).not.toContain("Bulbasaur");
  expect(backend.callsTo("orders").at(-1)!.account).toBe("seller");
  await fit(page);
});

test("keyboard only: order history, sales and the ship form have visible focus and text labels", async ({ page, backend }) => {
  backend.pageSize = 1;
  const older = backend.addSale({ card: "Charmander" });
  const sale = backend.addSale({ card: "Bulbasaur" });
  await signInAt(page, "buyer", "/orders");
  await expect(rowsIn(page, "Your purchases")).toHaveCount(1);
  await expectTextLabels(page);
  await tabTo(page, page.getByRole("button", { name: "Load older orders" }));
  await page.keyboard.press("Enter");
  await expect(rowsIn(page, "Your purchases")).toHaveCount(2);
  await tabTo(page, page.getByRole("link", { name: "Charmander" }));
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(`/orders/${older.id}`);
  await expect(page.getByRole("heading", { name: "Payment confirmed" })).toBeVisible();
  await signOut(page);

  await signInAt(page, "seller", "/seller/orders");
  await expect(rowsIn(page, "Your sales")).toHaveCount(1);
  await expectTextLabels(page);
  await tabTo(page, rowsIn(page, "Your sales").nth(0).getByRole("link", { name: "Mark as shipped" }));
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(`/seller/orders/${sale.id}`);
  const field = referenceField(page);
  await expect(field).toBeVisible();
  await expectTextLabels(page);
  await tabTo(page, field);
  await page.keyboard.insertText("DEMO-KEY-1");
  await page.keyboard.press("Tab");
  await expect(page.getByRole("button", { name: "Mark as shipped" })).toBeFocused();
  await expectFocusRing(page);
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: "Shipped", exact: true })).toBeFocused();
  await expectFocusRing(page);
  await expect(page.getByText("Marked as shipped with tracking reference DEMO-KEY-1.")).toBeVisible();
  await fit(page);
});

test("429 on the public marketplace and listing pages shows the wait, then offers a retry", async ({ page, backend }) => {
  const alert = page.locator("main").getByRole("alert");
  backend.injectSsr("listings", { status: 429, code: "RATE_LIMITED", headers: { "retry-after": "2" } });
  await page.goto("/marketplace");
  await expect(alert).toHaveText("Too many requests. Wait 2 seconds before trying again.");
  await expect(page.getByRole("link", { name: "Retry marketplace" })).toHaveCount(0);
  await expect(page.getByRole("link", { name: /^Pikachu/ })).toHaveCount(0);
  await fit(page);
  await expect(alert).toHaveText("The wait has ended. You can try again.", { timeout: 6_000 });
  await page.getByRole("link", { name: "Retry marketplace" }).press("Enter");
  await expect(page.getByRole("link", { name: /^Pikachu/ })).toBeVisible();
  await expect(alert).toHaveCount(0);

  backend.injectSsr("listing", { status: 429, code: "RATE_LIMITED", headers: { "retry-after": "2" } });
  await page.goto(`/listings/${listingId}`);
  await expect(page.getByRole("heading", { level: 1, name: "Listing details" })).toBeVisible();
  await expect(alert).toHaveText("Too many requests. Wait 2 seconds before trying again.");
  await expect(page.getByRole("link", { name: "Retry listing" })).toHaveCount(0);
  await fit(page);
  await expect(alert).toHaveText("The wait has ended. You can try again.", { timeout: 6_000 });
  await page.getByRole("link", { name: "Retry listing" }).press("Enter");
  await expect(page.getByRole("heading", { level: 1, name: "Pikachu" })).toBeVisible();

  backend.injectSsr("listings", { status: 429, code: "RATE_LIMITED" });
  await page.goto("/marketplace");
  await expect(alert).toHaveText("Too many requests. Wait a moment, then try again.");
  await expect(page.getByRole("link", { name: "Retry marketplace" })).toBeVisible();
  await fit(page);
});

test("account: the display name saves through PATCH /me with a label, field errors, a saved state and keyboard use", async ({ page, backend }) => {
  await signInAt(page, "seller", "/account");
  const field = page.getByLabel("Display name", { exact: true });
  const save = page.getByRole("button", { name: "Save name" });
  const shown = page.locator("dt", { hasText: /^Display name$/ }).locator("+ dd");
  const alert = page.locator("main").getByRole("alert");
  await expect(page.getByRole("heading", { name: "Your seller name" })).toBeVisible();
  await expect(field).toHaveValue("Synthetic Seller");
  await expect(page.getByText("Buyers see this name on your listings. Use 1 to 60 characters, not your real name.")).toBeVisible();
  await expectTextLabels(page);
  await fit(page);

  // Keyboard only: reach the field, replace the name, then Tab to Save and press Enter.
  await tabTo(page, field);
  await page.keyboard.press("ControlOrMeta+A");
  await page.keyboard.insertText("  Pallet Town Cards  ");
  await page.keyboard.press("Tab");
  await expect(save).toBeFocused();
  await expectFocusRing(page);
  await page.keyboard.press("Enter");
  await expect(page.getByRole("status").filter({ hasText: "Saved." })).toHaveText("Saved. Buyers now see “Pallet Town Cards”.");
  await expect(shown).toHaveText("Pallet Town Cards");
  await expect(field).toHaveValue("Pallet Town Cards");
  await expect(save).toBeFocused();
  expect(backend.callsTo("me-patch").map((call) => call.body)).toEqual([{ display_name: "Pallet Town Cards" }]);
  await fit(page);

  for (const [value, message] of [
    ["   ", "Enter a display name."],
    ["N".repeat(61), "Use 60 characters or fewer."],
    ["Pallet\tTown", "Remove tabs and other control characters."],
  ] as const) {
    await field.fill(value);
    await save.press("Enter");
    await expect(page.getByText(message)).toBeVisible();
    await expect(field).toBeFocused();
    await expect(field).toHaveAttribute("aria-invalid", "true");
    await expect(field).toHaveAttribute("aria-describedby", "display-name-hint display-name-error");
  }
  expect(backend.callsTo("me-patch")).toHaveLength(1);
  await field.fill("N".repeat(60));
  await expect(field).not.toHaveAttribute("aria-invalid");

  backend.inject("me-patch", { status: 422, code: "VALIDATION_FAILED", details: { fields: [{ path: "body.display_name", message: "Invalid value." }] } });
  await field.fill("Pallet Town Cards 2");
  await save.press("Enter");
  await expect(page.getByText("Enter 1 to 60 characters, without tabs or line breaks.")).toBeVisible();
  await expect(field).toBeFocused();

  backend.inject("me-patch", { status: 503, code: "SERVICE_UNAVAILABLE" });
  await save.press("Enter");
  await expect(alert).toHaveText("We couldn’t confirm the change. Try again; saving the same name twice is safe.");
  await expect(page.getByText(/^Request ID [0-9a-f-]{36}$/)).toBeVisible();
  await save.press("Enter");
  await expect(page.getByRole("status").filter({ hasText: "Saved." })).toHaveText("Saved. Buyers now see “Pallet Town Cards 2”.");
  await expect(alert).toHaveCount(0);

  backend.inject("me-patch", { status: 403, code: "ACCOUNT_DISABLED" });
  await save.press("Enter");
  await expect(alert).toHaveText("This account is disabled, so its name can’t be changed.");
  backend.inject("me-patch", { status: 403, code: "EMAIL_UNVERIFIED" });
  await save.press("Enter");
  await expect(alert).toHaveText("Verify your email before changing your name.");
  backend.inject("me-patch", { status: 401, code: "UNAUTHENTICATED" }, { status: 401, code: "UNAUTHENTICATED" });
  await save.press("Enter");
  await expect(alert).toHaveText("Your session has ended. Sign in again to change your name.");
  await expect(page.locator("main").getByRole("link", { name: "Sign in again" })).toHaveAttribute("href", "/sign-in?next=%2Faccount");
  await fit(page);

  // The saved name is the one buyers see on the seller's listing.
  await page.reload();
  await expect(field).toHaveValue("Pallet Town Cards 2");
  await page.goto(`/listings/${listingId}`);
  await expect(page.getByRole("main").locator("dt", { hasText: /^Seller$/ }).locator("+ dd")).toHaveText("Pallet Town Cards 2");

  // Another account never sees this name in its own form.
  await signOut(page);
  await signInAt(page, "buyer", "/account");
  await expect(field).toHaveValue("Synthetic Buyer");
  await expect(page.locator("main")).not.toContainText("Pallet Town Cards");
  expect(backend.callsTo("me-patch").every((call) => call.account === "seller")).toBe(true);
});

test("CV-10: no sideways scrolling on each page, with captures that mask delivery details", async ({ page, backend }, testInfo) => {
  test.setTimeout(120_000);
  const pending = backend.addOrder({ card: "Pikachu" });
  const confirmed = backend.addSale({ card: "Bulbasaur" });
  const shipped = backend.addSale({ card: "Charmander", shipped_at: shippedAt, tracking_reference: "DEMO-0001" });
  backend.addOrder({ card: "Squirtle", status: "cancelled", state: "closed", closed_reason: "expired", expires_at: null });

  await page.goto("/catalog");
  await expect(page.getByRole("link", { name: /Pikachu/ })).toBeVisible();
  await capture(page, testInfo, "catalogue");
  await page.goto(`/catalog/variants/${variant.id}`);
  await expect(page.getByRole("heading", { level: 1, name: "Pikachu" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Demo price history" })).toBeVisible();
  await capture(page, testInfo, "printing-detail");
  await page.goto("/marketplace");
  await expect(page.getByRole("link", { name: /^Pikachu/ })).toBeVisible();
  await capture(page, testInfo, "marketplace");
  await page.goto(`/listings/${listingId}`);
  await expect(page.getByRole("heading", { level: 1, name: "Pikachu" })).toBeVisible();
  await capture(page, testInfo, "listing");

  await signInAt(page, "buyer", "/vault");
  await expect(page.getByText("Synthetic vault copy")).toBeVisible();
  await capture(page, testInfo, "vault");
  await page.goto(`/checkout/${listingId}`);
  await expect(page.getByLabel("Order total")).toContainText(/RM\s858\.00/);
  await fillAddress(page);
  await capture(page, testInfo, "checkout");

  await page.goto(`/orders/${pending.id}`);
  await page.getByRole("button", { name: "Pay with Stripe (test mode)" }).press("Enter");
  await expect(page.getByRole("heading", { name: "Synthetic Stripe stand-in" })).toBeVisible();
  await page.goto(`/orders/${pending.id}`);
  await expect(page.getByRole("heading", { name: "Checking your payment" })).toBeVisible();
  await capture(page, testInfo, "checkout-return-pending");
  await page.goto(`/orders/${confirmed.id}`);
  await expect(page.getByRole("heading", { name: "Payment confirmed" })).toBeVisible();
  await capture(page, testInfo, "checkout-return-confirmed");
  await page.goto(`/orders/${shipped.id}`);
  await expect(page.getByRole("heading", { name: "Shipped", exact: true })).toBeVisible();
  await capture(page, testInfo, "order-shipped");
  await page.goto("/orders");
  await expect(rowsIn(page, "Your purchases")).toHaveCount(4);
  await capture(page, testInfo, "orders");
  await page.goto("/account");
  await expect(page.getByLabel("Display name", { exact: true })).toHaveValue("Synthetic Buyer");
  await capture(page, testInfo, "account");
  await signOut(page);

  await signInAt(page, "seller", "/seller/orders");
  await expect(rowsIn(page, "Your sales")).toHaveCount(2);
  await capture(page, testInfo, "seller-orders");
  await page.goto(`/seller/orders/${confirmed.id}`);
  await expect(page.getByRole("heading", { name: "Ready to ship" })).toBeVisible();
  await capture(page, testInfo, "seller-order-detail");
  await page.goto(`/seller/orders/${shipped.id}`);
  await expect(page.getByRole("heading", { name: "Shipped", exact: true })).toBeVisible();
  await capture(page, testInfo, "seller-order-shipped");
});
