"use client";

import { useInfiniteQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { buttonStyles } from "@/components/ui/button";
import { CheckoutMember } from "@/components/checkout/checkout-parts";
import type { Member } from "@/lib/api/client";
import { getSales } from "@/lib/api/orders";
import { privateQueries } from "@/lib/auth/provider";
import { OrderRow, OrdersFailure } from "./order-parts";

const path = "/seller/orders";

export function SalesList() {
  return (
    <CheckoutMember path={path} prompt="Sign in to see the cards you’ve sold and mark them shipped." action="Sign in to view your sales">
      {(member) => <Sales member={member} />}
    </CheckoutMember>
  );
}

function Sales({ member }: { member: Member }) {
  const queries = useQueryClient();
  const queryKey = [...privateQueries, "sales", member.id];
  const sales = useInfiniteQuery({
    queryKey,
    queryFn: ({ signal, pageParam }) => getSales(member, signal, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next_cursor ?? undefined,
    retry: false,
    gcTime: 0,
  });
  const orders = sales.data?.pages.flatMap((page) => page.items);

  return (
    <>
      <p className="intro">Your confirmed sales, newest first. A sale appears here once the buyer’s payment is confirmed. Shipping is simulated.</p>
      {sales.isPending ? <p className="intro" role="status">Loading your sales…</p> : (
        <section aria-label="Your sales" className="results">
          {orders?.length ? (
            <ul className="order-list">
              {orders.map((order) => (
                <li key={order.id}>
                  <OrderRow order={order} href={`/seller/orders/${order.id}`}
                    action={order.fulfilment_status === "shipped" ? undefined : { label: "Mark as shipped", href: `/seller/orders/${order.id}` }} />
                </li>
              ))}
            </ul>
          ) : !sales.isError && (
            <div className="orders-empty">
              <p>You have no confirmed sales yet.</p>
              <Link href="/seller/listings" className={buttonStyles({ variant: "secondary" })}>Manage your listings</Link>
            </div>
          )}
          {sales.isError ? (
            <OrdersFailure error={sales.error} fallback="We couldn’t load your sales." path={path}
              restart={() => void queries.resetQueries({ queryKey, exact: true })}
              retry={() => void (sales.isFetchNextPageError ? sales.fetchNextPage() : sales.refetch())} />
          ) : sales.hasNextPage && (
            <div className="actions pagination">
              <button type="button" className={buttonStyles({ variant: "secondary" })} disabled={sales.isFetching}
                onClick={() => void sales.fetchNextPage()}>{sales.isFetchingNextPage ? "Loading…" : "Load older sales"}</button>
            </div>
          )}
          {sales.isFetchingNextPage && <p className="intro" role="status">Loading older sales…</p>}
        </section>
      )}
    </>
  );
}
