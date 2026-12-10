import createClient from "openapi-fetch";
import type { paths } from "./generated/schema";

export const browseProxyPrefix = "/api/browse";
export const browseBrowserApi = createClient<paths>({ baseUrl: browseProxyPrefix });
export type BrowseApi = Pick<typeof browseBrowserApi, "GET">;

export function publicReadOptions() {
  return { cache: "no-store", signal: AbortSignal.timeout(8_000) } as const;
}
