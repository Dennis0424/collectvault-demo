import { expect, test, type APIRequestContext, type Locator, type Page } from "@playwright/test";
import { fit, syntheticEmail, useFormWithKeyboard, verifyEmail } from "./support/auth";

const api = "http://127.0.0.1:8000/api/v1";
const setName = "Scarlet & Violet—151";
const printing = /Pikachu Scarlet & Violet—151 · #025 · Reverse holo/;

test.skip(process.env.COLLECTVAULT_PHASE2 !== "1", "Requires the hydrated Phase 2 local stack.");

async function activate(control: Locator) {
  await control.focus();
  await control.press("Enter");
}

async function chooseByKey(select: Locator, key: string, label: string) {
  await expect(async () => {
    await select.press(key);
    expect(await select.locator("option:checked").textContent()).toBe(label);
  }).toPass({ timeout: 4_000 });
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

async function search(page: Page, text: string) {
  const field = page.getByRole("searchbox", { name: "Search cards" });
  await field.fill(text);
  await field.press("Enter");
  await expect(page).toHaveURL((url) => url.searchParams.get("q") === text);
}

async function fillCopy(form: Locator, note: string, cost: string, selectDamaged = false) {
  const condition = form.getByLabel("Copy condition");
  await condition.focus();
  if (selectDamaged) {
    await chooseByKey(condition, "d", "Damaged (DMG)");
    await expect(condition).toHaveValue("DMG");
  }
  await condition.press("Tab");
  const costField = form.getByLabel("Acquisition cost (MYR)");
  await expect(costField).toBeFocused();
  await costField.fill(cost);
  await costField.press("Tab");
  const noteField = form.getByLabel("Private note");
  await expect(noteField).toBeFocused();
  await noteField.fill(note);
  await noteField.press("Tab");
}

test("real catalogue and vault journey", async ({ page, request }, testInfo) => {
  await page.goto("/");
  await activate(page.getByRole("main").getByRole("link", { name: "Browse catalogue" }));
  await expect(page.getByRole("heading", { name: "Catalogue" })).toBeVisible();
  await fit(page);

  const html = await request.get("/catalog?q=025");
  expect(await html.text()).toContain("Pikachu");

  await activate(page.getByRole("link", { name: "Next page" }));
  await expect(page).toHaveURL((url) => url.searchParams.has("cursor"));
  await activate(page.getByRole("link", { name: "First page" }));
  await expect(page).toHaveURL("/catalog");
  await page.goto("/catalog?cursor=expired");
  await expect(page.getByRole("link", { name: "Return to first results" })).toBeVisible();
  await activate(page.getByRole("link", { name: "Return to first results" }));

  await search(page, "not-a-printing");
  await expect(page.getByText("No printings match these filters.")).toBeVisible();
  await search(page, "Charizard");
  await expect(page.getByRole("link", { name: /Charizard Base Set/ })).toBeVisible();
  await search(page, "Base Set");
  await expect(page.getByRole("link", { name: /Charmander Base Set/ })).toBeVisible();
  await search(page, "025");
  const filter = page.getByLabel("Set", { exact: true });
  await filter.focus();
  await chooseByKey(filter, "s", setName);
  await expect(filter.locator("option:checked")).toHaveText(setName);
  await filter.press("Tab");
  const submitSearch = page.getByRole("button", { name: "Search", exact: true });
  await expect(submitSearch).toBeFocused();
  await submitSearch.press("Enter");
  await expect(page).toHaveURL((url) => Boolean(url.searchParams.get("set")));
  await expect(page.getByRole("link", { name: printing })).toBeVisible();
  await activate(page.getByRole("link", { name: printing }));
  await expect(page.getByRole("heading", { name: "Pikachu", level: 1, exact: true })).toBeVisible();
  await expect(page.getByText("Reverse holo", { exact: true })).toBeVisible();
  await fit(page);
  const printingPath = new URL(page.url()).pathname;

  const prices = page.getByRole("table", { name: "Dated observations for Near Mint" });
  const now = new Date().toISOString().slice(0, 10);
  const lastDemoDate = "2026-11-27";
  const within = (days: number) => Date.parse(now) >= Date.parse(lastDemoDate)
    && Date.parse(now) - Date.parse(lastDemoDate) < days * 86_400_000;
  if (within(90)) {
    await expect(prices.getByText("Demo seed").first()).toBeVisible();
    await expect(prices.getByText("27 Nov 2026")).toBeVisible();
    await expect(prices.getByText(/RM\s*15\.00/)).toBeVisible();
    await page.getByRole("region", { name: "Demo price history" }).screenshot({
      path: testInfo.outputPath("demo-price-history.png"),
    });
  }
  const priceCondition = page.getByLabel("Price condition");
  await priceCondition.focus();
  await chooseByKey(priceCondition, "d", "Damaged (DMG)");
  await priceCondition.press("Tab");
  await expect(page.getByRole("button", { name: "Show prices" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByText("No demo observations for Damaged in this period.")).toBeVisible();

  const first = await register(page, request);
  await activate(page.getByRole("link", { name: "Open vault" }));
  await expect(page.getByText("Your vault is empty.", { exact: false })).toBeVisible();
  await page.goto("/account");
  await activate(page.getByRole("button", { name: "Sign out" }));
  await expect(page).toHaveURL("/sign-in");
  await page.goto(printingPath);
  await activate(page.getByRole("link", { name: "Sign in to add a copy" }));
  await useFormWithKeyboard(page, "Sign in", first);
  await expect(page).toHaveURL(printingPath);

  const firstNote = "Synthetic keeper copy";
  const secondNote = "Synthetic free copy";
  const editedNote = "Synthetic edited copy";
  const copyIds = new Set<string>();
  for (const [note, cost] of [[firstNote, ""], [secondNote, "0"]]) {
    const add = page.getByRole("region", { name: "Add a copy" });
    await fillCopy(add, note, cost);
    await expect(add.getByRole("button", { name: "Add to vault" })).toBeFocused();
    const created = page.waitForResponse((response) => response.url() === api + "/vault/items"
      && response.request().method() === "POST" && response.status() === 201);
    await page.keyboard.press("Enter");
    const row = await (await created).json();
    copyIds.add(row.id);
    await expect(page).toHaveURL("/vault");
    await expect(page.getByText(note, { exact: true })).toBeVisible();
    await fit(page);
    if (note === firstNote) {
      await expect(page.getByRole("article").filter({ hasText: note })).toContainText("Unknown cost");
      await activate(page.getByRole("link", { name: "Pikachu", exact: true }));
    }
  }

  expect(copyIds.size).toBe(2);
  const summary = page.getByRole("region", { name: "Collection summary" });
  const copies = page.getByRole("region", { name: "Your copies" });
  const second = copies.getByRole("article").filter({ hasText: secondNote });
  await expect(copies.getByRole("article")).toHaveCount(2);
  await expect(second).toContainText(/RM\s*0\.00/);
  await expect(summary).toContainText("Cost recorded for 1 of 2 copies");
  await expect(summary).toContainText(within(31) ? "2 of 2 priced · 0 unpriced" : "0 of 2 priced · 2 unpriced");
  if (within(31)) await expect(summary).toContainText(/RM\s*30\.00/);

  await activate(second.getByRole("button", { name: "Edit copy" }));
  const edit = second.getByRole("form", { name: "Edit copy" });
  await fillCopy(edit, editedNote, "12.34", true);
  await expect(edit.getByRole("button", { name: "Save changes" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(copies.getByText(editedNote, { exact: true })).toBeVisible();
  await expect(summary).toContainText(/RM\s*12\.34/);
  await expect(summary).toContainText(within(31) ? "1 of 2 priced · 1 unpriced" : "0 of 2 priced · 2 unpriced");
  if (within(31)) await expect(summary).toContainText(/RM\s*15\.00/);
  const firstCopy = copies.getByRole("article").filter({ hasText: firstNote });
  await activate(firstCopy.getByRole("button", { name: "Remove copy" }));
  await activate(firstCopy.getByRole("button", { name: "Confirm removal" }));
  await expect(copies.getByRole("article")).toHaveCount(1);
  await expect(summary).toContainText("No estimate");
  await expect(summary).toContainText("0 of 1 priced · 1 unpriced");
  await fit(page);

  await page.goto("/account");
  await activate(page.getByRole("button", { name: "Sign out" }));
  await expect(page).toHaveURL("/sign-in");
  await page.goBack();
  await expect(page).toHaveURL("/vault");
  await expect(page.getByRole("link", { name: "Sign in to view vault" })).toBeVisible();
  await expect(page.getByText(editedNote)).toHaveCount(0);

  await register(page, request);
  await activate(page.getByRole("link", { name: "Open vault" }));
  await expect(page.getByText("Your vault is empty.", { exact: false })).toBeVisible();
  await expect(page.getByText(editedNote)).toHaveCount(0);
});

test("controlled lost create response stays blocked across equivalent printing URLs", async ({ page, request }) => {
  await register(page, request);
  await page.goto("/catalog?q=025");
  const canonicalPath = await page.getByRole("link", { name: printing }).getAttribute("href");
  if (!canonicalPath) throw new Error("The printing link has no path.");
  const uppercasePath = canonicalPath.replace(/[^/]+$/, (id) => id.toUpperCase());
  expect(uppercasePath).not.toBe(canonicalPath);
  await page.goto(uppercasePath);
  await expect(page).toHaveURL(uppercasePath);

  const form = page.getByRole("region", { name: "Add a copy" });
  const add = form.getByRole("button", { name: "Add to vault" });
  const note = "Synthetic copy saved before response loss";
  let creates = 0;
  let lookups = 0;
  await page.route(api + "/vault/items", async (route) => {
    if (route.request().method() === "POST") {
      if (++creates === 1) {
        expect((await route.fetch()).status()).toBe(201);
        await route.abort();
      } else {
        await route.continue();
      }
    } else if (++lookups === 1) {
      await route.fulfill({ status: 503, json: { error: { code: "SERVICE_UNAVAILABLE" } } });
    } else {
      await route.continue();
    }
  });
  await fillCopy(form, note, "0");
  await page.keyboard.press("Enter");
  await expect(form.getByText("we couldn’t refresh your vault", { exact: false })).toBeVisible();
  await expect(add).toBeDisabled();
  expect(creates).toBe(1);
  expect(lookups).toBe(1);

  await page.reload();
  await expect(page).toHaveURL(uppercasePath);
  await expect(form.getByLabel("Copy condition")).toBeVisible();
  await expect(add).toBeDisabled();
  await expect(form.getByLabel("Private note")).toHaveValue("");
  await expect(form.getByLabel("Acquisition cost (MYR)")).toHaveValue("");
  await expect(form.getByRole("button", { name: "Let me add another copy" })).toHaveCount(0);
  expect(creates).toBe(1);

  const refresh = form.getByRole("button", { name: "Refresh vault" });
  const review = form.getByRole("button", { name: "Let me add another copy" });
  const savedCopy = form.getByText(note, { exact: false });
  await activate(refresh);
  await expect(review).toBeVisible();
  await expect.soft(savedCopy).toBeVisible();
  await expect(add).toBeDisabled();
  expect(creates).toBe(1);
  expect(lookups).toBe(2);

  await page.goto(canonicalPath);
  await expect(page).toHaveURL(canonicalPath);
  await expect(refresh).toBeVisible();
  await expect(add).toBeDisabled();
  await expect(review).toHaveCount(0);
  await expect(savedCopy).toHaveCount(0);
  expect(creates).toBe(1);
  expect(lookups).toBe(2);

  await activate(refresh);
  await expect(savedCopy).toBeVisible();
  await expect(add).toBeDisabled();
  expect(lookups).toBe(3);
  expect(creates).toBe(1);

  await activate(review);
  await expect(add).toBeEnabled();
  expect(creates).toBe(1);
  await fillCopy(form, note, "0");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL("/vault");
  await expect(page.getByRole("article").filter({ hasText: note })).toHaveCount(2);
  expect(creates).toBe(2);
  await fit(page);
});

test("reload during a save keeps recovery scoped to the member and printing", async ({ page, request }) => {
  const first = await register(page, request);
  const memberId = await page.getByTestId("account-id").innerText();
  await page.goto("/catalog?q=025");
  await activate(page.getByRole("link", { name: printing }));
  await expect(page).toHaveURL(/\/catalog\/variants\//);
  const printingPath = new URL(page.url()).pathname;
  const form = page.getByRole("region", { name: "Add a copy" });
  const add = form.getByRole("button", { name: "Add to vault" });
  const note = "Synthetic copy with a pending response";
  const committed = Promise.withResolvers<void>();
  const releaseResponse = Promise.withResolvers<void>();
  let creates = 0;
  await page.route(api + "/vault/items", async (route) => {
    if (route.request().method() !== "POST") {
      await route.continue();
      return;
    }
    creates += 1;
    expect((await route.fetch()).status()).toBe(201);
    committed.resolve();
    await releaseResponse.promise;
    await route.abort().catch(() => undefined);
  });

  try {
    await fillCopy(form, note, "0");
    await page.keyboard.press("Enter");
    await committed.promise;
    await expect(form.getByRole("button", { name: "Adding…" })).toBeDisabled();
    await page.reload();
    await expect(form.getByRole("button", { name: "Refresh vault" })).toBeVisible();
    await expect(add).toBeDisabled();
    releaseResponse.resolve();
    await activate(form.getByRole("button", { name: "Refresh vault" }));
    await expect(form.getByText(note, { exact: false })).toBeVisible();

    // Simulate a pending marker carried over from a build that used the raw URL.
    await page.evaluate(({ memberId, printingPath }) => {
      const id = printingPath.slice(printingPath.lastIndexOf("/") + 1);
      const prefix = `collectvault:vault-create:${memberId}:`;
      const recoveryKey = prefix + id;
      const attempt = localStorage.getItem(recoveryKey);
      if (attempt === null) throw new Error("The pending recovery marker is missing.");
      localStorage.setItem(prefix + id.replace(/[a-f]/, (letter) => letter.toUpperCase()), attempt);
      localStorage.removeItem(recoveryKey);
    }, { memberId, printingPath });

    await page.goto("/catalog?q=025");
    await activate(page.getByRole("link", { name: /Pikachu Scarlet & Violet—151 · #025 · Normal/ }));
    await expect(add).toBeEnabled();
    await expect(form.getByText(note, { exact: false })).toHaveCount(0);

    await page.goto("/account");
    await activate(page.getByRole("button", { name: "Sign out" }));
    await expect(page).toHaveURL("/sign-in");
    await page.goto(printingPath);
    await expect(form.getByRole("link", { name: "Sign in to add a copy" })).toBeVisible();
    await expect(form.getByText(note, { exact: false })).toHaveCount(0);

    await register(page, request);
    await page.goto(printingPath);
    await expect(add).toBeEnabled();
    await expect(form.getByText(note, { exact: false })).toHaveCount(0);

    await page.goto("/account");
    await activate(page.getByRole("button", { name: "Sign out" }));
    await expect(page).toHaveURL("/sign-in");
    await page.goto(printingPath);
    await activate(form.getByRole("link", { name: "Sign in to add a copy" }));
    await useFormWithKeyboard(page, "Sign in", first);
    await expect(page).toHaveURL(printingPath);
    await expect(form.getByRole("button", { name: "Refresh vault" })).toBeVisible();
    await expect(add).toBeDisabled();
    await expect(form.getByText(note, { exact: false })).toHaveCount(0);
    await activate(form.getByRole("button", { name: "Refresh vault" }));
    await expect(form.getByText(note, { exact: false })).toBeVisible();
    await expect(add).toBeDisabled();
    expect(creates).toBe(1);
  } finally {
    releaseResponse.resolve();
  }
});
