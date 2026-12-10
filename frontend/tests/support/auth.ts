import { randomUUID } from "node:crypto";
import { expect, type APIRequestContext, type Page } from "@playwright/test";

export const authOrigin = "http://127.0.0.1:54321";
const inbox = "http://127.0.0.1:54324";
const password = "CollectVault-demo-314!";

export async function fit(page: Page) {
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth))
    .toBeLessThanOrEqual(page.viewportSize()!.width);
}

export async function useFormWithKeyboard(page: Page, submitLabel: string, email: string) {
  const emailField = page.getByLabel("Email address");
  await emailField.focus();
  const hasFocusRing = await emailField.evaluate(
    (field) => getComputedStyle(field).outlineStyle !== "none",
  );
  expect(hasFocusRing).toBe(true);
  await page.keyboard.insertText(email);
  await page.keyboard.press("Tab");
  await expect(page.getByLabel("Password", { exact: true })).toBeFocused();
  await page.keyboard.insertText(password);
  await page.keyboard.press("Tab");
  await expect(page.getByRole("button", { name: submitLabel })).toBeFocused();
  await page.keyboard.press("Enter");
}

export async function verifyEmail(page: Page, request: APIRequestContext, email: string) {
  let confirmation: string | undefined;
  await expect.poll(async () => {
    const messages = await (await request.get(inbox + "/api/v1/messages")).json();
    const match = messages.messages?.find((message: { To: { Address: string }[] }) =>
      message.To.some((recipient) => recipient.Address === email),
    );
    if (!match) return false;
    const message = await (await request.get(inbox + "/api/v1/message/" + match.ID)).json();
    confirmation = message.HTML?.match(/href="([^"]+\/auth\/v1\/verify[^"]+)"/)?.[1]
      ?.replaceAll("&amp;", "&");
    return Boolean(confirmation);
  }).toBe(true);
  expect(new URL(confirmation!).origin).toBe(authOrigin);
  await page.goto(confirmation!);
  await expect(page.getByRole("heading", { name: "Email verified" })).toBeVisible();
  await fit(page);
  await page.getByRole("link", { name: "Continue to account" }).click();
}

export function syntheticEmail() {
  return `collectvault-${randomUUID()}@example.com`;
}
