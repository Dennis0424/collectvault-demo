import { expect, test, type APIRequestContext, type Locator, type Page, type Request, type Route } from "@playwright/test";
import { fit, syntheticEmail, useFormWithKeyboard, verifyEmail } from "./support/auth";
import { cleanUp, pauseAsSeller, pauseOwnListing, resultOrder } from "./support/marketplace";

test.skip(process.env.COLLECTVAULT_PHASE3 !== "1", "Requires the Phase 3 local API.");

// Steps that pause listings a test published but did not finish with. They run after each test, also a failed
// or timed-out one, so later suites never find this run's listings in the marketplace.
let undo: (() => Promise<unknown>)[] = [];
test.beforeEach(() => {
  undo = [];
});
test.afterEach(async ({}, testInfo) => {
  testInfo.setTimeout(testInfo.timeout + 60_000);
  await cleanUp(undo);
});

test("marketplace and exact printing filters are usable by keyboard", async ({ page }) => {
  await page.goto("/marketplace?condition=unknown");
  await expect(page.locator("main").getByRole("alert")).toContainText("filters");
  await page.getByRole("link", { name: "Clear filters and browse again" }).press("Enter");
  const query = page.getByRole("searchbox", { name: "Search listings" });
  await query.fill("missing-phase3-printing");
  await query.press("Tab");
  await expect(page.getByLabel("Set", { exact: true })).toBeFocused();
  await page.keyboard.press("s");
  await expect(page.getByLabel("Set", { exact: true }).locator("option:checked")).toContainText("Scarlet");
  await page.keyboard.press("Tab");
  await expect(page.getByLabel("Condition", { exact: true })).toBeFocused();
  await page.keyboard.press("l");
  await expect(page.getByLabel("Condition", { exact: true })).toHaveValue("LP");
  await page.keyboard.press("Tab");
  await expect(page.getByLabel("Sort", { exact: true })).toBeFocused();
  await page.keyboard.press("h");
  await expect(page.getByLabel("Sort", { exact: true })).toHaveValue("price_desc");
  await page.keyboard.press("Tab");
  await expect(page.getByRole("button", { name: "Apply filters" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL((url) => url.searchParams.get("sort") === "price_desc"
    && url.searchParams.get("condition") === "LP" && Boolean(url.searchParams.get("set_id")));
  await expect(page.getByRole("region", { name: "Available listings" }).getByText("No listings match these filters.")).toBeVisible();
  await fit(page);

  await page.goto("/catalog?q=025");
  await page.getByRole("link", { name: /Pikachu.*Reverse holo/ }).press("Enter");
  await expect(page).toHaveURL(/\/catalog\/variants\//);
  const printing = new URL(page.url()).pathname.split("/").pop();
  await page.getByRole("link", { name: "Find listings for this printing" }).press("Enter");
  await expect(page).toHaveURL((url) => url.searchParams.get("variant_id") === printing);
  await expect(page.getByRole("main").getByText(/Exact printing.*Reverse holo/).filter({ visible: true })).toBeVisible();
  await fit(page);
});

const sellerPath = "/seller/listings";
const greenPhoto = {
  name: "synthetic-green.png",
  mimeType: "image/png",
  buffer: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAwAAAAQCAIAAACtAwlQAAAAHklEQVR4nGNwbElBQ8cfL0VDDKOKGDCFMLWNKkoBACB/TRBVtM/TAAAAAElFTkSuQmCC", "base64"),
};
const bluePhoto = {
  name: "synthetic-blue.png",
  mimeType: "image/png",
  buffer: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAwAAAAQCAIAAACtAwlQAAAAHklEQVR4nGPwS1iNht6c7ENDDKOKGDCFMLWNKloNAL4gWpDEAjtdAAAAAElFTkSuQmCC", "base64"),
};

async function activate(control: Locator) {
  await control.press("Enter");
}

async function register(page: Page, request: APIRequestContext) {
  const email = syntheticEmail();
  await page.goto("/sign-up");
  await useFormWithKeyboard(page, "Create account", email);
  await expect(page.getByRole("heading", { name: "Check your inbox" })).toBeVisible();
  await verifyEmail(page, request, email);
  await expect(page.getByTestId("account-id")).toBeVisible();
  return email;
}

async function choosePrinting(page: Page, price: string, description: string, condition = "NM") {
  await page.getByRole("searchbox", { name: "Find a printing" }).fill("025");
  await activate(page.getByRole("button", { name: "Find printings" }));
  const printing = page.getByLabel("Exact printing");
  const option = printing.locator("option").filter({ hasText: "Reverse holo" });
  await expect(option).toHaveCount(1);
  await printing.selectOption({ label: (await option.textContent())! });
  await expect(printing.locator("option:checked")).toContainText("Reverse holo");
  await printing.press("Tab");
  const select = page.getByLabel("Condition", { exact: true });
  await expect(select).toBeFocused();
  if (condition === "LP") {
    await page.keyboard.press("l");
    await expect(select).toHaveValue("LP");
  }
  await page.keyboard.press("Tab");
  const priceField = page.getByLabel("Price (MYR)");
  await expect(priceField).toBeFocused();
  await priceField.fill(price);
  await page.keyboard.press("Tab");
  const details = page.getByLabel("Description");
  await expect(details).toBeFocused();
  await details.fill(description);
}

async function draft(page: Page, description: string, price = "18.20", condition = "NM") {
  await page.goto(sellerPath);
  await activate(page.getByRole("link", { name: "Create a listing" }));
  await choosePrinting(page, price, description, condition);
  await activate(page.getByRole("button", { name: "Create draft" }));
  await expect(page).toHaveURL(/\/seller\/listings\/[a-f0-9-]{36}$/);
  await expect(page.getByRole("heading", { name: "Verified photos" })).toBeVisible();
  return new URL(page.url()).pathname.split("/").pop()!;
}

async function photoAndPublish(page: Page) {
  await expect(page.getByRole("button", { name: "Publish listing" })).toBeDisabled();
  await page.getByLabel("Photo file", { exact: true }).setInputFiles(greenPhoto);
  await activate(page.getByRole("button", { name: "Upload photo" }));
  await expect(page.getByText("Your photo is verified.")).toBeVisible();
  await expect(page.getByRole("img", { name: /seller photo 1/i })).toBeVisible();
  await activate(page.getByRole("button", { name: "Publish listing" }));
  await expect(page.getByText("Listing published.")).toBeVisible();
}

test("two sellers publish, browse and manage their own listings", async ({ page, browser, request }, testInfo) => {
  test.setTimeout(90_000);
  const other = await browser.newContext({ baseURL: testInfo.project.use.baseURL,
    viewport: page.viewportSize()! });
  const buyer = await other.newPage();
  const paused = new Set<string>();
  let first = "";
  let second = "";
  undo.push(
    async () => { if (first && !paused.has(first)) await pauseOwnListing(page, first, 30_000); },
    async () => { if (second && !paused.has(second)) await pauseOwnListing(buyer, second, 30_000); },
    () => other.close(),
  );
  const firstEmail = await register(page, request);
  await page.goto(sellerPath);
  await expect(page.getByText("You haven’t created any listings.")).toBeVisible();
  first = await draft(page, "Phase 3 first seller", "19.20");
  await fit(page);
  await buyer.goto(`/listings/${first}`);
  await expect(buyer.getByRole("heading", { name: "Listing unavailable" })).toBeVisible();

  await page.getByLabel("Photo file", { exact: true }).setInputFiles({
    name: "invalid.png", mimeType: "image/png", buffer: Buffer.from("not a decodable card photo"),
  });
  await activate(page.getByRole("button", { name: "Upload photo" }));
  await expect(page.locator("main").getByRole("alert")).toContainText("JPEG, PNG or WebP");
  await photoAndPublish(page);

  const secondEmail = await register(buyer, request);
  await buyer.goto(`${sellerPath}/${first}`);
  await expect(buyer.locator("main").getByRole("alert")).toContainText("unavailable to this account");
  await expect(buyer.getByText("Phase 3 first seller")).toHaveCount(0);
  second = await draft(buyer, "Phase 3 second seller", "31.80", "LP");
  await photoAndPublish(buyer);

  const firstPublic = `/listings/${first}`;
  const secondPublic = `/listings/${second}`;
  await page.goto(`${firstPublic}`);
  // The streamed copy React keeps hidden until it reveals the page also matches unscoped text.
  await expect(page.getByText("Phase 3 first seller").filter({ visible: true })).toBeVisible();
  await expect(page.getByText("Available", { exact: true }).filter({ visible: true })).toBeVisible();
  const publicPhoto = page.getByRole("img", { name: /Pikachu, seller photo/i });
  await expect.poll(() => publicPhoto.evaluate((img: HTMLImageElement) => img.complete && img.naturalWidth > 0)).toBe(true);
  await expect(page.getByRole("main")).not.toContainText(firstEmail);
  await expect(page.getByRole("main")).not.toContainText(secondEmail);
  await fit(page);
  await page.screenshot({ path: testInfo.outputPath("public-listing.png") });
  const printingLink = page.getByRole("link", { name: /Pikachu.*Reverse holo/ });
  await activate(printingLink);
  await activate(page.getByRole("link", { name: "Find listings for this printing" }));
  await expect(page.getByRole("main").getByText(/Exact printing.*Reverse holo/).filter({ visible: true })).toBeVisible();
  const filterUrl = new URL(page.url());
  expect(await resultOrder(page, filterUrl, [firstPublic, secondPublic])).toEqual(expect.arrayContaining([firstPublic, secondPublic]));
  // Other runs' listings may fill the first pages, so compare the two listings' relative order across all pages.
  const ordered = async (sort: string, expected: string[]) => {
    filterUrl.searchParams.set("q", "025");
    filterUrl.searchParams.set("sort", sort);
    const order = await resultOrder(page, filterUrl, expected);
    expect(order.filter((href) => expected.includes(href))).toEqual(expected);
  };
  await ordered("price_asc", [firstPublic, secondPublic]);
  await ordered("price_desc", [secondPublic, firstPublic]);
  await ordered("newest", [secondPublic, firstPublic]);
  filterUrl.searchParams.set("condition", "LP");
  const lightlyPlayed = await resultOrder(page, filterUrl);
  expect(lightlyPlayed).toContain(secondPublic);
  expect(lightlyPlayed).not.toContain(firstPublic);
  await fit(page);

  const staleTab = await page.context().newPage();
  await page.goto(`${sellerPath}/${first}`);
  await staleTab.goto(`${sellerPath}/${first}`);
  await expect(staleTab.getByLabel("Price (MYR)")).toHaveValue("19.20");
  await expect(page.getByLabel("Condition", { exact: true })).toBeDisabled();
  await page.getByLabel("Price (MYR)").fill("20.10");
  await activate(page.getByRole("button", { name: "Save details" }));
  await expect(page.getByText("Listing details saved.")).toBeVisible();
  await staleTab.getByLabel("Price (MYR)").fill("22.50");
  await activate(staleTab.getByRole("button", { name: "Save details" }));
  await expect(staleTab.locator("main").getByRole("alert")).toContainText("This listing changed");
  await expect(staleTab.getByLabel("Price (MYR)")).toHaveValue("22.50");
  await fit(staleTab);
  await activate(staleTab.getByRole("button", { name: "Load latest listing" }));
  await expect(staleTab.getByLabel("Price (MYR)")).toHaveValue("20.10");
  await expect(staleTab.getByRole("button", { name: "Save details" })).toBeDisabled();
  await activate(staleTab.getByRole("button", { name: "Pause listing" }));
  await expect(staleTab.getByText("Listing paused.")).toBeVisible();
  paused.add(first);
  await staleTab.close();

  await page.goto(firstPublic);
  await expect(page.getByRole("heading", { name: "Listing unavailable" })).toBeVisible();
  filterUrl.searchParams.delete("condition");
  expect(await resultOrder(page, filterUrl)).not.toContain(firstPublic);
  await buyer.goto(`${sellerPath}/${second}`);
  await activate(buyer.getByRole("button", { name: "Pause listing" }));
  await expect(buyer.getByText("Listing paused.")).toBeVisible();
  paused.add(second);

  await page.goto(sellerPath);
  await expect(page.locator(`a[href="${sellerPath}/${first}"]`)).toBeVisible();
  await expect(page.locator(`a[href="${sellerPath}/${second}"]`)).toHaveCount(0);
  await page.goto("/account");
  await activate(page.getByRole("button", { name: "Sign out" }));
  await expect(page).toHaveURL("/sign-in");
  await page.goBack();
  await page.goto(`${sellerPath}/${first}`);
  await expect(page.getByRole("link", { name: "Sign in to manage listings" })).toBeVisible();
  await activate(page.getByRole("link", { name: "Sign in to manage listings" }));
  await useFormWithKeyboard(page, "Sign in", secondEmail);
  await expect(page).toHaveURL(`${sellerPath}/${first}`);
  await expect(page.locator("main").getByRole("alert")).toContainText("unavailable to this account");
  await fit(page);
});

test("an uncertain draft survives reload until inventory is refreshed and reviewed", async ({ page, request }) => {
  await register(page, request);
  const creates = /\/api\/v1\/seller\/listings(?:\?.*)?$/;
  let submissions = 0;
  let failInventory = true;
  await page.route(creates, async (route) => {
    if (route.request().method() === "POST") {
      submissions++;
      const result = await route.fetch({ maxRetries: 0 });
      expect(result.status()).toBe(201);
      if (submissions === 1) await route.abort("failed");
      else await route.fulfill({ response: result });
    } else if (failInventory) {
      failInventory = false;
      await route.abort("failed");
    } else {
      await route.continue();
    }
  });
  await page.goto(`${sellerPath}/new`);
  await choosePrinting(page, "15.60", "Phase 3 ambiguous draft");
  await activate(page.getByRole("button", { name: "Create draft" }));
  await expect(page.getByRole("heading", { name: "Review a previous draft attempt" })).toBeVisible();
  await expect.poll(() => submissions).toBe(1);
  await page.reload();
  const create = page.getByRole("button", { name: "Create draft" });
  const allow = page.getByRole("button", { name: "I reviewed my listings. Let me create a new draft" });
  await expect(create).toBeDisabled();
  const refresh = page.getByRole("button", { name: "Refresh my listings" });
  await activate(refresh);
  await expect(page.locator("main").getByRole("alert")).toContainText("couldn’t refresh your listings");
  await expect(allow).toHaveCount(0);
  await activate(refresh);
  await expect(page.getByRole("link", { name: /Pikachu.*Reverse holo/ })).toBeVisible();
  await expect(create).toBeDisabled();
  expect(submissions).toBe(1);
  await fit(page);
  await activate(allow);
  await choosePrinting(page, "15.60", "Phase 3 deliberate second draft");
  await activate(create);
  await expect(page).toHaveURL(/\/seller\/listings\/[a-f0-9-]{36}$/);
  expect(submissions).toBe(2);
});

test("photo recovery confirms a committed upload and reuses the original file and ID after a lost request", async ({ page, request }) => {
  test.setTimeout(65_000);
  await register(page, request);
  const id = await draft(page, "Phase 3 ambiguous photo");
  const uploads: string[] = [];
  await page.route("**/api/v1/seller/listings/*/images/*", async (route) => {
    if (route.request().method() !== "PUT") return route.continue();
    uploads.push(new URL(route.request().url()).pathname.split("/").pop()!);
    if (uploads.length === 2) return route.abort("failed");
    const result = await route.fetch({ maxRetries: 0 });
    expect(result.status()).toBe(201);
    if (uploads.length === 1) await route.abort("failed");
    else await route.fulfill({ response: result });
  });
  await page.getByLabel("Photo file", { exact: true }).setInputFiles(greenPhoto);
  await activate(page.getByRole("button", { name: "Upload photo" }));
  await expect(page.getByRole("heading", { name: "Review the previous upload" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Load latest listing" })).toBeVisible();
  await page.goto(`${sellerPath}/${id.toUpperCase()}`);
  await expect(page.getByRole("button", { name: "Publish listing" })).toBeDisabled();
  await activate(page.getByRole("button", { name: "Refresh photos" }));
  await expect(page.getByText("Your photo is verified.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Publish listing" })).toBeEnabled();
  expect(uploads).toHaveLength(1);

  await fit(page);
});

test("unacknowledged discard survives reload and a late upload stays discarded after confirmation", async ({ page, request }) => {
  await register(page, request);
  const id = await draft(page, "Phase 3 interrupted discard");
  await page.getByLabel("Photo file", { exact: true }).setInputFiles(greenPhoto);
  await activate(page.getByRole("button", { name: "Upload photo" }));
  await expect(page.getByText("Your photo is verified.")).toBeVisible();

  let delayed: Request | undefined;
  let discards = 0;
  const controlledDiscard = process.env.PHASE3_CONTROL_DISCARD === "1";
  await page.route(`**/api/v1/seller/listings/${id}/images/*`, async (route) => {
    const req = route.request();
    if (req.method() === "PUT") {
      delayed = req;
      return route.abort("failed");
    }
    expect(req.url()).toBe(delayed?.url());
    discards++;
    if (discards === 1) {
      return route.fulfill({ status: 404, json: { error: { code: "NOT_FOUND" } } });
    }
    const result = controlledDiscard ? undefined : await route.fetch({ maxRetries: 0 });
    if (result) expect(result.status()).toBe(204);
    if (discards === 2) return route.abort("failed");
    await route.fulfill(result ? { response: result } : { status: 204 });
  });

  await page.getByLabel("Photo file", { exact: true }).setInputFiles(bluePhoto);
  await activate(page.getByRole("button", { name: "Upload photo" }));
  await expect(page.getByRole("button", { name: "Load latest listing" })).toBeVisible();
  await activate(page.getByRole("button", { name: "Load latest listing" }));
  const remove = page.getByRole("button", { name: "Remove previous upload" });
  await expect(remove).toBeEnabled();
  await activate(remove);
  const alert = page.locator("main").getByRole("alert");
  await expect(alert).toContainText("couldn’t confirm the discard");
  await expect(page.getByRole("button", { name: "Publish listing" })).toBeDisabled();
  await expect(page.getByRole("button", { name: "Upload photo" })).toHaveCount(0);

  await expect(remove).toBeEnabled();
  await activate(remove);
  await expect.poll(() => discards).toBe(2);
  await expect(alert).toContainText("couldn’t confirm the discard");
  await page.reload();
  await expect(page.getByRole("heading", { name: "Discard awaiting confirmation" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Publish listing" })).toBeDisabled();
  await expect(page.getByRole("button", { name: "Retry same upload" })).toHaveCount(0);
  await activate(page.getByRole("button", { name: "Refresh photos" }));
  await expect(page.getByRole("heading", { name: "Discard awaiting confirmation" })).toBeVisible();
  await expect(remove).toBeEnabled();
  await activate(remove);
  await expect(page.getByText("Photo removed.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Publish listing" })).toBeEnabled();
  expect(discards).toBe(3);

  if (!controlledDiscard) {
    expect(delayed).toBeDefined();
    const headers = await delayed!.allHeaders();
    const result = await request.put(delayed!.url(), {
      headers: { authorization: headers.authorization },
      multipart: { file: bluePhoto },
    });
    expect(result.status()).toBe(409);
    expect((await result.json()).error.code).toBe("UPLOAD_ID_REUSED");
    await activate(page.getByRole("button", { name: "Refresh photos" }));
    await expect(page.getByText("Latest listing loaded.")).toBeVisible();
    await expect(page.getByRole("img", { name: /seller photo 2/i })).toHaveCount(0);
  }
  await fit(page);
});

function rateLimit(route: Route, seconds: number) {
  return route.fulfill({
    status: 429,
    headers: { "Retry-After": String(seconds), "Access-Control-Expose-Headers": "Retry-After" },
    json: { error: { code: "RATE_LIMITED" } },
  });
}

test("429 preserves upload recovery and allows removal during a signing cooldown", async ({ page, request }) => {
  await register(page, request);
  const id = await draft(page, "Phase 3 photo cooldown");
  await page.getByLabel("Photo file", { exact: true }).setInputFiles(greenPhoto);
  await activate(page.getByRole("button", { name: "Upload photo" }));
  await expect(page.getByText("Your photo is verified.")).toBeVisible();
  await page.clock.install();

  const uploads: string[] = [];
  let deletes = 0;
  let limitRead = false;
  let limitedReads = 0;
  await page.route(`**/api/v1/seller/listings/${id}`, (route) => {
    if (!limitRead || route.request().method() !== "GET") return route.continue();
    limitedReads++;
    limitRead = false;
    return rateLimit(route, 30);
  });
  await page.route(`**/api/v1/seller/listings/${id}/images/*`, async (route) => {
    if (route.request().method() === "DELETE") {
      expect(route.request().url()).toBe(uploads[0]);
      deletes++;
      if (process.env.PHASE3_CONTROL_DISCARD === "1") return route.fulfill({ status: 204 });
      return route.continue();
    }
    uploads.push(route.request().url());
    if (uploads.length === 1) return route.abort("failed");
    return rateLimit(route, 120);
  });

  await page.getByLabel("Photo file", { exact: true }).setInputFiles(bluePhoto);
  await activate(page.getByRole("button", { name: "Upload photo" }));
  await expect(page.getByRole("button", { name: "Load latest listing" })).toBeVisible();
  await activate(page.getByRole("button", { name: "Load latest listing" }));
  const retry = page.getByRole("button", { name: "Retry same upload" });
  await activate(retry);
  await expect(page.locator("main").getByRole("alert")).toContainText("120 seconds");
  await expect(retry).toBeDisabled();
  await expect(page.getByRole("heading", { name: "Review the previous upload" })).toBeVisible();
  expect(uploads).toEqual([uploads[0], uploads[0]]);

  limitRead = true;
  const refresh = page.getByRole("button", { name: "Refresh photos" });
  await activate(refresh);
  await expect(page.locator("main").getByRole("alert")).toContainText("30 seconds");
  await expect(refresh).toBeDisabled();
  await expect(page.getByRole("button", { name: "Publish listing" })).toBeDisabled();

  await activate(page.getByRole("button", { name: "Remove previous upload" }));
  await expect(page.getByText("Photo removal confirmed.", { exact: false })).toBeVisible();
  expect(deletes).toBe(1);
  expect(limitedReads).toBe(1);
  const load = page.getByRole("button", { name: "Load latest listing" });
  await expect(load).toBeDisabled();
  await page.clock.fastForward(31_000);
  await activate(load);
  await expect(page.getByText("Latest listing loaded.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Publish listing" })).toBeEnabled();
  await page.getByLabel("Photo file", { exact: true }).setInputFiles(bluePhoto);
  await expect(page.getByRole("button", { name: "Upload photo" })).toBeDisabled();
  await page.clock.fastForward(90_000);
  await expect(page.getByRole("button", { name: "Upload photo" })).toBeEnabled();
  expect(uploads).toHaveLength(2);
  await fit(page);
});

test("moderators recover a committed hide with a reason after its reply is lost", async ({ page, browser, request }, testInfo) => {
  const email = process.env.COLLECTVAULT_PHASE3_MODERATOR_EMAIL;
  const password = process.env.COLLECTVAULT_PHASE3_MODERATOR_PASSWORD;
  test.skip(!email || !password, "A local synthetic moderator is required.");
  test.setTimeout(65_000);
  const sellerEmail = await register(page, request);
  const id = await draft(page, "Phase 3 moderation");
  let hidden = false;
  // The page changes to the moderator, so an unfinished run pauses the listing as its seller.
  undo.push(async () => { if (!hidden) await pauseAsSeller(browser, testInfo, sellerEmail, id); });
  await photoAndPublish(page);
  await page.goto(`/admin/listings/${id}`);
  await expect(page.locator("main").getByRole("alert")).toContainText("doesn’t have permission");
  await expect(page.getByLabel("Reason for hiding")).toHaveCount(0);
  await page.goto("/account");
  await expect(page.getByRole("link", { name: "Moderate listings" })).toHaveCount(0);
  await activate(page.getByRole("button", { name: "Sign out" }));
  await expect(page).toHaveURL("/sign-in");
  await page.getByLabel("Email address").fill(email!);
  await page.getByLabel("Password", { exact: true }).fill(password!);
  await activate(page.getByRole("button", { name: "Sign in" }));
  await activate(page.getByRole("link", { name: "Moderate listings" }));
  await page.getByLabel("Listing ID").fill("not-a-listing");
  await activate(page.getByRole("button", { name: "Look up listing" }));
  await expect(page.locator("main").getByRole("alert")).toContainText("Enter a valid listing ID");
  await page.getByLabel("Listing ID").fill(id.toUpperCase());
  await activate(page.getByRole("button", { name: "Look up listing" }));
  await expect(page).toHaveURL(`/admin/listings/${id}`);
  const reason = page.getByLabel("Reason for hiding");
  await reason.fill("   ");
  await activate(page.getByRole("button", { name: "Hide listing" }));
  await expect(page.locator("main").getByRole("alert")).toContainText("Enter a reason");
  await reason.fill("  Phase 3 synthetic moderation check  ");
  await reason.press("Tab");
  const hide = page.getByRole("button", { name: "Hide listing" });
  await expect(hide).toBeFocused();
  let hides = 0;
  await page.route(`**/api/v1/admin/listings/${id}/hide`, async (route) => {
    expect(route.request().postDataJSON()).toEqual({ reason: "Phase 3 synthetic moderation check" });
    hides++;
    const result = await route.fetch({ maxRetries: 0 });
    expect(result.status()).toBe(200);
    hidden = true;
    await route.abort("failed");
  });
  await page.keyboard.press("Enter");
  await expect(page.locator("main").getByRole("alert")).toContainText("couldn’t confirm the hide");
  await expect(hide).toBeDisabled();
  await expect(page.getByText("Listing hidden from the marketplace.", { exact: true })).toHaveCount(0);
  await page.clock.install();
  let limitRefresh = true;
  await page.route(`**/api/v1/admin/listings/${id}`, (route) => {
    if (!limitRefresh || route.request().method() !== "GET") return route.continue();
    limitRefresh = false;
    return rateLimit(route, 15);
  });
  const refresh = page.getByRole("button", { name: "Refresh listing" });
  await expect(refresh).toBeVisible();
  await activate(refresh);
  await expect(page.locator("main").getByRole("alert")).toContainText("15 seconds");
  await expect(refresh).toBeDisabled();
  await expect(hide).toBeDisabled();
  await page.clock.fastForward(16_000);
  await expect(refresh).toBeEnabled();
  await activate(refresh);
  await expect(page.getByRole("status").filter({ hasText: "Listing hidden from the marketplace." })).toBeVisible();
  await expect(hide).toHaveCount(0);
  expect(hides).toBe(1);
  await fit(page);
  await page.screenshot({ path: testInfo.outputPath("moderated-listing.png") });
  await page.goto(`/listings/${id}`);
  await expect(page.getByRole("heading", { name: "Listing unavailable" })).toBeVisible();
  expect(await resultOrder(page, new URL("/marketplace?q=Pikachu", page.url()))).not.toContain(`/listings/${id}`);
});

test("controlled held listing stays read-only and can refresh after the hold clears", async ({ page, request }) => {
  await register(page, request);
  const sellerId = await page.getByTestId("account-id").innerText();
  const variantResponse = await request.get("http://127.0.0.1:8000/api/v1/catalog/variants", { params: { q: "025" } });
  expect(variantResponse.ok()).toBe(true);
  const { items: variants } = await variantResponse.json();
  const id = "05f60049-67d8-40c4-aa1a-414c0d087a52";
  let reserved = true;
  let requests = 0;
  await page.route(`**/api/v1/seller/listings/${id}`, async (route) => {
    expect(route.request().method()).toBe("GET");
    requests++;
    await route.fulfill({ json: {
      id,
      variant: variants.find((variant: { finish: string }) => variant.finish === "reverse_holo"),
      seller_id: sellerId,
      seller_display_name: "Synthetic hold seller",
      condition: "NM",
      price_minor: 2460,
      currency: "MYR",
      description: "Synthetic reserved card",
      version: reserved ? 2 : 3,
      availability: reserved ? "reserved" : "available",
      status: "active",
      photos: [],
      created_at: "2026-12-01T01:00:00Z",
    } });
  });
  await page.goto(`${sellerPath}/${id}`);
  await expect(page.getByText("This listing is read-only.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Save details" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Pause listing" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Upload photo" })).toHaveCount(0);
  await fit(page);
  reserved = false;
  await activate(page.getByRole("button", { name: "Refresh listing" }));
  await expect(page.getByLabel("Price (MYR)")).toHaveValue("24.60");
  await expect(page.getByRole("button", { name: "Pause listing" })).toBeEnabled();
  expect(requests).toBe(2);
});
