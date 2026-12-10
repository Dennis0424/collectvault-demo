import type { Metadata } from "next";
import Form from "next/form";
import Link from "next/link";
import { CardPlaceholder } from "@/components/catalogue/card-placeholder";
import { ListingRateLimit } from "@/components/listings/member-listings";
import { buttonStyles } from "@/components/ui/button";
import { getSets, getVariants } from "@/lib/api/catalogue";
import { ApiError } from "@/lib/api/client";
import { browseServerApi } from "@/lib/api/public-server";
import { finishLabel, isId } from "@/lib/collection-format";

export const metadata: Metadata = { title: "Catalogue" };

function catalogueHref(q: string, set: string, cursor?: string | null) {
  const params = new URLSearchParams();
  if (q) params.set("q", q);
  if (set) params.set("set", set);
  if (cursor) params.set("cursor", cursor);
  return params.size ? `/catalog?${params}` : "/catalog";
}

export default async function CataloguePage({ searchParams }: PageProps<"/catalog">) {
  const params = await searchParams;
  const q = typeof params.q === "string" ? params.q.trim() : "";
  const set = typeof params.set === "string" ? params.set : "";
  const cursor = typeof params.cursor === "string" ? params.cursor : undefined;
  const invalid = Array.isArray(params.q) || Array.isArray(params.set) || Array.isArray(params.cursor)
    || q.length > 80 || Boolean(set && !isId(set));

  const [sets, search] = await Promise.allSettled([
    getSets(browseServerApi),
    invalid ? Promise.resolve(null) : getVariants(browseServerApi, {
      q: q || undefined, set_id: set || undefined, cursor, limit: 4,
    }),
  ]);

  const options = sets.status === "fulfilled" ? sets.value : [];
  const unavailableSet = Boolean(set && sets.status === "fulfilled" && !options.some(({ id }) => id === set));
  const failure = search.status === "rejected" && search.reason instanceof ApiError ? search.reason : undefined;
  const resetCursor = failure?.code === "INVALID_CURSOR";
  const result = search.status === "fulfilled" ? search.value : null;
  const retryUrl = catalogueHref(q, set, cursor);

  return (
    <main id="main-content" className="site-width study-page" tabIndex={-1}>
      <h1>Catalogue</h1>
      <p className="intro">Find a Pokémon printing by card name, set or collector number.</p>

      <Form action="/catalog" className="catalogue-filters" key={`${q}|${set}`}>
        <div className="field">
          <label htmlFor="catalogue-query">Search cards</label>
          <input id="catalogue-query" name="q" type="search" maxLength={80} defaultValue={q.slice(0, 80)} />
        </div>
        <div className="field">
          <label htmlFor="catalogue-set">Set</label>
          <select id="catalogue-set" name="set" defaultValue={set} disabled={sets.status === "rejected"}>
            <option value="">All sets</option>
            {set && !options.some(({ id }) => id === set) && <option value={set}>Unavailable set</option>}
            {options.map(({ id, name }) => <option key={id} value={id}>{name}</option>)}
          </select>
          {sets.status === "rejected" && set && <input type="hidden" name="set" value={set} />}
        </div>
        <button className={buttonStyles()}>Search</button>
        {(q || set || cursor) && <Link href="/catalog" className={buttonStyles({ variant: "secondary" })}>Clear filters</Link>}
      </Form>
      {sets.status === "rejected" && <p className="error" role="status">Set filters are unavailable. <a href={retryUrl}>Reload filters</a>.</p>}

      <section className="results" aria-labelledby="results-heading">
        <h2 id="results-heading">Printings</h2>
        {invalid || unavailableSet ? (
          <p role="alert">These filters are unavailable. <Link href="/catalog">Clear filters and browse again</Link>.</p>
        ) : search.status === "rejected" ? (
          <>
            {failure?.status === 429 ? (
              <ListingRateLimit retryAt={failure.retryAt} seconds={failure.retryAfterSeconds} href={retryUrl} label="Retry catalogue" />
            ) : (
              <>
                <p className="error" role="alert">{resetCursor ? "This results page has expired." : "We couldn’t load the catalogue."}</p>
                <a href={resetCursor ? catalogueHref(q, set) : retryUrl}>{resetCursor ? "Return to first results" : "Retry catalogue"}</a>
              </>
            )}
            {failure?.requestId && <p className="request-id">Request ID {failure.requestId}</p>}
          </>
        ) : result?.items.length ? (
          <ul className="printing-list">
            {result.items.map((variant) => (
              <li key={variant.id}>
                <Link href={`/catalog/variants/${variant.id}`} className="printing-row">
                  <CardPlaceholder />
                  <div>
                    <h3>{variant.card_name}</h3>
                    <p>{variant.set.name} · #{variant.collector_number} · {finishLabel(variant.finish)}</p>
                  </div>
                  <span className="printing-link">View printing <span aria-hidden="true">→</span></span>
                </Link>
              </li>
            ))}
          </ul>
        ) : (
          <p>
            {q || set ? <>No printings match these filters. <Link href="/catalog">Browse all printings</Link>.</>
              : cursor ? "There are no printings on this page." : "No printings have been imported yet."}
          </p>
        )}
        {!invalid && !unavailableSet && result && (cursor || result.next_cursor) && (
          <nav className="actions pagination" aria-label="Catalogue pages">
            {cursor && <Link href={catalogueHref(q, set)} className={buttonStyles({ variant: "secondary" })}>First page</Link>}
            {result.next_cursor && <Link href={catalogueHref(q, set, result.next_cursor)} className={buttonStyles({ variant: "secondary" })}>Next page</Link>}
          </nav>
        )}
      </section>
    </main>
  );
}
