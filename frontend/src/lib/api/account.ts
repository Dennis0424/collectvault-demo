import type { Session, SupabaseClient } from "@supabase/supabase-js";
import { ApiError, api, apiConfigured, memberRequest, read } from "./client";
import type { operations } from "./generated/schema";

export type Account = operations["getMe"]["responses"][200]["content"]["application/json"];

export { ApiError as AccountError, apiConfigured as accountApiConfigured };

export async function getAccount(
  client: SupabaseClient,
  session: Session,
  signal: AbortSignal,
): Promise<Account> {
  const response = await memberRequest({ client, id: session.user.id }, signal,
    (options) => api.GET("/api/v1/me", options));
  const account = read(response);
  if (account.id !== session.user.id) {
    throw new ApiError(response.response.status, undefined, response.response.headers.get("X-Request-ID"));
  }
  return account;
}

export const displayNameLimit = 60;
const controlCharacter = /[\u0000-\u001f\u007f]/;

/** Trims a display name and checks it against the API's rule: 1 to 60 characters, no control characters. */
export function normalizeDisplayName(value: string): { name: string } | { problem: "empty" | "long" | "control" } {
  const name = value.trim();
  if (!name) return { problem: "empty" };
  if ([...name].length > displayNameLimit) return { problem: "long" };
  if (controlCharacter.test(name)) return { problem: "control" };
  return { name };
}

/** Saves the caller's display name through PATCH /me. Sending the current name again is allowed. */
export async function updateDisplayName(client: SupabaseClient, session: Session, signal: AbortSignal, name: string): Promise<Account> {
  const response = await memberRequest({ client, id: session.user.id }, signal,
    (options) => api.PATCH("/api/v1/me", { ...options, body: { display_name: name } }));
  const account = read(response);
  if (account.id !== session.user.id) {
    throw new ApiError(response.response.status, undefined, response.response.headers.get("X-Request-ID"));
  }
  return account;
}
