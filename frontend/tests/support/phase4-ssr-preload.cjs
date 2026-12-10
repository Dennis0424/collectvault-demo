// Test-only preload for the controlled Phase 4 web server (never loaded by port 3000).
// Server rendering reads public listings from FastAPI. This sends those reads to the
// controlled stub instead, so the suite needs no rows in the shared database.
const source = process.env.COLLECTVAULT_PHASE4_API_ORIGIN;
const target = process.env.COLLECTVAULT_PHASE4_SSR_STUB;

if (source && target) {
  const original = globalThis.fetch;
  globalThis.fetch = function controlledFetch(input, init) {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    if (url.startsWith(`${source}/`)) {
      const next = target + url.slice(source.length);
      return original(typeof input === "string" || input instanceof URL ? next : new Request(next, input), init);
    }
    return original(input, init);
  };
}
