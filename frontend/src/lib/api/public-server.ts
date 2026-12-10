import "server-only";

import { isIP } from "node:net";
import { headers } from "next/headers";
import createClient from "openapi-fetch";
import { isId } from "@/lib/collection-format";
import type { paths } from "./generated/schema";
import { publicReadOptions } from "./public-client";

const apiOrigin = process.env.NEXT_PUBLIC_API_ORIGIN;
const publicCollections = new Set(["/api/v1/catalog/sets", "/api/v1/catalog/variants", "/api/v1/listings"]);

function isPublicRead(path: string) {
  const variant = /^\/api\/v1\/catalog\/variants\/([^/]+)(?:\/prices)?$/.exec(path);
  const listing = /^\/api\/v1\/listings\/([^/]+)$/.exec(path);
  return publicCollections.has(path) || isId(variant?.[1]) || isId(listing?.[1]);
}

function unavailable() {
  return Response.json({ error: { code: "SERVICE_UNAVAILABLE", message: "Browsing is temporarily unavailable." } }, { status: 503 });
}

export async function fetchPublicBrowse(path: string, search: string, incoming: Headers, signal: AbortSignal) {
  if (!isPublicRead(path)) return new Response(null, { status: 404 });

  const upstream = URL.parse(apiOrigin ?? "");
  if (!upstream || !["http:", "https:"].includes(upstream.protocol) || upstream.username || upstream.password
    || upstream.pathname !== "/" || upstream.search || upstream.hash) return unavailable();

  const forwarded = new Headers({ Accept: "application/json" });
  const onVercel = process.env.VERCEL === "1";
  const edgeKey = process.env.COLLECTVAULT_BROWSE_EDGE_SECRET;
  if (onVercel || edgeKey) {
    const viewer = incoming.get("x-vercel-forwarded-for");
    if (!onVercel || upstream.protocol !== "https:" || !edgeKey || !/^[A-Za-z0-9_-]{32,128}$/.test(edgeKey)
      || !viewer || viewer.includes("%") || !isIP(viewer)) return unavailable();
    forwarded.set("X-CollectVault-Browse-Key", edgeKey);
    forwarded.set("X-CollectVault-Client-IP", viewer);
  }

  upstream.pathname = path;
  upstream.search = search;
  const options = publicReadOptions();
  try {
    return await fetch(upstream, {
      headers: forwarded,
      cache: options.cache,
      signal: AbortSignal.any([signal, options.signal]),
      redirect: "error",
    });
  } catch {
    return unavailable();
  }
}

export const browseServerApi = createClient<paths>({
  baseUrl: apiOrigin,
  async fetch(request) {
    const url = new URL(request.url);
    return fetchPublicBrowse(url.pathname, url.search, await headers(), request.signal);
  },
});
