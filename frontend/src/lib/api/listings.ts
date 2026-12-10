import { ApiError, api, assertSuccess, memberRequest, read, type Member } from "./client";
import type { paths } from "./generated/schema";
import { publicReadOptions, type BrowseApi } from "./public-client";

type Browse = paths["/api/v1/listings"]["get"];
type Inventory = paths["/api/v1/seller/listings"];
type Editor = paths["/api/v1/seller/listings/{id}"];
export type ListingFilters = NonNullable<Browse["parameters"]["query"]>;
export type Listing = NonNullable<Browse["responses"][200]["content"]["application/json"]>["items"][number];
export type ManagedListing = Editor["get"]["responses"][200]["content"]["application/json"];
export type ListingCreate = NonNullable<Inventory["post"]["requestBody"]>["content"]["application/json"];
export type ListingEdit = NonNullable<Editor["patch"]["requestBody"]>["content"]["application/json"];

export async function browseListings(browse: BrowseApi, query: ListingFilters) {
  return read(await browse.GET("/api/v1/listings", { ...publicReadOptions(), params: { query } }));
}

export async function getListing(browse: BrowseApi, id: string) {
  return read(await browse.GET("/api/v1/listings/{id}", { ...publicReadOptions(), params: { path: { id } } }));
}

export async function getInventory(member: Member, signal: AbortSignal, query?: Inventory["get"]["parameters"]["query"]) {
  return read(await memberRequest(member, signal, (options) =>
    api.GET("/api/v1/seller/listings", { ...options, params: { query } })));
}

export async function createListing(member: Member, signal: AbortSignal, body: ListingCreate) {
  return read(await memberRequest(member, signal, (options) => api.POST("/api/v1/seller/listings", { ...options, body })));
}

export async function getManagedListing(member: Member, signal: AbortSignal, id: string, admin = false) {
  const path = admin ? "/api/v1/admin/listings/{id}" : "/api/v1/seller/listings/{id}";
  return read(await memberRequest(member, signal, (options) => api.GET(path, { ...options, params: { path: { id } } })));
}

export async function editListing(member: Member, signal: AbortSignal, id: string, body: ListingEdit) {
  return read(await memberRequest(member, signal, (options) =>
    api.PATCH("/api/v1/seller/listings/{id}", { ...options, params: { path: { id } }, body })));
}

export async function setListingVisibility(member: Member, signal: AbortSignal, id: string, version: number, publish: boolean) {
  const path = publish ? "/api/v1/seller/listings/{id}/publish" : "/api/v1/seller/listings/{id}/pause";
  return read(await memberRequest(member, signal, (options) =>
    api.POST(path, { ...options, params: { path: { id } }, body: { expected_version: version } })));
}

export async function uploadPhoto(member: Member, signal: AbortSignal, id: string, upload_id: string, file: File) {
  const form = new FormData();
  form.append("file", file);
  return read(await memberRequest(member, signal, (options) => api.PUT("/api/v1/seller/listings/{id}/images/{upload_id}", {
    ...options, params: { path: { id, upload_id } }, body: { file: file.name }, bodySerializer: () => form,
  })));
}

export async function removePhoto(member: Member, signal: AbortSignal, id: string, upload_id: string) {
  const result = await memberRequest(member, signal, (options) =>
    api.DELETE("/api/v1/seller/listings/{id}/images/{upload_id}", { ...options, params: { path: { id, upload_id } } }));
  assertSuccess(result);
  if (result.response.status !== 204) throw new ApiError(result.response.status);
}

export async function hideListing(member: Member, signal: AbortSignal, id: string, reason: string) {
  return read(await memberRequest(member, signal, (options) =>
    api.POST("/api/v1/admin/listings/{id}/hide", { ...options, params: { path: { id } }, body: { reason } })));
}
