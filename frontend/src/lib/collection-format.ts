import type { Condition } from "./api/catalogue";

export const conditions = {
  NM: "Near Mint",
  LP: "Lightly Played",
  MP: "Moderately Played",
  HP: "Heavily Played",
  DMG: "Damaged",
} satisfies Record<Condition, string>;

export const conditionCodes = Object.keys(conditions) as Condition[];

export function isCondition(value: unknown): value is Condition {
  return typeof value === "string" && Object.hasOwn(conditions, value);
}

export function isId(value: unknown): value is string {
  return typeof value === "string" && /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(value);
}

const myr = new Intl.NumberFormat("en-MY", { style: "currency", currency: "MYR" });

export function finishLabel(value: string) {
  const label = value.replaceAll("_", " ");
  return label.charAt(0).toUpperCase() + label.slice(1);
}

export function money(minor: number) {
  return myr.format(minor / 100);
}

const utcDate = new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeZone: "UTC" });

export function observationDate(value: string) {
  return utcDate.format(new Date(value));
}
