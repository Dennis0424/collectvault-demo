import { isId } from "@/lib/collection-format";
import { ApiError, api, memberRequest, read, type Member } from "./client";
import { getCheckoutView } from "./checkout";
import type { components } from "./generated/schema";

// GET /orders, GET /seller/orders and POST /orders/{id}/ship through the shared client generated from backend/openapi.json.

type Schemas = components["schemas"];
export type OrderSummary = Schemas["OrderSummary"];
export type OrderDetail = Schemas["OrderDetail"];
export type OrderPage = Schemas["Page_OrderSummary_"];
/** The reference is optional. When present it is trimmed and 1–80 characters. */
export type ShipRequest = Schemas["ShipRequest"];

function mismatch(response: Response): never {
  // A success body for a different object is as uncertain as a lost reply.
  throw new ApiError(response.status, undefined, response.headers.get("X-Request-ID"));
}

function checkPage(page: OrderPage, response: Response, confirmedOnly: boolean) {
  if (!Array.isArray(page.items) || page.items.some((order) => !isId(order.id)
    || (confirmedOnly && order.status !== "confirmed"))) mismatch(response);
  return page;
}

/** The caller's own purchases in every state, newest first. */
export async function getPurchases(member: Member, signal: AbortSignal, cursor?: string | null) {
  const result = await memberRequest(member, signal, (options) =>
    api.GET("/api/v1/orders", { ...options, params: { query: { cursor: cursor ?? undefined } } }));
  return checkPage(read(result), result.response, false);
}

/** The caller's own confirmed sales, newest first. */
export async function getSales(member: Member, signal: AbortSignal, cursor?: string | null) {
  const result = await memberRequest(member, signal, (options) =>
    api.GET("/api/v1/seller/orders", { ...options, params: { query: { cursor: cursor ?? undefined } } }));
  return checkPage(read(result), result.response, true);
}

export const trackingLimit = 80;
// The API refuses control characters in the reference, as it does in addresses.
const controlCharacter = /[\u0000-\u001f\u007f]/;

/**
 * Trims a demo tracking reference. Returns null for none, "long" when it is over the limit, or "control"
 * when it holds a control character such as a pasted tab.
 */
export function normalizeReference(value: string): { reference: string | null } | { problem: "long" | "control" } {
  const trimmed = value.trim();
  if (!trimmed) return { reference: null };
  if ([...trimmed].length > trackingLimit) return { problem: "long" };
  if (controlCharacter.test(trimmed)) return { problem: "control" };
  return { reference: trimmed };
}

/** Marks the sale shipped once. Sending the same normalized reference again returns the current detail. */
export async function shipOrder(member: Member, signal: AbortSignal, id: string, reference: string | null) {
  const body: ShipRequest = reference === null ? {} : { tracking_reference: reference };
  const result = await memberRequest(member, signal, (options) =>
    api.POST("/api/v1/orders/{id}/ship", { ...options, params: { path: { id } }, body }));
  const order = read(result);
  if (result.response.status !== 200 || order.id.toLowerCase() !== id || order.fulfilment_status !== "shipped") mismatch(result.response);
  return order;
}

/**
 * OrderDetail names neither party, so the buyer-only status read tells them apart: the buyer gets it,
 * and anyone else gets 404 (a 403 FORBIDDEN is treated the same). Account and other failures are passed on.
 */
export async function viewerIsBuyer(member: Member, signal: AbortSignal, id: string) {
  try {
    await getCheckoutView(member, signal, id);
    return true;
  } catch (error) {
    if (error instanceof ApiError && (error.status === 404 || (error.status === 403 && error.code === "FORBIDDEN"))) return false;
    throw error;
  }
}
