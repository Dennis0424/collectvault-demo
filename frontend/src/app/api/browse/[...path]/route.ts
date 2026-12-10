import type { NextRequest } from "next/server";
import { browseProxyPrefix } from "@/lib/api/public-client";
import { fetchPublicBrowse } from "@/lib/api/public-server";

export const dynamic = "force-dynamic";

export async function GET(request: NextRequest) {
  if (request.method !== "GET") return new Response(null, { status: 405, headers: { Allow: "GET" } });
  const { pathname, search } = request.nextUrl;
  const response = await fetchPublicBrowse(pathname.slice(browseProxyPrefix.length), search, request.headers, request.signal);
  const headers = new Headers({ "Cache-Control": "no-store" });
  for (const name of ["Content-Type", "Retry-After", "X-Request-ID"]) {
    const value = response.headers.get(name);
    if (value !== null) headers.set(name, value);
  }
  return new Response(response.body, { status: response.status, headers });
}
