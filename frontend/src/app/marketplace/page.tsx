import type { Metadata } from "next";
import Link from "next/link";
import { ListingRateLimit } from "@/components/listings/member-listings";
import { ListingRow, printingLabel } from "@/components/listings/listing-display";
import { buttonStyles } from "@/components/ui/button";
import { getSets, getVariant } from "@/lib/api/catalogue";
import { ApiError } from "@/lib/api/client";
import { browseListings, type ListingFilters } from "@/lib/api/listings";
import { browseServerApi } from "@/lib/api/public-server";
import { conditionCodes, conditions, isCondition, isId } from "@/lib/collection-format";
import { buyingPausedMessage, checkoutPaused } from "@/lib/demo-launch";

export const metadata: Metadata = {
  title: "Marketplace",
  description: `Browse demo trading-card listings without an account. ${checkoutPaused ? buyingPausedMessage : "Checkout uses test payments."}`,
};

const sorts = { newest: "Newest first", price_asc: "Lowest price first", price_desc: "Highest price first" };

function marketplaceHref(filters: ListingFilters, cursor?: string | null) {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries({ ...filters, cursor })) {
    if (typeof value === "string" && value) query.set(key, value);
  }
  return query.size ? `/marketplace?${query}` : "/marketplace";
}

export default async function Marketplace({ searchParams }: PageProps<"/marketplace">) {
  const params = await searchParams;
  const q = typeof params.q === "string" ? params.q.trim() : "";
  const set_id = typeof params.set_id === "string" ? params.set_id.toLowerCase() : "";
  const variant_id = typeof params.variant_id === "string" ? params.variant_id.toLowerCase() : "";
  const condition = isCondition(params.condition) ? params.condition : undefined;
  const sort = typeof params.sort === "string" && Object.hasOwn(sorts, params.sort)
    ? params.sort as keyof typeof sorts : undefined;
  const cursor = typeof params.cursor === "string" ? params.cursor : undefined;
  const invalid = ["q", "set_id", "variant_id", "condition", "sort", "cursor"].some((key) => Array.isArray(params[key]))
    || q.length > 80 || Boolean((set_id && !isId(set_id)) || (variant_id && !isId(variant_id))
      || (params.condition && !condition) || (params.sort && !sort));
  const filters = { q: q || undefined, set_id: set_id || undefined, variant_id: variant_id || undefined, condition, sort };
  const [sets, printing, listings] = await Promise.allSettled([
    getSets(browseServerApi),
    isId(variant_id) ? getVariant(browseServerApi, variant_id) : null,
    invalid ? null : browseListings(browseServerApi, { ...filters, cursor }),
  ]);
  const options = sets.status === "fulfilled" ? sets.value : [];
  const exact = printing.status === "fulfilled" ? printing.value : null;
  const missingSet = set_id && sets.status === "fulfilled" && !options.some((set) => set.id === set_id);
  const missingPrinting = printing.status === "rejected" && printing.reason instanceof ApiError && printing.reason.status === 404;
  const failure = listings.status === "rejected" && listings.reason instanceof ApiError ? listings.reason : undefined;
  const results = listings.status === "fulfilled" ? listings.value : null;
  const expired = failure?.code === "INVALID_CURSOR";
  const first = marketplaceHref(filters);
  const retry = marketplaceHref(filters, cursor);

  return (
    <main id="main-content" className="site-width study-page" tabIndex={-1}>
      <h1>Marketplace</h1>
      <p className="intro">Browse demo cards without an account.</p>
      {exact && <p className="intro">Exact printing · <Link href={`/catalog/variants/${exact.id}`}>{printingLabel(exact)}</Link></p>}
      {printing.status === "rejected" && !missingPrinting && <p className="error" role="status">The printing details are temporarily unavailable. <a href={retry}>Reload details</a>.</p>}

      <form action="/marketplace" className="marketplace-filters">
        {isId(variant_id) && <input type="hidden" name="variant_id" value={variant_id} />}
        <div className="field">
          <label htmlFor="listing-query">Search listings</label>
          <input id="listing-query" name="q" type="search" maxLength={80} defaultValue={q.slice(0, 80)} />
        </div>
        <div className="field">
          <label htmlFor="listing-set">Set</label>
          <select id="listing-set" name="set_id" defaultValue={set_id} disabled={sets.status === "rejected"}>
            <option value="">All sets</option>
            {set_id && !options.some((set) => set.id === set_id) && <option value={set_id}>Unavailable set</option>}
            {options.map(({ id, name }) => <option key={id} value={id}>{name}</option>)}
          </select>
          {sets.status === "rejected" && set_id && <input type="hidden" name="set_id" value={set_id} />}
        </div>
        <div className="field">
          <label htmlFor="listing-condition">Condition</label>
          <select id="listing-condition" name="condition" defaultValue={condition ?? ""}>
            <option value="">Any condition</option>
            {conditionCodes.map((code) => <option key={code} value={code}>{conditions[code]}</option>)}
          </select>
        </div>
        <div className="field">
          <label htmlFor="listing-sort">Sort</label>
          <select id="listing-sort" name="sort" defaultValue={sort ?? "newest"}>
            {Object.entries(sorts).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select>
        </div>
        <button className={buttonStyles()}>Apply filters</button>
      </form>
      {sets.status === "rejected" && <p className="error" role="status">Set filters are unavailable. <a href={retry}>Reload filters</a>.</p>}

      <section className="results" aria-labelledby="listings-heading">
        <h2 id="listings-heading">Available listings</h2>
        {invalid || missingSet || missingPrinting ? (
          <p className="error" role="alert">These filters are unavailable. <a href="/marketplace">Clear filters and browse again</a>.</p>
        ) : listings.status === "rejected" ? (
          <>
            {failure?.status === 429 ? (
              <ListingRateLimit retryAt={failure.retryAt} seconds={failure.retryAfterSeconds}
                href={retry} label="Retry marketplace" />
            ) : (
              <>
                <p className="error" role="alert">{expired ? "This results page has expired." : "We couldn’t load listings."}</p>
                <a href={expired ? first : retry}>{expired ? "Return to first results" : "Retry marketplace"}</a>
              </>
            )}
            {failure?.requestId && <p className="request-id">Request ID {failure.requestId}</p>}
          </>
        ) : (
          <>
            {results?.items.length ? (
              <ul className="printing-list">{results.items.map((listing) => <li key={listing.id}><ListingRow listing={listing} /></li>)}</ul>
            ) : <p>{q || set_id || variant_id || condition ? "No listings match these filters." : "No listings are available."}</p>}
            <div className="actions pagination">
              {(q || set_id || variant_id || condition || sort) && <a href="/marketplace">Clear filters</a>}
              {cursor && <a href={first} className={buttonStyles({ variant: "secondary" })}>First page</a>}
              {results?.next_cursor && <a href={marketplaceHref(filters, results.next_cursor)} className={buttonStyles({ variant: "secondary" })}>Next page</a>}
            </div>
          </>
        )}
      </section>
    </main>
  );
}
