"use client";

import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { buttonStyles } from "@/components/ui/button";
import { ApiError, apiConfigured, type Member } from "@/lib/api/client";
import { getCopies, getSummary, type VaultSummary } from "@/lib/api/vault";
import { authConfigured, useAuth, vaultQueryKey } from "@/lib/auth/provider";
import { money, observationDate } from "@/lib/collection-format";
import { VaultCopy } from "./vault-copy";
import { VaultFailure } from "./vault-feedback";

export function Vault() {
  const { client, session } = useAuth();
  if (!authConfigured || !apiConfigured) return <p className="error" role="alert">Vault access is unavailable.</p>;
  if (session === undefined) return <p className="intro" role="status">Checking your session…</p>;
  if (!session || !client) {
    return (
      <>
        <p className="intro">Sign in to view your private copies and collection totals.</p>
        <Link href="/sign-in?next=/vault" className={buttonStyles()}>Sign in to view vault</Link>
      </>
    );
  }
  return <MemberVault key={session.user.id} member={{ client, id: session.user.id }} />;
}

function Summary({ data }: { data: VaultSummary }) {
  return (
    <>
      <dl className="vault-totals" aria-label="Vault totals">
        <div><dt>Physical copies</dt><dd>{data.total_items}</dd></div>
        <div>
          <dt>Estimated value</dt>
          <dd>{data.estimated_value_minor === null ? "No estimate" : money(data.estimated_value_minor)}</dd>
          <dd className="vault-coverage">{data.priced_items} of {data.total_items} priced · {data.unpriced_items} unpriced</dd>
        </div>
        <div>
          <dt>Known acquisition cost</dt>
          <dd>{data.known_cost_minor === null ? "Unknown" : money(data.known_cost_minor)}</dd>
          <dd className="vault-coverage">Cost recorded for {data.known_cost_items} of {data.total_items} copies</dd>
        </div>
      </dl>
      <p className="price-help">Demo valuation as of <time dateTime={data.as_of}>{observationDate(data.as_of)}</time> (UTC).</p>
    </>
  );
}

function MemberVault({ member }: { member: Member }) {
  const queries = useQueryClient();
  const itemsKey = [...vaultQueryKey(member.id), "items"];
  const summary = useQuery({
    queryKey: [...vaultQueryKey(member.id), "summary"],
    queryFn: ({ signal }) => getSummary(member, signal),
    retry: false,
    gcTime: 0,
  });
  const copies = useInfiniteQuery({
    queryKey: itemsKey,
    queryFn: ({ signal, pageParam }) => getCopies(member, signal, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next_cursor ?? undefined,
    retry: false,
    gcTime: 0,
  });
  const items = copies.data?.pages.flatMap((page) => page.items);

  return (
    <div data-private-account>
      <div className="vault-toolbar">
        <p className="intro">Track each physical copy in your collection.</p>
        <Link href="/catalog" className={buttonStyles({ variant: "secondary" })}>Browse catalogue</Link>
      </div>
      <section aria-labelledby="summary-heading" className="vault-summary">
        <h2 id="summary-heading">Collection summary</h2>
        {summary.isError ? (
          <VaultFailure error={summary.error} fallback="We couldn’t load the summary." retry={() => void summary.refetch()} />
        ) : summary.data ? (
          <Summary data={summary.data} />
        ) : <p role="status">Loading your summary…</p>}
      </section>
      <section aria-labelledby="copies-heading">
        <h2 id="copies-heading">Your copies</h2>
        {copies.isError && !copies.isFetchNextPageError ? (
          <VaultFailure error={copies.error} fallback="We couldn’t load your copies." retry={() => void copies.refetch()} />
        ) : items?.length ? (
          <ul className="vault-list">
            {items.map((copy) => <li key={copy.id}><VaultCopy member={member} item={copy} /></li>)}
          </ul>
        ) : copies.isPending ? (
          <p role="status">Loading your copies…</p>
        ) : (
          <p className="intro">Your vault is empty. Open a printing in the catalogue to add your first copy.</p>
        )}
        {copies.isFetchNextPageError && copies.error instanceof ApiError && copies.error.code === "INVALID_CURSOR" ? (
          <>
            <p className="error" role="alert">This page of copies has expired.</p>
            <button type="button" className={buttonStyles({ variant: "secondary" })}
              onClick={() => void queries.resetQueries({ queryKey: itemsKey, exact: true })}>Restart from first copies</button>
          </>
        ) : copies.isFetchNextPageError ? (
          <VaultFailure error={copies.error} fallback="We couldn’t load more copies." retry={() => void copies.fetchNextPage()} />
        ) : copies.hasNextPage && (
          <button type="button" className={buttonStyles({ variant: "secondary" })} disabled={copies.isFetching}
            onClick={() => void copies.fetchNextPage()}>{copies.isFetchingNextPage ? "Loading…" : "Load more copies"}</button>
        )}
      </section>
    </div>
  );
}
