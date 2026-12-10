import { isId } from "@/lib/collection-format";
import { api, ApiError, memberRequest, read, type Member } from "./client";
import type { components } from "./generated/schema";

type Schemas = components["schemas"];
export type Totals = Schemas["Totals"];
export type ItemSnapshot = Schemas["ItemSnapshot"];
export type Quote = Schemas["Quote"];
export type ShippingAddress = Schemas["ShippingAddress"];
export type ReserveRequest = Schemas["ReserveRequest"];
export type OrderSummary = Schemas["OrderSummary"];
export type OrderDetail = Schemas["OrderDetail"];
export type CheckoutView = Schemas["CheckoutView"];

function mismatch(response: Response): never {
  // A success body for a different object is as uncertain as a lost reply.
  throw new ApiError(response.status, undefined, response.headers.get("X-Request-ID"));
}

export async function getQuote(member: Member, signal: AbortSignal, listingId: string): Promise<Quote> {
  const result = await memberRequest(member, signal, (options) =>
    api.GET("/api/v1/listings/{id}/quote", { ...options, params: { path: { id: listingId } } }));
  const quote = read(result);
  if (quote.listing_id.toLowerCase() !== listingId) mismatch(result.response);
  return quote;
}

export async function reserve(member: Member, signal: AbortSignal, key: string, body: ReserveRequest) {
  const result = await memberRequest(member, signal, (options) => api.POST("/api/v1/checkout", {
    ...options, params: { header: { "Idempotency-Key": key } }, body,
  }));
  const order = read(result);
  const { status } = result.response;
  if ((status !== 200 && status !== 202) || !isId(order.id) || order.listing_id.toLowerCase() !== body.listing_id) {
    mismatch(result.response);
  }
  return order;
}

export async function getOrder(member: Member, signal: AbortSignal, id: string): Promise<OrderDetail> {
  const result = await memberRequest(member, signal, (options) =>
    api.GET("/api/v1/orders/{id}", { ...options, params: { path: { id } } }));
  const order = read(result);
  if (order.id.toLowerCase() !== id) mismatch(result.response);
  return order;
}

export async function getCheckoutView(member: Member, signal: AbortSignal, id: string): Promise<CheckoutView> {
  const result = await memberRequest(member, signal, (options) =>
    api.GET("/api/v1/orders/{id}/checkout", { ...options, params: { path: { id } } }));
  const view = read(result);
  if (view.order_id.toLowerCase() !== id) mismatch(result.response);
  return view;
}

export async function cancelOrder(member: Member, signal: AbortSignal, id: string) {
  const result = await memberRequest(member, signal, (options) =>
    api.POST("/api/v1/orders/{id}/cancel", { ...options, params: { path: { id } } }));
  const order = read(result);
  const { status } = result.response;
  if ((status !== 200 && status !== 202) || order.id.toLowerCase() !== id) mismatch(result.response);
  return { order, status };
}

/** Accept only a Stripe-hosted Checkout page, so a malformed response cannot redirect elsewhere. */
export function stripeCheckoutUrl(value: string | null) {
  if (!value) return undefined;
  try {
    const url = new URL(value);
    return url.protocol === "https:" && url.hostname === "checkout.stripe.com" && !url.username && !url.password
      ? url.href : undefined;
  } catch {
    return undefined;
  }
}
