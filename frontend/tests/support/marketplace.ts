import { expect, type APIRequestContext, type Browser, type Page, type TestInfo } from "@playwright/test";
import { syntheticEmail, useFormWithKeyboard, verifyEmail } from "./auth";

// Seller helpers for suites that run against the real local API. They mirror the Phase 3 browser steps.

export const sellerPath = "/seller/listings";
export const greenPhoto = {
  name: "synthetic-green.png",
  mimeType: "image/png",
  buffer: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAwAAAAQCAIAAACtAwlQAAAAHklEQVR4nGNwbElBQ8cfL0VDDKOKGDCFMLWNKkoBACB/TRBVtM/TAAAAAElFTkSuQmCC", "base64"),
};

export async function register(page: Page, request: APIRequestContext) {
  const email = syntheticEmail();
  await page.goto("/sign-up");
  await useFormWithKeyboard(page, "Create account", email);
  await expect(page.getByRole("heading", { name: "Check your inbox" })).toBeVisible();
  await verifyEmail(page, request, email);
  await expect(page.getByTestId("account-id")).toBeVisible();
  return email;
}

/** Publishes a listing. `created` receives its ID as soon as the draft exists, so cleanup still finds it if a later step fails. */
export async function publishListing(page: Page, description: string, price: string, created?: string[]) {
  await page.goto(`${sellerPath}/new`);
  await page.getByRole("searchbox", { name: "Find a printing" }).fill("025");
  await page.getByRole("button", { name: "Find printings" }).press("Enter");
  const printing = page.getByLabel("Exact printing");
  const option = printing.locator("option").filter({ hasText: "Reverse holo" });
  await expect(option).toHaveCount(1);
  await printing.selectOption({ label: (await option.textContent())! });
  await page.getByLabel("Price (MYR)").fill(price);
  await page.getByLabel("Description").fill(description);
  await page.getByRole("button", { name: "Create draft" }).press("Enter");
  await expect(page).toHaveURL(/\/seller\/listings\/[a-f0-9-]{36}$/);
  const id = new URL(page.url()).pathname.split("/").pop()!;
  created?.push(id);
  await page.getByLabel("Photo file", { exact: true }).setInputFiles(greenPhoto);
  await page.getByRole("button", { name: "Upload photo" }).press("Enter");
  await expect(page.getByText("Your photo is verified.")).toBeVisible();
  await page.getByRole("button", { name: "Publish listing" }).press("Enter");
  await expect(page.getByText("Listing published.")).toBeVisible();
  return id;
}

/**
 * Pauses a listing owned by the account signed in on `page`, so a suite leaves no active listing behind.
 * Draft, paused, hidden and sold listings stay as they are. A buyer's hold keeps an active listing read-only,
 * so this reloads the editor until the hold ends or `timeout` passes.
 */
export async function pauseOwnListing(page: Page, id: string, timeout = 90_000) {
  const status = page.locator("main p > strong").filter({ hasText: /^(Draft|Active|Paused|Hidden by a moderator|Sold)$/ });
  const pause = page.getByRole("button", { name: "Pause listing" });
  await expect(async () => {
    await page.goto(`${sellerPath}/${id}`);
    await expect(status).toBeVisible();
    if ((await status.textContent()) !== "Active") return;
    await expect(pause).toBeEnabled({ timeout: 2_000 });
    await pause.press("Enter");
    await expect(page.getByText("Listing paused.")).toBeVisible();
  }).toPass({ intervals: [1_000, 2_000, 4_000], timeout });
}

/** Signs in as the seller in a fresh browser context and pauses the listing, for a page that has since changed account. */
export async function pauseAsSeller(browser: Browser, testInfo: TestInfo, email: string, id: string) {
  const context = await browser.newContext({ baseURL: testInfo.project.use.baseURL, viewport: testInfo.project.use.viewport });
  try {
    const page = await context.newPage();
    await page.goto(`${sellerPath}/${id}`);
    await page.getByRole("link", { name: "Sign in to manage listings" }).press("Enter");
    await signInWithKeyboard(page, email);
    await expect(page).toHaveURL(`${sellerPath}/${id}`);
    await pauseOwnListing(page, id);
  } finally {
    await context.close();
  }
}

/**
 * Returns public listing links in result order across every marketplace page, following **Next page**.
 * With `wanted`, it stops once all of them are found. Checks built on it hold however many other listings exist.
 */
export async function resultOrder(page: Page, url: URL, wanted: string[] = []) {
  const order: string[] = [];
  const visited = new Set<string>();
  let next: string | undefined = url.href;
  while (next) {
    if (visited.has(next) || visited.size >= 50) throw new Error("Marketplace paging did not end after 50 pages.");
    visited.add(next);
    await page.goto(next);
    const results = page.getByRole("region", { name: "Available listings" });
    await expect(results.locator(".printing-list, p").first()).toBeVisible();
    await expect(results.getByRole("alert")).toHaveCount(0);
    for (const href of await results.locator('a[href^="/listings/"]:visible').evaluateAll(
      (links) => links.map((link) => link.getAttribute("href")!),
    )) if (!order.includes(href)) order.push(href);
    if (wanted.length && wanted.every((href) => order.includes(href))) break;
    const more = results.getByRole("link", { name: "Next page" }).filter({ visible: true });
    next = (await more.count()) ? new URL((await more.getAttribute("href"))!, page.url()).href : undefined;
  }
  return order;
}

/** Runs every cleanup step, then reports any that failed. */
export async function cleanUp(steps: (() => Promise<unknown>)[]) {
  const errors: unknown[] = [];
  for (const step of steps) await step().catch((error: unknown) => errors.push(error));
  if (errors.length === 1) throw errors[0];
  if (errors.length) throw new Error(`${errors.length} cleanup steps failed:\n${errors.map(String).join("\n")}`);
}

export async function signOutFromAccount(page: Page) {
  await page.goto("/account");
  await page.getByRole("button", { name: "Sign out" }).press("Enter");
  await expect(page).toHaveURL("/sign-in");
}

export async function signInWithKeyboard(page: Page, email: string) {
  await useFormWithKeyboard(page, "Sign in", email);
}
