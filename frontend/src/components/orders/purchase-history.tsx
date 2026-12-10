"use client";

import { useInfiniteQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";
import { buttonStyles } from "@/components/ui/button";
import { CheckoutMember, formatAmount } from "@/components/checkout/checkout-parts";
import type { Member } from "@/lib/api/client";
import { getPurchases } from "@/lib/api/orders";
import { privateQueries } from "@/lib/auth/provider";
import { listAttempts } from "@/lib/checkout/attempt";
import { buyingPausedMessage, checkoutPaused } from "@/lib/demo-launch";
import { OrderRow, OrdersFailure } from "./order-parts";

const path = "/orders";

export function PurchaseHistory() {
  return (
    <CheckoutMember path={path} action="Sign in to view your orders"
      prompt={checkoutPaused ? "Sign in to see your orders." : "Sign in to see the cards you’ve bought and resume a pending order."}>
      {(member) => <History member={member} />}
    </CheckoutMember>
  );
}

function History({ member }: { member: Member }) {
  const queries = useQueryClient();
  const queryKey = [...privateQueries, "orders", member.id];
  const history = useInfiniteQuery({
    queryKey,
    queryFn: ({ signal, pageParam }) => getPurchases(member, signal, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next_cursor ?? undefined,
    retry: false,
    gcTime: 0,
  });
  // Requests from this tab whose reply was lost. The order may exist, so the history points back to them.
  const [unconfirmed] = useState(() => listAttempts(member.id));
  const orders = history.data?.pages.flatMap((page) => page.items);
  const restart = () => void queries.resetQueries({ queryKey, exact: true });

  return (
    <>
      <p className="intro">
        Every card you’ve reserved or bought, newest first. {checkoutPaused ? "Open an order to see its details." : "Open an order to see its details, or resume a pending one to pay."}
      </p>
      {unconfirmed.length > 0 && (
        <section className="checkout-changed orders-unconfirmed" aria-labelledby="orders-unconfirmed">
          <h2 id="orders-unconfirmed">Unconfirmed reservation in this tab</h2>
          <p>We didn’t get a reply to {unconfirmed.length === 1 ? "a reservation request" : "some reservation requests"} sent from this tab. If one went through, it is listed below as pending. {checkoutPaused ? buyingPausedMessage : "Otherwise retry it with the same details."}</p>
          {!checkoutPaused && (
            <ul className="orders-unconfirmed-list">
              {unconfirmed.map((attempt) => (
                <li key={attempt.body.listing_id}>
                  <Link href={`/checkout/${attempt.body.listing_id}`} prefetch={false}>
                    Return to checkout for {attempt.quote.item.card_name} ({formatAmount(attempt.quote.totals.total_minor, attempt.quote.totals.currency)})
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}
      {history.isPending ? <p className="intro" role="status">Loading your orders…</p> : (
        <section aria-label="Your purchases" className="results">
          {orders?.length ? (
            <ul className="order-list">
              {orders.map((order) => (
                <li key={order.id}>
                  <OrderRow order={order} href={`/orders/${order.id}`}
                    action={!checkoutPaused && order.status === "pending_payment" ? { label: "Resume checkout", href: `/orders/${order.id}` } : undefined} />
                </li>
              ))}
            </ul>
          ) : !history.isError && (
            <div className="orders-empty">
              <p>You haven’t reserved or bought any cards yet.</p>
              <Link href="/marketplace" className={buttonStyles()}>Browse the marketplace</Link>
            </div>
          )}
          {history.isError ? (
            <OrdersFailure error={history.error} fallback="We couldn’t load your orders." path={path} restart={restart}
              retry={() => void (history.isFetchNextPageError ? history.fetchNextPage() : history.refetch())} />
          ) : history.hasNextPage && (
            <div className="actions pagination">
              <button type="button" className={buttonStyles({ variant: "secondary" })} disabled={history.isFetching}
                onClick={() => void history.fetchNextPage()}>{history.isFetchingNextPage ? "Loading…" : "Load older orders"}</button>
            </div>
          )}
          {history.isFetchingNextPage && <p className="intro" role="status">Loading older orders…</p>}
        </section>
      )}
    </>
  );
}
