import type { Quote, ReserveRequest } from "@/lib/api/checkout";
import { isId } from "@/lib/collection-format";

/**
 * An unresolved reservation request. It is written before the POST and removed once the
 * server gives a definitive answer, so a lost reply or a reload can resend the same key and body.
 * It lives in this tab's session storage only and is cleared when the signed-in account changes.
 */
export type Attempt = { version: 1; key: string; body: ReserveRequest; quote: Quote };

const prefix = "collectvault:checkout:";
const uuidV4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

function storageKey(memberId: string, listingId: string) {
  return `${prefix}${memberId}:${listingId}`;
}

export function newIdempotencyKey() {
  return crypto.randomUUID();
}

function valid(value: unknown, listingId: string): value is Attempt {
  const attempt = value as Attempt | null;
  const body = attempt?.body;
  const address = body?.shipping_address;
  return attempt?.version === 1 && typeof attempt.key === "string" && uuidV4.test(attempt.key)
    && body?.listing_id === listingId && Number.isSafeInteger(body.expected_listing_version)
    && Number.isSafeInteger(body.expected_total_minor) && typeof address === "object" && address !== null
    && address.country === "MY" && attempt.quote?.listing_id === listingId
    && attempt.quote.totals?.total_minor === body.expected_total_minor
    && attempt.quote.listing_version === body.expected_listing_version;
}

/** Returns the stored attempt, null when there is none, or false when this browser blocks storage. */
export function readAttempt(memberId: string, listingId: string): Attempt | null | false {
  if (!isId(listingId)) return null;
  try {
    const raw = window.sessionStorage.getItem(storageKey(memberId, listingId));
    if (raw === null) return null;
    const parsed: unknown = JSON.parse(raw);
    if (valid(parsed, listingId)) return parsed;
    window.sessionStorage.removeItem(storageKey(memberId, listingId));
    return null;
  } catch {
    return false;
  }
}

export function saveAttempt(memberId: string, attempt: Attempt) {
  try {
    window.sessionStorage.setItem(storageKey(memberId, attempt.body.listing_id), JSON.stringify(attempt));
    return true;
  } catch {
    return false;
  }
}

export function clearAttempt(memberId: string, listingId: string) {
  try {
    window.sessionStorage.removeItem(storageKey(memberId, listingId));
  } catch {
    // Storage is unavailable, so nothing was kept.
  }
}

/** Unresolved reservation requests kept in this tab for the member, so order history can point back to them. */
export function listAttempts(memberId: string): Attempt[] {
  try {
    const storage = window.sessionStorage;
    const own = `${prefix}${memberId}:`;
    const listings: string[] = [];
    for (let index = 0; index < storage.length; index++) {
      const key = storage.key(index);
      const listingId = key?.startsWith(own) ? key.slice(own.length) : undefined;
      if (listingId && isId(listingId)) listings.push(listingId);
    }
    return listings.map((listingId) => readAttempt(memberId, listingId)).filter((attempt): attempt is Attempt => Boolean(attempt));
  } catch {
    return [];
  }
}

// A marker that the buyer left for Stripe's page from this tab. Stripe returns to the same order page, so a
// marker on arrival means the buyer is coming back from Stripe. It changes wording only: the order status still
// comes from the backend, and a marker never sets a paid state.
const paymentWindow = 45 * 60_000;

function paymentKey(memberId: string, orderId: string) {
  return `${prefix}${memberId}:payment:${orderId}`;
}

export function markPaymentStarted(memberId: string, orderId: string) {
  try {
    window.sessionStorage.setItem(paymentKey(memberId, orderId), String(Date.now()));
  } catch {
    // Storage is unavailable, so the page keeps its usual wording.
  }
}

/** Whether the buyer left for Stripe's page for this order from this tab within the last payment window. */
export function paymentStarted(memberId: string, orderId: string) {
  try {
    const started = Number(window.sessionStorage.getItem(paymentKey(memberId, orderId)));
    return Number.isFinite(started) && started > 0 && Date.now() - started < paymentWindow;
  } catch {
    return false;
  }
}

export function clearPaymentStarted(memberId: string, orderId: string) {
  try {
    window.sessionStorage.removeItem(paymentKey(memberId, orderId));
  } catch {
    // Storage is unavailable, so nothing was kept.
  }
}

/** Remove checkout requests and payment markers kept for any account other than the current one. */
export function clearCheckoutState(currentMemberId?: string) {
  try {
    const keep = currentMemberId ? `${prefix}${currentMemberId}:` : undefined;
    const storage = window.sessionStorage;
    for (let index = storage.length - 1; index >= 0; index--) {
      const key = storage.key(index);
      if (key?.startsWith(prefix) && (!keep || !key.startsWith(keep))) storage.removeItem(key);
    }
  } catch {
    // Storage is unavailable, so nothing was kept.
  }
}
