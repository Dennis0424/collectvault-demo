import { spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import { createServer } from "node:http";
import path from "node:path";
import { test as base, expect, type BrowserContext, type Page, type Request, type Route } from "@playwright/test";
import { useFormWithKeyboard } from "./auth";

// Controlled Phase 4 harness. The browser's FastAPI, Supabase Auth and Stripe requests are answered here,
// and a separate test-only Next.js server on port 3104 sends its server-side listing reads to a local stub.
// Nothing reaches the shared database, the API on port 8000, local Auth or Stripe.

export const apiOrigin = "http://127.0.0.1:8000";
const authOrigin = "http://127.0.0.1:54321";
const webPort = Number(process.env.COLLECTVAULT_PHASE4_WEB_PORT ?? 3104);
const stubPort = Number(process.env.COLLECTVAULT_PHASE4_STUB_PORT ?? 8104);
const webOrigin = `http://127.0.0.1:${webPort}`;
const stubOrigin = `http://127.0.0.1:${stubPort}`;
const frontend = path.resolve(__dirname, "../..");
const uuidV4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

export const accounts = {
  buyer: { id: "6f1d2c1e-3b4a-4c5d-8e6f-7a8b9c0d1e2f", email: "phase4-buyer@example.com", name: "Synthetic Buyer" },
  other: { id: "0b7c9d8e-1f2a-4b3c-9d4e-5f6a7b8c9d0e", email: "phase4-other-buyer@example.com", name: "Synthetic Other Buyer" },
  seller: { id: "3c4d5e6f-7a8b-4c9d-a0e1-f2a3b4c5d6e7", email: "phase4-seller@example.com", name: "Synthetic Seller" },
} as const;
export type AccountKey = keyof typeof accounts;
const token = (key: AccountKey) => `phase4-synthetic-access-${key}`;
const refresh = (key: AccountKey) => `phase4-synthetic-refresh-${key}`;

export const listingId = "8066ab9c-bb3e-4b25-826f-ef8c475ff4cd";
const variant = {
  id: "1f0e2d3c-4b5a-4968-8776-a5b4c3d2e1f0",
  card_name: "Pikachu",
  set: { id: "2e1d0c9b-8a7f-4e6d-9c5b-4a3f2e1d0c9b", name: "Synthetic Demo Set", released_on: null },
  collector_number: "025",
  language: "en",
  finish: "reverse_holo",
  rarity: null,
  image_url: null,
};
const photo = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAwAAAAQCAIAAACtAwlQAAAAHklEQVR4nGNwbElBQ8cfL0VDDKOKGDCFMLWNKkoBACB/TRBVtM/TAAAAAElFTkSuQmCC", "base64");

export const syntheticAddress = {
  recipient_name: "Demo Buyer",
  line1: "01 Demo Street",
  line2: "Unit 9 Example Block",
  city: "Demo City",
  state: "Selangor",
  postal_code: "40000",
};

type ListingState = {
  id: string; seller: AccountKey; price_minor: number; version: number;
  availability: "available" | "reserved"; status: "active" | "paused";
};
type OrderStatus = "pending_payment" | "confirmed" | "cancelled";
type CheckoutState = "preparing" | "ready" | "closing" | "review" | "closed";
type ClosedReason = null | "buyer_cancelled" | "moderated" | "expired" | "setup_timeout";
export type OrderState = {
  id: string; buyer: AccountKey; listing_id: string; price_minor: number; address: Record<string, unknown>;
  status: OrderStatus; state: CheckoutState; closed_reason: ClosedReason; cancel_requested: boolean;
  confirmed_at: string | null; expires_at: string | null; created_at: string; url: string;
};
type Reply = { status: number; body?: unknown; headers?: Record<string, string> };
export type RouteName = "me" | "listing" | "seller-get" | "seller-patch" | "quote" | "checkout" | "order" | "view" | "cancel";
export type Injected = {
  status?: number; code?: string; headers?: Record<string, string>; details?: Record<string, unknown>; body?: unknown;
  /** Fail the request before it reaches the controlled backend. */
  abort?: boolean;
  /** Let the controlled backend commit, then lose the reply. */
  commitThenAbort?: boolean;
  /** Change controlled state when this request arrives, then answer with the default handler unless a status is set. */
  effect?: () => void;
};
export type Call = { name: RouteName; method: string; path: string; account?: AccountKey; key?: string; body?: unknown };

function totals(price: number) {
  return { currency: "MYR", subtotal_minor: price, shipping_minor: 800, tax_minor: 0, total_minor: price + 800 };
}

function item() {
  return {
    variant_id: variant.id, set_name: variant.set.name, card_name: variant.card_name,
    collector_number: variant.collector_number, language: "en", finish: variant.finish, condition: "NM",
  };
}

function canonical(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
  if (value && typeof value === "object") {
    return `{${Object.keys(value).sort().map((key) => `${JSON.stringify(key)}:${canonical((value as Record<string, unknown>)[key])}`).join(",")}}`;
  }
  return JSON.stringify(value);
}

function failure(status: number, code: string, details: Record<string, unknown> = {}, headers?: Record<string, string>): Reply {
  return { status, headers, body: { error: { code, message: "Synthetic controlled error.", details, request_id: randomUUID() } } };
}

export class ControlledBackend {
  readonly listings = new Map<string, ListingState>();
  readonly orders = new Map<string, OrderState>();
  readonly calls: Call[] = [];
  readonly unexpected: string[] = [];
  readonly stripeVisits: string[] = [];
  readonly ssrReads: string[] = [];
  paused = false;
  private readonly keys = new Map<string, { hash: string; order: string }>();
  private readonly injected = new Map<RouteName, Injected[]>();

  constructor() {
    this.listings.set(listingId, {
      id: listingId, seller: "seller", price_minor: 85000, version: 4, availability: "available", status: "active",
    });
  }

  listing(id = listingId) {
    return this.listings.get(id)!;
  }

  inject(name: RouteName, ...responses: Injected[]) {
    this.injected.set(name, [...(this.injected.get(name) ?? []), ...responses]);
  }

  callsTo(name: RouteName) {
    return this.calls.filter((call) => call.name === name);
  }

  addOrder(patch: Partial<OrderState> & { buyer?: AccountKey } = {}) {
    const id = patch.id ?? randomUUID();
    const order: OrderState = {
      id, buyer: "buyer", listing_id: listingId, price_minor: this.listing().price_minor,
      address: { ...syntheticAddress, country: "MY" }, status: "pending_payment", state: "preparing",
      closed_reason: null, cancel_requested: false, confirmed_at: null, expires_at: null,
      created_at: "2026-12-04T06:00:00Z", url: `https://checkout.stripe.com/c/pay/cs_test_phase4_${id.slice(0, 8)}`,
      ...patch,
    };
    this.orders.set(id, order);
    return order;
  }

  updateOrder(id: string, patch: Partial<OrderState>) {
    Object.assign(this.orders.get(id)!, patch);
  }

  publicListing(state: ListingState) {
    return {
      id: state.id, variant, seller_display_name: accounts[state.seller].name, condition: "NM",
      price_minor: state.price_minor, currency: "MYR", description: "Synthetic Phase 4 card for controlled checkout checks.",
      version: state.version, availability: state.availability,
      photos: [{ upload_id: "9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d", position: 1, url: `${stubOrigin}/photo.png` }],
      created_at: "2026-12-01T01:00:00Z",
    };
  }

  private summary(order: OrderState) {
    return {
      id: order.id, listing_id: order.listing_id, status: order.status, item: item(), totals: totals(order.price_minor),
      fulfilment_status: order.status === "confirmed" ? "unshipped" : null, closed_reason: order.closed_reason,
      created_at: order.created_at,
    };
  }

  detail(order: OrderState) {
    return {
      ...this.summary(order), shipping_address: { line2: null, ...order.address }, confirmed_at: order.confirmed_at,
      shipped_at: null, tracking_reference: null, cancel_requested: order.cancel_requested,
    };
  }

  view(order: OrderState) {
    const pending = order.status === "pending_payment";
    const state = pending ? order.state : "closed";
    return {
      order_id: order.id, order_status: order.status, state,
      checkout_url: state === "ready" ? order.url : null, expires_at: pending ? order.expires_at : null,
    };
  }

  async attach(context: BrowserContext) {
    await context.route(`${apiOrigin}/**`, (route) => this.api(route));
    await context.route(`${authOrigin}/**`, (route) => this.auth(route));
    await context.route(/^https:\/\/([a-z0-9-]+\.)*stripe\.com\//, (route) => {
      this.stripeVisits.push(new URL(route.request().url()).origin + new URL(route.request().url()).pathname);
      return route.fulfill({
        contentType: "text/html",
        body: "<!doctype html><title>Synthetic Stripe stand-in</title><h1>Synthetic Stripe stand-in</h1><p>No request left the test browser.</p>",
      });
    });
  }

  private cors(request: Request) {
    return {
      "access-control-allow-origin": request.headers().origin ?? webOrigin,
      "access-control-expose-headers": "X-Request-ID, Location, Retry-After",
      "cache-control": "no-store",
    };
  }

  private send(route: Route, reply: Reply) {
    const request = route.request();
    return route.fulfill({
      status: reply.status,
      headers: { ...this.cors(request), "x-request-id": randomUUID(), ...(reply.body === undefined ? {} : { "content-type": "application/json" }), ...reply.headers },
      body: reply.body === undefined ? "" : JSON.stringify(reply.body),
    });
  }

  private async auth(route: Route) {
    const request = route.request();
    const url = new URL(request.url());
    if (request.method() === "OPTIONS") {
      return route.fulfill({ status: 204, headers: { ...this.cors(request), "access-control-allow-headers": "*", "access-control-allow-methods": "GET, POST, PUT, DELETE" } });
    }
    if (url.pathname === "/auth/v1/token" && request.method() === "POST") {
      const body = request.postDataJSON() as { email?: string; refresh_token?: string };
      const grant = url.searchParams.get("grant_type");
      const key = (Object.keys(accounts) as AccountKey[]).find((name) => grant === "password"
        ? accounts[name].email === body.email : grant === "refresh_token" && refresh(name) === body.refresh_token);
      if (!key) return this.send(route, { status: 400, body: { code: 400, error_code: "invalid_credentials", msg: "Invalid login credentials" } });
      return this.send(route, { status: 200, body: this.session(key) });
    }
    if (url.pathname === "/auth/v1/logout") return this.send(route, { status: 204 });
    if (url.pathname === "/auth/v1/user") {
      const key = this.account(request);
      return this.send(route, key ? { status: 200, body: this.user(key) } : { status: 401, body: { code: 401, msg: "invalid" } });
    }
    this.unexpected.push(`${request.method()} ${url.origin}${url.pathname}`);
    return this.send(route, { status: 404, body: {} });
  }

  private user(key: AccountKey) {
    const account = accounts[key];
    return {
      id: account.id, aud: "authenticated", role: "authenticated", email: account.email, phone: "",
      email_confirmed_at: "2026-12-01T00:00:00Z", confirmed_at: "2026-12-01T00:00:00Z", last_sign_in_at: "2026-12-04T00:00:00Z",
      app_metadata: { provider: "email", providers: ["email"] }, user_metadata: {}, identities: [],
      created_at: "2026-12-01T00:00:00Z", updated_at: "2026-12-04T00:00:00Z", is_anonymous: false,
    };
  }

  private session(key: AccountKey) {
    return {
      access_token: token(key), token_type: "bearer", expires_in: 3600, expires_at: Math.floor(Date.now() / 1000) + 3600,
      refresh_token: refresh(key), user: this.user(key),
    };
  }

  private account(request: Request) {
    const header = request.headers().authorization ?? "";
    return (Object.keys(accounts) as AccountKey[]).find((key) => header === `Bearer ${token(key)}`);
  }

  private async api(route: Route) {
    const request = route.request();
    const url = new URL(request.url());
    const method = request.method();
    const id = "([0-9a-f-]{36})";
    const routes: [RouteName, string, RegExp][] = [
      ["me", "GET", /^\/api\/v1\/me$/],
      ["listing", "GET", new RegExp(`^/api/v1/listings/${id}$`)],
      ["quote", "GET", new RegExp(`^/api/v1/listings/${id}/quote$`)],
      ["seller-get", "GET", new RegExp(`^/api/v1/seller/listings/${id}$`)],
      ["seller-patch", "PATCH", new RegExp(`^/api/v1/seller/listings/${id}$`)],
      ["checkout", "POST", /^\/api\/v1\/checkout$/],
      ["order", "GET", new RegExp(`^/api/v1/orders/${id}$`)],
      ["view", "GET", new RegExp(`^/api/v1/orders/${id}/checkout$`)],
      ["cancel", "POST", new RegExp(`^/api/v1/orders/${id}/cancel$`)],
    ];
    const match = routes.find(([, verb, pattern]) => verb === method && pattern.test(url.pathname));
    if (!match) {
      this.unexpected.push(`${method} ${url.pathname}`);
      return this.send(route, failure(404, "NOT_FOUND"));
    }
    const [name, , pattern] = match;
    const target = pattern.exec(url.pathname)?.[1];
    const account = this.account(request);
    let body: unknown;
    try {
      body = request.postData() ? request.postDataJSON() : undefined;
    } catch {
      body = request.postData();
    }
    this.calls.push({ name, method, path: url.pathname, account, key: request.headers()["idempotency-key"], body });

    const queued = this.injected.get(name)?.shift();
    if (queued?.effect) queued.effect();
    if (queued?.abort) return route.abort("failed");
    if (queued?.status) {
      const reply = queued.code
        ? failure(queued.status, queued.code, queued.details, queued.headers)
        : { status: queued.status, body: queued.body, headers: queued.headers };
      return this.send(route, reply);
    }
    const reply = name === "listing" ? this.readListing(target!) : account ? this.handle(name, account, target, request, body)
      : failure(401, "UNAUTHENTICATED");
    if (queued?.commitThenAbort) return route.abort("failed");
    return this.send(route, reply);
  }

  private readListing(id: string): Reply {
    const listing = this.listings.get(id);
    return listing?.status === "active" ? { status: 200, body: this.publicListing(listing) } : failure(404, "NOT_FOUND");
  }

  private handle(name: RouteName, account: AccountKey, id: string | undefined, request: Request, body: unknown): Reply {
    switch (name) {
      case "me":
        return { status: 200, body: { id: accounts[account].id, display_name: accounts[account].name, is_moderator: false } };
      case "seller-get": {
        const listing = this.listings.get(id!);
        if (!listing || listing.seller !== account) return failure(404, "NOT_FOUND");
        return { status: 200, body: this.managed(listing) };
      }
      case "seller-patch": {
        const listing = this.listings.get(id!);
        const edit = body as { expected_version?: number; price_minor?: number };
        if (!listing || listing.seller !== account) return failure(404, "NOT_FOUND");
        if (listing.availability === "reserved") return failure(409, "INVALID_STATE");
        if (edit.expected_version !== listing.version) return failure(409, "VERSION_CONFLICT");
        if (edit.price_minor) listing.price_minor = edit.price_minor;
        listing.version++;
        return { status: 200, body: this.managed(listing) };
      }
      case "quote": {
        const listing = this.listings.get(id!);
        if (!listing || listing.status !== "active") return failure(404, "NOT_FOUND");
        if (listing.seller === account) return failure(403, "SELF_PURCHASE");
        if (listing.availability === "reserved") return failure(409, "LISTING_UNAVAILABLE");
        return { status: 200, body: { listing_id: listing.id, listing_version: listing.version, item: item(), totals: totals(listing.price_minor) } };
      }
      case "checkout":
        return this.reserve(account, request.headers()["idempotency-key"], body as Record<string, unknown>);
      case "order":
      case "view": {
        const order = this.orders.get(id!);
        if (!order || order.buyer !== account) return failure(404, "NOT_FOUND");
        return { status: 200, body: name === "order" ? this.detail(order) : this.view(order) };
      }
      case "cancel": {
        const order = this.orders.get(id!);
        if (!order || order.buyer !== account) return failure(404, "NOT_FOUND");
        if (order.status === "confirmed") return failure(409, "INVALID_STATE");
        if (order.status === "cancelled") return { status: 200, body: this.detail(order) };
        order.cancel_requested = true;
        if (order.state !== "review") order.state = "closing";
        return { status: 202, body: this.detail(order) };
      }
      default:
        return failure(404, "NOT_FOUND");
    }
  }

  private managed(listing: ListingState) {
    return { ...this.publicListing(listing), seller_id: accounts[listing.seller].id, status: listing.status };
  }

  private reserve(account: AccountKey, key: string | undefined, body: Record<string, unknown>): Reply {
    if (!key || !uuidV4.test(key)) return failure(422, "VALIDATION_FAILED", { fields: [{ path: "header.Idempotency-Key", message: "Invalid UUID" }] });
    const address = body.shipping_address as Record<string, unknown>;
    if (!/^\d{5}$/.test(String(address?.postal_code))) {
      return failure(422, "VALIDATION_FAILED", { fields: [{ path: "body.shipping_address.postal_code", message: "Must be five digits" }] });
    }
    const hash = canonical(body);
    const committed = this.keys.get(`${account}:${key}`);
    if (committed) {
      if (committed.hash !== hash) return failure(409, "IDEMPOTENCY_KEY_REUSED");
      const order = this.orders.get(committed.order)!;
      return { status: 200, body: this.summary(order), headers: { location: `/api/v1/orders/${order.id}` } };
    }
    if (this.paused) return failure(503, "SERVICE_UNAVAILABLE");
    const listing = this.listings.get(String(body.listing_id));
    if (!listing || listing.status !== "active") return failure(404, "NOT_FOUND");
    if (listing.seller === account) return failure(403, "SELF_PURCHASE");
    if (listing.availability === "reserved") return failure(409, "LISTING_UNAVAILABLE");
    if (body.expected_listing_version !== listing.version || body.expected_total_minor !== listing.price_minor + 800) {
      return failure(409, "QUOTE_CHANGED");
    }
    listing.availability = "reserved";
    listing.version++;
    const order = this.addOrder({ buyer: account, listing_id: listing.id, price_minor: listing.price_minor, address, created_at: new Date().toISOString() });
    this.keys.set(`${account}:${key}`, { hash, order: order.id });
    return { status: 202, body: this.summary(order), headers: { location: `/api/v1/orders/${order.id}` } };
  }
}

type Harness = { current?: ControlledBackend };

export const test = base.extend<{ backend: ControlledBackend }, { harness: Harness }>({
  harness: [async ({}, use) => {
    const harness: Harness = {};
    const stub = createServer((req, res) => {
      const url = new URL(req.url ?? "/", stubOrigin);
      if (url.pathname === "/photo.png") {
        res.writeHead(200, { "content-type": "image/png", "cache-control": "no-store" });
        res.end(photo);
        return;
      }
      const match = /^\/api\/v1\/listings\/([0-9a-f-]{36})$/.exec(url.pathname);
      const backend = harness.current;
      backend?.ssrReads.push(url.pathname);
      const listing = match && backend?.listings.get(match[1]);
      const ok = req.method === "GET" && listing && listing.status === "active";
      res.writeHead(ok ? 200 : 404, { "content-type": "application/json", "cache-control": "no-store", "x-request-id": randomUUID() });
      res.end(JSON.stringify(ok ? backend!.publicListing(listing) : failure(404, "NOT_FOUND").body));
    });
    await new Promise<void>((resolve, reject) => {
      stub.once("error", reject);
      stub.listen(stubPort, "127.0.0.1", resolve);
    });
    const preload = path.join(frontend, "tests/support/phase4-ssr-preload.cjs");
    const web = spawn(process.execPath, [path.join(frontend, "node_modules/next/dist/bin/next"), "start", "--hostname", "127.0.0.1", "--port", String(webPort)], {
      cwd: frontend,
      env: {
        ...process.env,
        NODE_OPTIONS: [process.env.NODE_OPTIONS, `--require=${preload}`].filter(Boolean).join(" "),
        COLLECTVAULT_PHASE4_API_ORIGIN: apiOrigin,
        COLLECTVAULT_PHASE4_SSR_STUB: stubOrigin,
      },
      stdio: ["ignore", "pipe", "pipe"],
    });
    let output = "";
    web.stdout.on("data", (chunk) => { output += chunk; });
    web.stderr.on("data", (chunk) => { output += chunk; });
    const exited = new Promise<void>((resolve) => web.once("exit", () => resolve()));
    try {
      const deadline = Date.now() + 45_000;
      for (;;) {
        if (web.exitCode !== null) throw new Error(`The controlled web server exited:\n${output.slice(-2000)}`);
        const ready = await fetch(`${webOrigin}/`).then((response) => response.ok, () => false);
        if (ready) break;
        if (Date.now() > deadline) throw new Error(`The controlled web server did not start:\n${output.slice(-2000)}`);
        await new Promise((resolve) => setTimeout(resolve, 250));
      }
      await use(harness);
    } finally {
      web.kill("SIGTERM");
      await Promise.race([exited, new Promise((resolve) => setTimeout(resolve, 5_000))]);
      if (web.exitCode === null) web.kill("SIGKILL");
      await new Promise((resolve) => stub.close(resolve));
    }
  }, { scope: "worker", timeout: 60_000 }],
  baseURL: async ({ harness }, use) => {
    void harness;
    await use(webOrigin);
  },
  backend: [async ({ page, harness }, use) => {
    const backend = new ControlledBackend();
    harness.current = backend;
    await backend.attach(page.context());
    await use(backend);
    harness.current = undefined;
    expect(backend.unexpected, "every request stayed inside the controlled contract").toEqual([]);
  }, { auto: true }],
});

export { expect };

export async function signIn(page: Page, key: AccountKey) {
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await useFormWithKeyboard(page, "Sign in", accounts[key].email);
}

export async function signInAt(page: Page, key: AccountKey, next: string) {
  await page.goto(`/sign-in?next=${encodeURIComponent(next)}`);
  await signIn(page, key);
  await expect(page).toHaveURL(next);
}

export async function signOut(page: Page) {
  await page.goto("/account");
  await page.getByRole("button", { name: "Sign out" }).press("Enter");
  await expect(page).toHaveURL("/sign-in");
}

export async function fillAddress(page: Page, values: Partial<typeof syntheticAddress> = syntheticAddress) {
  for (const [field, label] of [
    ["recipient_name", "Recipient name"], ["line1", "Address line 1"], ["line2", "Address line 2"], ["city", "City or town"],
    ["postal_code", "Postcode"],
  ] as const) {
    if (values[field] !== undefined) await page.getByLabel(label).fill(values[field]);
  }
  if (values.state !== undefined) await page.getByLabel("State or federal territory").selectOption(values.state);
}

export async function expectFocusRing(page: Page) {
  const style = await page.evaluate(() => {
    const element = document.activeElement as HTMLElement | null;
    if (!element || element === document.body) return undefined;
    const computed = getComputedStyle(element);
    return { matches: element.matches(":focus-visible"), outline: computed.outlineStyle, width: computed.outlineWidth };
  });
  expect(style, "a focused control").toBeDefined();
  expect(style!.matches).toBe(true);
  expect(style!.outline).not.toBe("none");
  expect(style!.width).not.toBe("0px");
}

export async function storedCheckoutKeys(page: Page) {
  return page.evaluate(() => {
    const keys: string[] = [];
    for (const storage of [window.sessionStorage, window.localStorage]) {
      for (let index = 0; index < storage.length; index++) {
        const key = storage.key(index);
        if (key?.startsWith("collectvault:checkout")) keys.push(key);
      }
    }
    return keys;
  });
}

/** Text of every browser storage value, used to prove no hosted checkout link was persisted. */
export async function storageText(page: Page) {
  return page.evaluate(() => [window.sessionStorage, window.localStorage]
    .flatMap((storage) => Array.from({ length: storage.length }, (_, index) => `${storage.key(index)}=${storage.getItem(storage.key(index)!)}`))
    .join("\n"));
}

export function hide(page: Page, hidden: boolean) {
  return page.evaluate((value) => {
    if (value) Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "hidden" });
    else delete (document as { visibilityState?: unknown }).visibilityState;
    document.dispatchEvent(new Event("visibilitychange"));
  }, hidden);
}
