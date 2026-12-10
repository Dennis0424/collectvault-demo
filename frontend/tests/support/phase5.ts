import { spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import { mkdirSync } from "node:fs";
import { createServer, type ServerResponse } from "node:http";
import path from "node:path";
import { test as base, expect, type BrowserContext, type Locator, type Page, type Request, type Route, type TestInfo } from "@playwright/test";
import { fit } from "./auth";
import { accounts, expectFocusRing, syntheticAddress, type AccountKey } from "./phase4";

// Controlled Phase 5 harness. The browser's FastAPI, Supabase Auth and Stripe requests are answered here, and a
// separate test-only Next.js server on port 3105 sends its server-side catalogue and listing reads to a local stub.
// Nothing reaches the shared database, the API on port 8000, local Auth or Stripe. The order list, seller list and
// ship rules follow API_SPEC.md and the exported OpenAPI descriptions for GET /orders, GET /seller/orders and
// POST /orders/{id}/ship.

export { accounts, expectFocusRing, syntheticAddress, type AccountKey };
export const apiOrigin = process.env.NEXT_PUBLIC_API_ORIGIN ?? "http://127.0.0.1:8000";
const authOrigin = process.env.NEXT_PUBLIC_SUPABASE_URL ?? "http://127.0.0.1:54321";
const webPort = Number(process.env.COLLECTVAULT_PHASE5_WEB_PORT ?? 3105);
const stubPort = Number(process.env.COLLECTVAULT_PHASE5_STUB_PORT ?? 8105);
const webOrigin = `http://127.0.0.1:${webPort}`;
const stubOrigin = `http://127.0.0.1:${stubPort}`;
const frontend = path.resolve(__dirname, "../..");
const uuidV4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const token = (key: AccountKey) => `phase4-synthetic-access-${key}`;
const refresh = (key: AccountKey) => `phase4-synthetic-refresh-${key}`;

export const listingId = "8066ab9c-bb3e-4b25-826f-ef8c475ff4cd";
export const variant = {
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

type ListingState = {
  id: string; seller: AccountKey; price_minor: number; version: number;
  availability: "available" | "reserved"; status: "active" | "paused";
};
type OrderStatus = "pending_payment" | "confirmed" | "cancelled";
type CheckoutState = "preparing" | "ready" | "closing" | "review" | "closed";
type ClosedReason = null | "buyer_cancelled" | "moderated" | "expired" | "setup_timeout";
export type OrderState = {
  id: string; buyer: AccountKey; seller: AccountKey; listing_id: string; card: string; price_minor: number;
  address: Record<string, unknown>; status: OrderStatus; state: CheckoutState; closed_reason: ClosedReason;
  cancel_requested: boolean; confirmed_at: string | null; expires_at: string | null; created_at: string; url: string;
  shipped_at: string | null; tracking_reference: string | null;
};
type Reply = { status: number; body?: unknown; headers?: Record<string, string> };
export type RouteName = "me" | "me-patch" | "listing" | "seller-get" | "inventory" | "quote" | "checkout" | "order" | "view" | "cancel"
  | "orders" | "sales" | "ship" | "vault-items" | "vault-summary";
export type SsrName = "listings" | "listing" | "sets" | "variants" | "variant" | "prices";
export type Injected = {
  status?: number; code?: string; headers?: Record<string, string>; details?: Record<string, unknown>; body?: unknown;
  /** Fail the request before it reaches the controlled backend. */
  abort?: boolean;
  /** Let the controlled backend commit, then lose the reply. */
  commitThenAbort?: boolean;
  /** Change controlled state when this request arrives, then answer with the default handler unless a status is set. */
  effect?: () => void;
  /** Hold the reply until this settles, to show a loading state. */
  hold?: Promise<unknown>;
};
export type Call = { name: RouteName; method: string; path: string; query: Record<string, string>; account?: AccountKey; key?: string; body?: unknown };

function totals(price: number) {
  return { currency: "MYR", subtotal_minor: price, shipping_minor: 800, tax_minor: 0, total_minor: price + 800 };
}

function item(card = variant.card_name) {
  return {
    variant_id: variant.id, set_name: variant.set.name, card_name: card,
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

function fromInjected(queued: Injected): Reply {
  return queued.code
    ? failure(queued.status!, queued.code, queued.details, queued.headers)
    : { status: queued.status!, body: queued.body, headers: queued.headers };
}

const controlCharacter = /[\u0000-\u001f\u007f]/;

export class ControlledBackend {
  readonly listings = new Map<string, ListingState>();
  readonly orders = new Map<string, OrderState>();
  readonly calls: Call[] = [];
  readonly unexpected: string[] = [];
  readonly stripeVisits: string[] = [];
  readonly ssrReads: string[] = [];
  readonly browseRequests: { path: string; visitor?: string; signed: boolean; privateHeaders: boolean }[] = [];
  /** Page size for both order lists. The API's default is 20; tests use a smaller one to page quickly. */
  pageSize = 20;
  /** Display names saved through PATCH /me. Listings read the seller's name live, as the API does. */
  readonly names = new Map<AccountKey, string>();
  private clock = Date.parse("2026-12-04T06:00:00Z");
  private readonly keys = new Map<string, { hash: string; order: string }>();
  private readonly injected = new Map<RouteName, Injected[]>();
  private readonly ssrInjected = new Map<SsrName, Injected[]>();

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

  injectSsr(name: SsrName, ...responses: Injected[]) {
    this.ssrInjected.set(name, [...(this.ssrInjected.get(name) ?? []), ...responses]);
  }

  callsTo(name: RouteName) {
    return this.calls.filter((call) => call.name === name);
  }

  /** Adds an order. Each new order is a minute newer than the previous one unless `created_at` is given. */
  addOrder(patch: Partial<OrderState> = {}) {
    const id = patch.id ?? randomUUID();
    this.clock += 60_000;
    const order: OrderState = {
      id, buyer: "buyer", seller: "seller", listing_id: listingId, card: variant.card_name, price_minor: 85000,
      address: { ...syntheticAddress, country: "MY" }, status: "pending_payment", state: "ready",
      closed_reason: null, cancel_requested: false, confirmed_at: null, expires_at: "2026-12-04T06:45:00Z",
      created_at: new Date(this.clock).toISOString(), url: `https://checkout.stripe.com/c/pay/cs_test_phase5_${id.slice(0, 8)}`,
      shipped_at: null, tracking_reference: null,
      ...patch,
    };
    this.orders.set(id, order);
    return order;
  }

  displayName(key: AccountKey) {
    return this.names.get(key) ?? accounts[key].name;
  }

  /** A confirmed sale, optionally already shipped. */
  addSale(patch: Partial<OrderState> = {}) {
    return this.addOrder({ status: "confirmed", state: "closed", confirmed_at: "2026-12-04T06:20:00Z", expires_at: null, ...patch });
  }

  updateOrder(id: string, patch: Partial<OrderState>) {
    Object.assign(this.orders.get(id)!, patch);
  }

  publicListing(state: ListingState) {
    return {
      id: state.id, variant, seller_display_name: this.displayName(state.seller), condition: "NM",
      price_minor: state.price_minor, currency: "MYR", description: "Synthetic Phase 5 card for controlled checks.",
      version: state.version, availability: state.availability,
      photos: [{ upload_id: "9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d", position: 1, url: `${stubOrigin}/photo.png` }],
      created_at: "2026-12-01T01:00:00Z",
    };
  }

  summary(order: OrderState) {
    const confirmed = order.status === "confirmed";
    return {
      id: order.id, listing_id: order.listing_id, status: order.status, item: item(order.card), totals: totals(order.price_minor),
      fulfilment_status: confirmed ? (order.shipped_at ? "shipped" : "unshipped") : null, closed_reason: order.closed_reason,
      created_at: order.created_at,
    };
  }

  detail(order: OrderState) {
    return {
      ...this.summary(order), shipping_address: { line2: null, ...order.address }, confirmed_at: order.confirmed_at,
      shipped_at: order.shipped_at, tracking_reference: order.tracking_reference, cancel_requested: order.cancel_requested,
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

  /** Server-side reads from the test-only Next.js server. */
  ssr(name: SsrName | undefined, url: URL): Reply {
    const queued = name && this.ssrInjected.get(name)?.shift();
    if (queued && queued.status) return fromInjected(queued);
    const set = { id: variant.set.id, name: variant.set.name, released_on: null };
    switch (name) {
      case "sets":
        return { status: 200, body: { items: [set], next_cursor: null } };
      case "variants":
        return { status: 200, body: { items: [variant], next_cursor: null } };
      case "variant": {
        const id = url.pathname.split("/").pop();
        return id === variant.id ? { status: 200, body: variant } : failure(404, "NOT_FOUND");
      }
      case "prices": {
        const condition = url.searchParams.get("condition") ?? "NM";
        const points = ["2026-09-10", "2026-10-05", "2026-11-01", "2026-11-28"].map((observed_on, index) => ({
          observed_on, amount_minor: 80000 + index * 2500, source: "demo_seed",
        }));
        return { status: 200, body: { variant_id: variant.id, condition, currency: "MYR", points } };
      }
      case "listings": {
        const items = [...this.listings.values()].filter((listing) => listing.status === "active").map((listing) => this.publicListing(listing));
        return { status: 200, body: { items, next_cursor: null } };
      }
      case "listing": {
        const listing = this.listings.get(url.pathname.split("/").pop()!);
        return listing?.status === "active" ? { status: 200, body: this.publicListing(listing) } : failure(404, "NOT_FOUND");
      }
      default:
        return failure(404, "NOT_FOUND");
    }
  }

  async attach(context: BrowserContext) {
    await context.route("**/*", (route) => {
      const url = new URL(route.request().url());
      if (url.origin === webOrigin || url.origin === stubOrigin) return route.continue();
      this.unexpected.push(`${route.request().method()} ${url.origin}${url.pathname}`);
      return route.abort("blockedbyclient");
    });
    await context.route(`${apiOrigin}/**`, (route) => this.api(route));
    await context.route(`${authOrigin}/**`, (route) => this.auth(route));
    await context.route(/^https:\/\/([a-z0-9-]+\.)*stripe\.com\//, (route) => {
      const url = new URL(route.request().url());
      this.stripeVisits.push(url.origin + url.pathname);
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
    if (url.pathname === "/auth/v1/signup" && request.method() === "POST") {
      return this.send(route, { status: 200, body: {
        ...this.user("buyer"), email_confirmed_at: undefined, confirmed_at: undefined,
      } });
    }
    if (url.pathname === "/auth/v1/token" && request.method() === "POST") {
      const body = request.postDataJSON() as {
        email?: string; refresh_token?: string; auth_code?: string; code_verifier?: string;
      };
      const grant = url.searchParams.get("grant_type");
      if (grant === "pkce") {
        return body.auth_code === "valid-demo-code" && body.code_verifier
          ? this.send(route, { status: 200, body: this.session("buyer") })
          : this.send(route, { status: 400, body: { code: 400, error_code: "flow_state_expired", msg: "Synthetic expired sign-in code" } });
      }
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
    const id = "([0-9a-fA-F-]{36})";
    const routes: [RouteName, string, RegExp][] = [
      ["me", "GET", /^\/api\/v1\/me$/],
      ["me-patch", "PATCH", /^\/api\/v1\/me$/],
      ["listing", "GET", new RegExp(`^/api/v1/listings/${id}$`)],
      ["quote", "GET", new RegExp(`^/api/v1/listings/${id}/quote$`)],
      ["inventory", "GET", /^\/api\/v1\/seller\/listings$/],
      ["seller-get", "GET", new RegExp(`^/api/v1/seller/listings/${id}$`)],
      ["checkout", "POST", /^\/api\/v1\/checkout$/],
      ["orders", "GET", /^\/api\/v1\/orders$/],
      ["sales", "GET", /^\/api\/v1\/seller\/orders$/],
      ["order", "GET", new RegExp(`^/api/v1/orders/${id}$`)],
      ["view", "GET", new RegExp(`^/api/v1/orders/${id}/checkout$`)],
      ["cancel", "POST", new RegExp(`^/api/v1/orders/${id}/cancel$`)],
      ["ship", "POST", new RegExp(`^/api/v1/orders/${id}/ship$`)],
      ["vault-items", "GET", /^\/api\/v1\/vault\/items$/],
      ["vault-summary", "GET", /^\/api\/v1\/vault\/summary$/],
    ];
    const match = routes.find(([, verb, pattern]) => verb === method && pattern.test(url.pathname));
    if (!match) {
      this.unexpected.push(`${method} ${url.pathname}`);
      return this.send(route, failure(404, "NOT_FOUND"));
    }
    const [name, , pattern] = match;
    const target = pattern.exec(url.pathname)?.[1]?.toLowerCase();
    const account = this.account(request);
    let body: unknown;
    try {
      body = request.postData() ? request.postDataJSON() : undefined;
    } catch {
      body = request.postData();
    }
    this.calls.push({ name, method, path: url.pathname, query: Object.fromEntries(url.searchParams), account, key: request.headers()["idempotency-key"], body });

    const queued = this.injected.get(name)?.shift();
    if (queued?.hold) await queued.hold;
    if (queued?.effect) queued.effect();
    if (queued?.abort) return route.abort("failed");
    if (queued?.status) return this.send(route, fromInjected(queued));
    const reply = name === "listing" ? this.ssr("listing", url) : account ? this.handle(name, account, target, request, body, url)
      : failure(401, "UNAUTHENTICATED");
    if (queued?.commitThenAbort) return route.abort("failed");
    return this.send(route, reply);
  }

  private page(list: "orders" | "sales", account: AccountKey, url: URL): Reply {
    const orders = [...this.orders.values()]
      .filter((order) => list === "orders" ? order.buyer === account : order.seller === account && order.status === "confirmed")
      .sort((a, b) => b.created_at.localeCompare(a.created_at) || b.id.localeCompare(a.id));
    const cursor = url.searchParams.get("cursor");
    let offset = 0;
    if (cursor) {
      try {
        const parsed = JSON.parse(Buffer.from(cursor, "base64url").toString()) as { list?: string; account?: string; offset?: number };
        if (parsed.list !== list || parsed.account !== account || !Number.isSafeInteger(parsed.offset)) throw new Error("foreign cursor");
        offset = parsed.offset!;
      } catch {
        return failure(400, "INVALID_CURSOR");
      }
    }
    const items = orders.slice(offset, offset + this.pageSize).map((order) => this.summary(order));
    const next = offset + this.pageSize < orders.length
      ? Buffer.from(JSON.stringify({ list, account, offset: offset + this.pageSize })).toString("base64url") : null;
    return { status: 200, body: { items, next_cursor: next } };
  }

  private handle(name: RouteName, account: AccountKey, id: string | undefined, request: Request, body: unknown, url: URL): Reply {
    switch (name) {
      case "me":
        return { status: 200, body: this.me(account) };
      case "me-patch":
        return this.rename(account, body);
      case "inventory":
        return { status: 200, body: { items: [], next_cursor: null } };
      case "seller-get": {
        const listing = this.listings.get(id!);
        if (!listing || listing.seller !== account) return failure(404, "NOT_FOUND");
        return { status: 200, body: { ...this.publicListing(listing), seller_id: accounts[listing.seller].id, status: listing.status } };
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
      case "orders":
      case "sales":
        return this.page(name, account, url);
      case "order": {
        // The buyer, or the seller once the order is confirmed.
        const order = this.orders.get(id!);
        const visible = order && (order.buyer === account || (order.seller === account && order.status === "confirmed"));
        return visible ? { status: 200, body: this.detail(order) } : failure(404, "NOT_FOUND");
      }
      case "view": {
        const order = this.orders.get(id!);
        if (!order || order.buyer !== account) return failure(404, "NOT_FOUND");
        return { status: 200, body: this.view(order) };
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
      case "ship":
        return this.ship(account, id!, body);
      case "vault-items":
        return { status: 200, body: { items: this.vault(), next_cursor: null } };
      case "vault-summary":
        return {
          status: 200,
          body: {
            currency: "MYR", total_items: 2, priced_items: 2, unpriced_items: 0, estimated_value_minor: 167500,
            known_cost_items: 1, known_cost_minor: 70000, as_of: "2026-12-04",
          },
        };
      default:
        return failure(404, "NOT_FOUND");
    }
  }

  private me(account: AccountKey) {
    return { id: accounts[account].id, display_name: this.displayName(account), is_moderator: false };
  }

  /** PATCH /me as the API and Data Engineer describe it: trimmed, 1 to 60 characters, no control characters, no other keys. */
  private rename(account: AccountKey, body: unknown): Reply {
    const invalid = (path: string) => failure(422, "VALIDATION_FAILED", { fields: [{ path, message: "Invalid value." }] });
    if (!body || typeof body !== "object" || Array.isArray(body)) return invalid("body");
    const extra = Object.keys(body).find((key) => key !== "display_name");
    if (extra) return invalid(`body.${extra}`);
    const raw = (body as { display_name?: unknown }).display_name;
    const name = typeof raw === "string" ? raw.trim() : "";
    if (!name || [...name].length > 60 || controlCharacter.test(name)) return invalid("body.display_name");
    this.names.set(account, name);
    return { status: 200, body: this.me(account) };
  }

  private vault() {
    return [
      { id: "5b6c7d8e-9f0a-4b1c-8d2e-3f4a5b6c7d8e", variant, condition: "NM", acquisition_cost_minor: 70000, note: "Synthetic vault copy", created_at: "2026-12-02T03:00:00Z" },
      { id: "6c7d8e9f-0a1b-4c2d-9e3f-4a5b6c7d8e9f", variant, condition: "LP", acquisition_cost_minor: null, note: null, created_at: "2026-12-01T03:00:00Z" },
    ];
  }

  private ship(account: AccountKey, id: string, body: unknown): Reply {
    const order = this.orders.get(id);
    if (!order) return failure(404, "NOT_FOUND");
    if (order.buyer === account) return failure(403, "FORBIDDEN");
    if (order.seller !== account || order.status !== "confirmed") return failure(404, "NOT_FOUND");
    const invalid = (message: string) => failure(422, "VALIDATION_FAILED", { fields: [{ path: "body.tracking_reference", message }] });
    if (!body || typeof body !== "object" || Array.isArray(body)) return failure(422, "VALIDATION_FAILED", { fields: [{ path: "body", message: "Expected an object" }] });
    const extra = Object.keys(body).filter((key) => key !== "tracking_reference");
    if (extra.length) return failure(422, "VALIDATION_FAILED", { fields: extra.map((key) => ({ path: `body.${key}`, message: "Extra inputs are not permitted" })) });
    let reference: string | null = null;
    if ("tracking_reference" in body) {
      const raw = (body as { tracking_reference: unknown }).tracking_reference;
      if (typeof raw !== "string") return invalid("Input should be a valid string");
      reference = raw.trim();
      if (!reference) return invalid("String should have at least 1 character");
      if ([...reference].length > 80) return invalid("String should have at most 80 characters");
      if (controlCharacter.test(reference)) return invalid("String should not contain control characters");
    }
    if (order.shipped_at) {
      return order.tracking_reference === reference ? { status: 200, body: this.detail(order) } : failure(409, "INVALID_STATE");
    }
    order.shipped_at = new Date().toISOString();
    order.tracking_reference = reference;
    return { status: 200, body: this.detail(order) };
  }

  private reserve(account: AccountKey, key: string | undefined, body: Record<string, unknown>): Reply {
    if (!key || !uuidV4.test(key)) return failure(422, "VALIDATION_FAILED", { fields: [{ path: "header.Idempotency-Key", message: "Invalid UUID" }] });
    const hash = canonical(body);
    const committed = this.keys.get(`${account}:${key}`);
    if (committed) {
      if (committed.hash !== hash) return failure(409, "IDEMPOTENCY_KEY_REUSED");
      const order = this.orders.get(committed.order)!;
      return { status: 200, body: this.summary(order), headers: { location: `/api/v1/orders/${order.id}` } };
    }
    const listing = this.listings.get(String(body.listing_id));
    if (!listing || listing.status !== "active") return failure(404, "NOT_FOUND");
    if (listing.seller === account) return failure(403, "SELF_PURCHASE");
    if (listing.availability === "reserved") return failure(409, "LISTING_UNAVAILABLE");
    if (body.expected_listing_version !== listing.version || body.expected_total_minor !== listing.price_minor + 800) {
      return failure(409, "QUOTE_CHANGED");
    }
    listing.availability = "reserved";
    listing.version++;
    const order = this.addOrder({
      buyer: account, seller: listing.seller, listing_id: listing.id, price_minor: listing.price_minor,
      address: body.shipping_address as Record<string, unknown>, state: "preparing", expires_at: null,
    });
    this.keys.set(`${account}:${key}`, { hash, order: order.id });
    return { status: 202, body: this.summary(order), headers: { location: `/api/v1/orders/${order.id}` } };
  }
}

function ssrName(pathname: string): SsrName | undefined {
  if (pathname === "/api/v1/listings") return "listings";
  if (/^\/api\/v1\/listings\/[0-9a-f-]{36}$/.test(pathname)) return "listing";
  if (pathname === "/api/v1/catalog/sets") return "sets";
  if (pathname === "/api/v1/catalog/variants") return "variants";
  if (/^\/api\/v1\/catalog\/variants\/[0-9a-f-]{36}$/.test(pathname)) return "variant";
  if (/^\/api\/v1\/catalog\/variants\/[0-9a-f-]{36}\/prices$/.test(pathname)) return "prices";
  return undefined;
}

function reply(res: ServerResponse, value: Reply) {
  res.writeHead(value.status, {
    "content-type": "application/json", "cache-control": "no-store", "x-request-id": randomUUID(), ...value.headers,
  });
  res.end(value.body === undefined ? "" : JSON.stringify(value.body));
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
      const backend = harness.current;
      backend?.ssrReads.push(url.pathname);
      if (backend) {
        const visitor = req.headers["x-collectvault-client-ip"];
        const edgeKey = process.env.COLLECTVAULT_BROWSE_EDGE_SECRET;
        backend.browseRequests.push({
          path: url.pathname,
          visitor: typeof visitor === "string" ? visitor : undefined,
          signed: Boolean(edgeKey && req.headers["x-collectvault-browse-key"] === edgeKey),
          privateHeaders: Boolean(req.headers.authorization || req.headers.cookie || req.headers["x-vercel-forwarded-for"]),
        });
      }
      if (req.method !== "GET" || !backend) return reply(res, failure(404, "NOT_FOUND"));
      reply(res, backend.ssr(ssrName(url.pathname), url));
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
    if (process.env.VERCEL === "1") await page.setExtraHTTPHeaders({ "x-vercel-forwarded-for": "192.0.2.22" });
    await use(backend);
    harness.current = undefined;
    expect(backend.unexpected, "every request stayed inside the controlled contract").toEqual([]);
    expect(backend.stripeVisits.every((visit) => visit.startsWith("https://checkout.stripe.com/c/pay/cs_test_phase5_")),
      "only the local stand-in answered a payment page").toBe(true);
  }, { auto: true }],
});

export { expect, fit };

/** Tab forward until the target has focus, checking a visible focus ring at each stop. */
export async function tabTo(page: Page, target: Locator, limit = 60) {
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

/** Every link, button and form field in the main content has a visible or programmatic text label. */
export async function expectTextLabels(page: Page) {
  const unlabelled = await page.locator("main").evaluate((main) => {
    const controls = main.querySelectorAll<HTMLElement>("a[href], button, input:not([type=hidden]), select, textarea");
    return [...controls].filter((control) => {
      if (control instanceof HTMLInputElement || control instanceof HTMLSelectElement || control instanceof HTMLTextAreaElement) {
        return !control.labels?.length || ![...control.labels].some((label) => label.innerText.trim());
      }
      return !control.innerText.trim();
    }).map((control) => control.outerHTML.slice(0, 120));
  });
  expect(unlabelled, "controls without a text label").toEqual([]);
}

const addressText = /Demo Street|Example Block|Demo City|Demo Town|Demo Buyer|40000/;
// Covers each delivery details block in place. Playwright's `mask` option is not used: on a scrolled full-page
// capture it can land beside the block and leave the address readable.
const maskStyle = "[data-delivery-details] { position: relative !important; visibility: hidden !important; }"
  + " [data-delivery-details] * { visibility: hidden !important; }"
  + " [data-delivery-details]::after { content: \"\"; visibility: visible !important; position: absolute; inset: 0;"
  + " background: #5b5b5b; border-radius: 0.4rem; }";

/**
 * Full-page CV-10 capture with every delivery details block covered. Before the file is written the test fails if
 * any made-up address text, or field value, is still visible anywhere on the page.
 */
export async function capture(page: Page, testInfo: TestInfo, name: string, privateValues: string[] = []) {
  await fit(page);
  await page.evaluate(() => {
    (document.activeElement as HTMLElement | null)?.blur();
    window.scrollTo(0, 0);
  });
  const style = await page.addStyleTag({ content: maskStyle });
  try {
    const visible = await page.evaluate((source) => {
      const pattern = new RegExp(source);
      const shown = (element: Element) => element.checkVisibility({ visibilityProperty: true, opacityProperty: true });
      const found: string[] = [];
      const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      for (let node = walker.nextNode(); node; node = walker.nextNode()) {
        const parent = node.parentElement;
        if (parent && pattern.test(node.textContent ?? "") && parent.closest("style, script") === null && shown(parent)) found.push(`${parent.tagName}`);
      }
      for (const field of document.querySelectorAll<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>("input, textarea, select")) {
        if (pattern.test(field.value) && shown(field)) found.push(field.name || field.id);
      }
      return found;
    }, addressText.source);
    expect(visible, "made-up address text left visible in a capture").toEqual([]);
    const hasPrivateValue = await page.evaluate((values) => {
      const text = document.body.innerText;
      const shown = [...document.querySelectorAll<HTMLInputElement>("input")].filter(
        (field) => field.checkVisibility({ visibilityProperty: true, opacityProperty: true }),
      );
      return /checkout\.stripe\.com|cs_test_|eyJ[A-Za-z0-9_-]+\.eyJ/.test(text)
        || values.some((value) => text.includes(value) || shown.some((field) => field.value.includes(value)));
    }, privateValues);
    expect(hasPrivateValue, "capture contains private data").toBe(false);
    const { scrollWidth, viewportWidth } = await page.evaluate(() => ({
      scrollWidth: document.documentElement.scrollWidth, viewportWidth: window.innerWidth,
    }));
    expect(scrollWidth).toBeLessThanOrEqual(viewportWidth);
    console.log(`CV-10 ${name} ${testInfo.project.name}: document ${scrollWidth}px, viewport ${viewportWidth}px`);
    const folder = process.env.COLLECTVAULT_PHASE5_CAPTURES ?? testInfo.outputPath("captures");
    mkdirSync(folder, { recursive: true });
    await page.screenshot({ path: path.join(folder, `${name}-${testInfo.project.name}.png`), fullPage: true, animations: "disabled", caret: "hide" });
  } finally {
    await style.evaluate((element) => (element as Element).remove());
  }
}
