import { signInAt } from "./support/phase4";
import { expect, fit, listingId, test, variant } from "./support/phase5";

test.skip(process.env.COLLECTVAULT_RECRUITER_BROWSE !== "1", "Set COLLECTVAULT_RECRUITER_BROWSE=1 for the controlled browse checks.");

test("guests can read a listing while signed photos are unavailable", async ({ page, backend }) => {
  const viewer = "192.0.2.23";
  await page.setExtraHTTPHeaders({ "x-vercel-forwarded-for": viewer, "x-collectvault-client-ip": "192.0.2.24" });
  const listing = { ...backend.publicListing(backend.listing()), photos: [] };
  backend.injectSsr("listings", { status: 200, body: { items: [listing], next_cursor: null } });
  backend.injectSsr("listing", { status: 200, body: listing });
  const main = page.getByRole("main");
  await page.goto("/marketplace");
  await fit(page);
  await main.getByRole("link", { name: /^Pikachu/ }).press("Enter");
  await expect(page).toHaveURL(`/listings/${listingId}`);
  await expect(main.getByRole("heading", { name: "Pikachu", exact: true })).toBeVisible();
  await expect(main.getByText("Synthetic Seller", { exact: true })).toBeVisible();
  await expect(main.getByText("Near Mint", { exact: true })).toBeVisible();
  await expect(main.getByText(/RM\s850\.00/)).toBeVisible();
  await expect(main.getByText(/Synthetic Demo Set · #025/)).toBeVisible();
  await expect(main.getByRole("img", { name: "Seller photos are unavailable" })).toBeVisible();
  await expect(main.locator("img")).toHaveCount(0);
  await fit(page);
  expect(backend.calls).toEqual([]);
  expect(backend.browseRequests.length).toBeGreaterThan(0);
  for (const { visitor, signed, privateHeaders } of backend.browseRequests) {
    expect(visitor).toBe(process.env.VERCEL === "1" ? viewer : undefined);
    expect(signed).toBe(process.env.VERCEL === "1");
    expect(privateHeaders).toBe(false);
  }
});

test("hosted server renders and proxy reads use the viewer IP and keep the key server-side", async ({ request, backend }) => {
  test.skip(process.env.VERCEL !== "1", "Run with the synthetic Vercel ingress enabled.");
  const edgeKey = process.env.COLLECTVAULT_BROWSE_EDGE_SECRET!;
  const first = "192.0.2.23";
  const second = "2001:db8:9::23";
  const requestHeaders = {
    "x-vercel-forwarded-for": first,
    "x-forwarded-for": second,
    "x-collectvault-client-ip": second,
    "x-collectvault-browse-key": "caller-supplied-test-value",
    "authorization": "Bearer test-viewer",
    "cookie": "test-viewer=1",
  };
  const page = await request.get("/marketplace", { headers: requestHeaders });
  const html = await page.text();
  expect(html).toContain("Pikachu");
  expect(html).not.toContain(edgeKey);
  const proxy = "/api/browse/api/v1";
  backend.injectSsr("variants", {
    status: 429, code: "RATE_LIMITED", headers: { "retry-after": "12", "set-cookie": "upstream-only=1" },
  });
  const limited = await request.get(`${proxy}/catalog/variants?q=Pikachu`, { headers: requestHeaders });
  expect(limited.status()).toBe(429);
  expect(limited.headers()["retry-after"]).toBe("12");
  expect(limited.headers()["cache-control"]).toBe("no-store");
  expect(limited.headers()["set-cookie"]).toBeUndefined();
  expect(await limited.text()).not.toContain(edgeKey);
  const pricesPath = `/api/v1/catalog/variants/${variant.id}/prices`;
  const otherViewer = await request.get(`/api/browse${pricesPath}?condition=LP`, {
    headers: { "x-vercel-forwarded-for": second },
  });
  expect(otherViewer.status()).toBe(200);
  expect((await otherViewer.json()).condition).toBe("LP");
  const printing = await request.get(`/catalog/variants/${variant.id}`, { headers: { "x-vercel-forwarded-for": second } });
  expect(await printing.text()).toContain("Demo price history");
  expect(backend.browseRequests).toHaveLength(6);
  expect(backend.browseRequests.map(({ visitor }) => visitor)).toEqual([first, first, first, second, second, second]);
  expect(backend.browseRequests.every(({ signed, privateHeaders }) => signed && !privateHeaders)).toBe(true);
  expect(backend.browseRequests.map(({ path }) => path).sort()).toEqual([
    "/api/v1/catalog/sets", "/api/v1/catalog/variants", `/api/v1/catalog/variants/${variant.id}`,
    pricesPath, pricesPath, "/api/v1/listings",
  ]);

  expect((await request.get(`${proxy}/me`, { headers: requestHeaders })).status()).toBe(404);
  expect((await request.get(`${proxy}/listings/${listingId}/quote`, { headers: requestHeaders })).status()).toBe(404);
  expect((await request.head(`${proxy}/listings`, { headers: requestHeaders })).status()).toBe(405);
  expect((await request.post(`${proxy}/listings`, { headers: requestHeaders })).status()).toBe(405);
  expect((await request.get(`${proxy}/listings`, { headers: { "x-forwarded-for": first } })).status()).toBe(503);
  expect((await request.get(`${proxy}/listings`, {
    headers: { "x-vercel-forwarded-for": `${first}, ${second}` },
  })).status()).toBe(503);
  expect(backend.browseRequests).toHaveLength(6);
});

test("browser catalogue reads go through the same-origin proxy", async ({ page, backend }) => {
  const viewer = "192.0.2.24";
  await page.setExtraHTTPHeaders({ "x-vercel-forwarded-for": viewer });
  await signInAt(page, "seller", "/seller/listings/new");
  const search = page.getByLabel("Find a printing");
  await search.fill("Pikachu");
  const lookup = page.waitForResponse((response) => new URL(response.url()).pathname === "/api/browse/api/v1/catalog/variants");
  await search.press("Enter");
  expect((await lookup).status()).toBe(200);
  await expect(page.getByLabel("Exact printing").locator("option", { hasText: "Pikachu" })).toHaveCount(1);
  expect(backend.browseRequests).toContainEqual({
    path: "/api/v1/catalog/variants",
    visitor: process.env.VERCEL === "1" ? viewer : undefined,
    signed: process.env.VERCEL === "1",
    privateHeaders: false,
  });
  await fit(page);
});

test("a price-history limit keeps printing details readable and shows the wait", async ({ page, backend }) => {
  await page.setExtraHTTPHeaders({ "x-vercel-forwarded-for": "192.0.2.25" });
  backend.injectSsr("prices", { status: 429, code: "RATE_LIMITED", headers: { "retry-after": "2" } });
  await page.goto(`/catalog/variants/${variant.id}`);
  const main = page.getByRole("main");
  await expect(main.getByRole("heading", { name: "Pikachu", exact: true })).toBeVisible();
  await expect(main.getByRole("alert")).toHaveText("Too many requests. Wait 2 seconds before trying again.");
  await expect(main.getByRole("link", { name: "Retry prices" })).toHaveCount(0);
  await main.getByRole("link", { name: "Retry prices" }).press("Enter");
  await expect(main.getByRole("table", { name: "Dated observations for Near Mint" })).toBeVisible();
  await fit(page);
});
