import { read } from "./client";
import type { paths } from "./generated/schema";
import { publicReadOptions, type BrowseApi } from "./public-client";

type VariantsPath = paths["/api/v1/catalog/variants"];
type PricesPath = paths["/api/v1/catalog/variants/{id}/prices"];
type VariantPath = paths["/api/v1/catalog/variants/{id}"];
export type Variant = VariantPath["get"]["responses"][200]["content"]["application/json"];
export type PriceSeries = PricesPath["get"]["responses"][200]["content"]["application/json"];
export type Condition = NonNullable<PricesPath["get"]["parameters"]["query"]>["condition"];
type VariantFilters = NonNullable<VariantsPath["get"]["parameters"]["query"]>;

export async function getSets(browse: BrowseApi) {
  const first = read(await browse.GET("/api/v1/catalog/sets", {
    ...publicReadOptions(), params: { query: { limit: 50 } },
  }));
  const sets = [...first.items];
  const seenCursors = new Set<string>();
  let cursor = first.next_cursor;
  while (cursor) {
    if (seenCursors.has(cursor)) throw new Error("The set filter could not be loaded.");
    seenCursors.add(cursor);
    const page = read(await browse.GET("/api/v1/catalog/sets", {
      ...publicReadOptions(), params: { query: { limit: 50, cursor } },
    }));
    sets.push(...page.items);
    cursor = page.next_cursor;
  }
  return sets;
}

export async function getVariants(browse: BrowseApi, query: VariantFilters) {
  return read(await browse.GET("/api/v1/catalog/variants", {
    ...publicReadOptions(), params: { query },
  }));
}

export async function getVariant(browse: BrowseApi, id: string) {
  return read(await browse.GET("/api/v1/catalog/variants/{id}", {
    ...publicReadOptions(), params: { path: { id } },
  }));
}

export async function getPriceSeries(browse: BrowseApi, id: string, condition: Condition) {
  return read(await browse.GET("/api/v1/catalog/variants/{id}/prices", {
    ...publicReadOptions(), params: { path: { id }, query: { condition } },
  }));
}
