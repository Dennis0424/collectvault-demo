"use client";

import { useInfiniteQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";
import { buttonStyles } from "@/components/ui/button";
import { ApiError, type Member } from "@/lib/api/client";
import { getInventory, type ManagedListing } from "@/lib/api/listings";
import { privateQueries } from "@/lib/auth/provider";
import { listingStatuses, ListingRow } from "./listing-display";
import { ListingFailure, ListingMember } from "./member-listings";

const path = "/seller/listings";

export function SellerInventory() {
  return <ListingMember path={path}>{(member) => <Inventory member={member} />}</ListingMember>;
}

function Inventory({ member }: { member: Member }) {
  const [status, setStatus] = useState<ManagedListing["status"] | "">("");
  const queries = useQueryClient();
  const queryKey = [...privateQueries, "seller", member.id, status];
  const inventory = useInfiniteQuery({
    queryKey,
    queryFn: ({ signal, pageParam }) => getInventory(member, signal, { status: status || undefined, cursor: pageParam ?? undefined }),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next_cursor ?? undefined,
    retry: false,
    gcTime: 0,
  });
  const items = inventory.data?.pages.flatMap((page) => page.items);
  const cursorExpired = inventory.error instanceof ApiError && inventory.error.code === "INVALID_CURSOR";

  return (
    <>
      <div className="vault-toolbar">
        <p className="intro">Create drafts and manage the cards you offer in the marketplace.</p>
        <Link href="/seller/listings/new" className={buttonStyles()}>Create a listing</Link>
      </div>
      <div className="field listing-filter">
        <label htmlFor="inventory-status">Listing status</label>
        <select id="inventory-status" value={status} onChange={(event) => setStatus(event.target.value as typeof status)}>
          <option value="">All statuses</option>
          {Object.entries(listingStatuses).map(([code, label]) => <option key={code} value={code}>{label}</option>)}
        </select>
      </div>
      {inventory.isPending ? <p className="intro" role="status">Loading your listings…</p> : (
        <>
          {items?.length ? <ul className="printing-list">{items.map((listing) => <li key={listing.id}><ListingRow listing={listing} seller /></li>)}</ul>
            : !inventory.isError && <p className="intro">{status ? "No listings have this status." : "You haven’t created any listings."}</p>}
          {inventory.isError ? (
            <ListingFailure error={inventory.error} fallback="We couldn’t load your listings." path={path}
              retry={() => {
                if (cursorExpired) void queries.resetQueries({ queryKey, exact: true });
                else if (inventory.isFetchNextPageError) void inventory.fetchNextPage();
                else void inventory.refetch();
              }} />
          ) : inventory.hasNextPage && (
            <button type="button" className={buttonStyles({ variant: "secondary" })} disabled={inventory.isFetching}
              onClick={() => void inventory.fetchNextPage()}>{inventory.isFetchingNextPage ? "Loading…" : "Load more listings"}</button>
          )}
        </>
      )}
    </>
  );
}
