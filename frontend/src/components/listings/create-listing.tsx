"use client";

import { useInfiniteQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { buttonStyles } from "@/components/ui/button";
import { getVariants } from "@/lib/api/catalogue";
import type { Member } from "@/lib/api/client";
import { createListing, getInventory, type ManagedListing } from "@/lib/api/listings";
import { browseBrowserApi } from "@/lib/api/public-client";
import { isId, money } from "@/lib/collection-format";
import { listingStatuses, printingLabel } from "./listing-display";
import { ListingFields, readListingFields } from "./listing-fields";
import { ListingFailure, ListingMember, uncertainWrite, useListingAction, useListingMarker } from "./member-listings";

const path = "/seller/listings/new";

export function CreateListing() {
  return <ListingMember path={path}>{(member) => <DraftForm member={member} />}</ListingMember>;
}

function DraftForm({ member }: { member: Member }) {
  const router = useRouter();
  const action = useListingAction();
  const { value: marker, replace } = useListingMarker(`collectvault:seller-create:${member.id}`);
  const [review, setReview] = useState<{ attempt: string; items: ManagedListing[] }>();
  const [error, setError] = useState<{ cause: unknown; text: string }>();
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState("");
  const printings = useInfiniteQuery({
    queryKey: ["listing-printings", query],
    queryFn: ({ pageParam }) => getVariants(browseBrowserApi, { q: query, cursor: pageParam ?? undefined }),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next_cursor ?? undefined,
    enabled: Boolean(query),
    retry: false,
  });
  const variants = printings.data?.pages.flatMap((page) => page.items) ?? [];

  function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const term = String(new FormData(event.currentTarget).get("q") ?? "").trim();
    setError(undefined);
    if (query === term && printings.isError) void printings.refetch();
    if (query !== term) setSelected("");
    setQuery(term);
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (marker !== null || action.busy) return;
    let fields;
    try {
      if (!isId(selected) || !variants.some((variant) => variant.id === selected)) throw new Error("Search for and select the exact printing.");
      fields = readListingFields(event.currentTarget);
    } catch (cause) {
      setError({ cause, text: (cause as Error).message });
      return;
    }
    void action.run(async (signal) => {
      setError(undefined);
      const attempt = crypto.randomUUID();
      if (!await replace(null, attempt)) {
        setError({ cause: null, text: "Draft recovery is unavailable or another draft is awaiting review. Refresh this page." });
        return;
      }
      try {
        const listing = await createListing(member, signal, { variant_id: selected, ...fields });
        await replace(attempt, null);
        router.replace(`/seller/listings/${listing.id}`);
      } catch (cause) {
        if (signal.aborted) return;
        if (!uncertainWrite(cause)) await replace(attempt, null);
        setError({ cause, text: uncertainWrite(cause)
          ? "We couldn’t confirm whether the draft was created."
          : "We couldn’t create the draft. Check the printing, condition, price and description." });
      }
    });
  }

  function refresh(attempt: string) {
    void action.run(async (signal) => {
      setError(undefined);
      setReview(undefined);
      try {
        const items: ManagedListing[] = [];
        const cursors = new Set<string>();
        let cursor: string | null = null;
        do {
          const page = await getInventory(member, signal, { cursor: cursor ?? undefined, limit: 50 });
          items.push(...page.items);
          cursor = page.next_cursor;
          if (cursor) {
            if (cursors.has(cursor)) throw new Error("The inventory cursor repeated.");
            cursors.add(cursor);
          }
        } while (cursor);
        setReview({ attempt, items });
      } catch (cause) {
        if (!signal.aborted) setError({ cause, text: "We couldn’t refresh your listings. Try again before creating a draft." });
      }
    });
  }

  const reviewing = typeof marker === "string";
  const blocked = action.busy || marker !== null;

  return (
    <div className="listing-form-stack">
      {reviewing && (
        <section className="study-panel" aria-labelledby="draft-recovery">
          <h2 id="draft-recovery">Review a previous draft attempt</h2>
          <p className="intro">A draft may already have been saved. Refresh your listings and check the result before creating another.</p>
          <button type="button" className={buttonStyles({ variant: "secondary" })} disabled={action.busy}
            onClick={() => refresh(marker)}>Refresh my listings</button>
          {review?.attempt === marker && (
            <div className="vault-recovery">
              <p role="status">{review.items.length ? "Your latest listings are below. Open the draft if it already exists." : "Your refreshed inventory has no listings."}</p>
              {review.items.length > 0 && (
                <ul>
                  {review.items.slice(0, 10).map((listing) => (
                    <li key={listing.id}>
                      <Link href={`/seller/listings/${listing.id}`}>{printingLabel(listing.variant)}</Link>
                      {" · "}{listingStatuses[listing.status]}{" · "}{money(listing.price_minor)}
                    </li>
                  ))}
                </ul>
              )}
              {review.items.length > 10 && <p><Link href="/seller/listings">View full inventory</Link></p>}
              <button type="button" className={buttonStyles({ variant: "secondary" })} disabled={action.busy}
                onClick={async () => {
                  if (await replace(marker, null)) {
                    setError(undefined);
                    setReview(undefined);
                  }
                }}>I reviewed my listings. Let me create a new draft</button>
            </div>
          )}
        </section>
      )}
      {marker === false && <p className="error" role="alert">Allow browser storage and reload to create a draft with recovery.</p>}
      <form className="form listing-search" onSubmit={search}>
        <div className="field">
          <label htmlFor="draft-search">Find a printing</label>
          <input id="draft-search" name="q" type="search" required maxLength={80} placeholder="Card name, set or collector number" />
        </div>
        <button type="submit" className={buttonStyles({ variant: "secondary" })}>Find printings</button>
      </form>
      {query && printings.isPending && <p role="status">Searching printings…</p>}
      {query && !printings.isPending && !variants.length && !printings.isError && <p role="status">No printings match this search.</p>}
      {printings.isError && (
        <ListingFailure error={printings.error} fallback="We couldn’t load printings." path={path}
          retry={() => void (printings.isFetchNextPageError ? printings.fetchNextPage() : printings.refetch())} />
      )}
      <form className="form" onSubmit={submit}>
        <div className="field">
          <label htmlFor="draft-printing">Exact printing</label>
          <select id="draft-printing" value={selected} required onChange={(event) => setSelected(event.target.value)}>
            <option value="">{query ? "Choose a printing" : "Find a printing first"}</option>
            {variants.map((variant) => <option key={variant.id} value={variant.id}>{printingLabel(variant)}</option>)}
          </select>
          {printings.hasNextPage && !printings.isFetchNextPageError && (
            <button type="button" className={buttonStyles({ variant: "secondary" })} disabled={printings.isFetching}
              onClick={() => void printings.fetchNextPage()}>More printings</button>
          )}
        </div>
        <ListingFields />
        {error && <ListingFailure error={error.cause} fallback={error.text} path={path} />}
        <button className={buttonStyles()} disabled={blocked}>{action.busy && !reviewing ? "Creating draft…" : "Create draft"}</button>
      </form>
    </div>
  );
}
