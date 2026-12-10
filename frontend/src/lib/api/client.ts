import type { SupabaseClient } from "@supabase/supabase-js";
import createClient from "openapi-fetch";
import type { paths } from "./generated/schema";

const apiOrigin = process.env.NEXT_PUBLIC_API_ORIGIN;
export const apiConfigured = Boolean(apiOrigin);
export const api = createClient<paths>({ baseUrl: apiOrigin });

type Result<T> = { data?: T; error?: unknown; response: Response };

export class ApiError extends Error {
  readonly code?: string;
  readonly requestId?: string;
  readonly retryAfterSeconds?: number;
  readonly retryAt?: number;
  readonly details?: Record<string, unknown>;

  constructor(readonly status: number, error?: unknown, requestId?: string | null, retryAfter?: string | null) {
    super("CollectVault could not complete the request.");
    const body = (error as { error?: { code?: unknown; request_id?: unknown; details?: unknown } } | null)?.error;
    this.code = typeof body?.code === "string" ? body.code : undefined;
    this.requestId = requestId ?? (typeof body?.request_id === "string" ? body.request_id : undefined);
    if (body?.details && typeof body.details === "object" && !Array.isArray(body.details)) {
      this.details = body.details as Record<string, unknown>;
    }
    if (status === 429 && retryAfter && /^\d+$/.test(retryAfter)) {
      const seconds = Number(retryAfter);
      const retryAt = Date.now() + seconds * 1000;
      if (Number.isSafeInteger(retryAt)) {
        this.retryAfterSeconds = seconds;
        this.retryAt = retryAt;
      }
    }
  }
}

export function assertSuccess(result: Result<unknown>) {
  if (!result.response.ok) {
    const { status, headers } = result.response;
    throw new ApiError(status, result.error, headers.get("X-Request-ID"), headers.get("Retry-After"));
  }
}

export function read<T>(result: Result<T>): T {
  assertSuccess(result);
  if (result.data === undefined) throw new ApiError(result.response.status);
  return result.data;
}

export type Member = { client: SupabaseClient; id: string };

export async function memberRequest<T extends Result<unknown>>(
  member: Member,
  signal: AbortSignal,
  request: (options: { headers: { Authorization: string }; cache: "no-store"; signal: AbortSignal }) => Promise<T>,
): Promise<T> {
  signal = AbortSignal.any([signal, AbortSignal.timeout(12_000)]);
  const send = (token: string) => request({
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
    signal,
  });

  const { data: { session } } = await member.client.auth.getSession();
  signal.throwIfAborted();
  if (!session || session.user.id !== member.id) throw new ApiError(401);

  let result = await send(session.access_token);
  if (result.response.status === 401) {
    signal.throwIfAborted();
    const { data: { session: refreshed } } = await member.client.auth.refreshSession();
    signal.throwIfAborted();
    if (refreshed?.user.id === member.id) result = await send(refreshed.access_token);
  }
  signal.throwIfAborted();
  return result;
}
