import { api, assertSuccess, memberRequest, read, type Member } from "./client";
import type { paths } from "./generated/schema";

type Items = paths["/api/v1/vault/items"];
type ItemById = paths["/api/v1/vault/items/{id}"];
export type VaultItem = Items["post"]["responses"][201]["content"]["application/json"];
type SummaryPath = paths["/api/v1/vault/summary"];
export type VaultSummary = SummaryPath["get"]["responses"][200]["content"]["application/json"];
export type CopyInput = NonNullable<ItemById["patch"]["requestBody"]>["content"]["application/json"];
type CreateInput = NonNullable<Items["post"]["requestBody"]>["content"]["application/json"];

export async function getCopies(member: Member, signal: AbortSignal, cursor?: string | null) {
  return read(await memberRequest(member, signal, (options) => api.GET("/api/v1/vault/items", {
    ...options, params: { query: { cursor: cursor ?? undefined } },
  })));
}

export async function getSummary(member: Member, signal: AbortSignal) {
  return read(await memberRequest(member, signal,
    (options) => api.GET("/api/v1/vault/summary", options)));
}

export async function addCopy(member: Member, signal: AbortSignal, body: CreateInput) {
  return read(await memberRequest(member, signal,
    (options) => api.POST("/api/v1/vault/items", { ...options, body })));
}

export async function editCopy(member: Member, signal: AbortSignal, id: string, body: CopyInput) {
  return read(await memberRequest(member, signal, (options) => api.PATCH("/api/v1/vault/items/{id}", {
    ...options, params: { path: { id } }, body,
  })));
}

export async function removeCopy(member: Member, signal: AbortSignal, id: string) {
  assertSuccess(await memberRequest(member, signal, (options) => api.DELETE("/api/v1/vault/items/{id}", {
    ...options, params: { path: { id } },
  })));
}
