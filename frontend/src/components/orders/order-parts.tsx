"use client";

import Link from "next/link";
import { buttonStyles } from "@/components/ui/button";
import { CardPlaceholder } from "@/components/catalogue/card-placeholder";
import { ApiError } from "@/lib/api/client";
import type { OrderDetail, OrderSummary } from "@/lib/api/orders";
import { conditions, finishLabel } from "@/lib/collection-format";
import { RequestId, accountMessage, formatAmount, formatTime, retryWaitMessage, useRetryWait } from "@/components/checkout/checkout-parts";

const secondary = buttonStyles({ variant: "secondary" });

export const orderStates = {
  pending_payment: "Pending payment",
  confirmed: "Confirmed",
  cancelled: "Cancelled",
} satisfies Record<OrderSummary["status"], string>;

export const cancelReasons = {
  buyer_cancelled: "you cancelled it",
  moderated: "a moderator removed the listing",
  expired: "the payment window ended",
  setup_timeout: "the payment page couldn’t be prepared",
} satisfies Record<NonNullable<OrderSummary["closed_reason"]>, string>;

/** The order state in words, with the cancellation reason when there is one. */
export function orderStateText(order: Pick<OrderSummary, "status" | "closed_reason">) {
  if (order.status === "cancelled" && order.closed_reason) return `Cancelled · ${cancelReasons[order.closed_reason]}`;
  return orderStates[order.status];
}

export function shipmentText(order: Pick<OrderSummary, "status" | "fulfilment_status">) {
  if (order.status !== "confirmed") return "Not applicable";
  return order.fulfilment_status === "shipped" ? "Shipped (simulated)" : "Not shipped yet (simulated)";
}

/** One order in a list. Lists carry no address, so none is shown. */
export function OrderRow({ order, href, action }: { order: OrderSummary; href: string; action?: { label: string; href: string } }) {
  const { item } = order;
  return (
    <article className="order-row" aria-labelledby={`order-${order.id}`}>
      <CardPlaceholder />
      <div className="order-row-main">
        <h3 id={`order-${order.id}`}><Link href={href} prefetch={false}>{item.card_name}</Link></h3>
        <p>{item.set_name} · #{item.collector_number} · {finishLabel(item.finish)} · {conditions[item.condition] ?? item.condition}</p>
        <dl className="order-row-facts">
          <div><dt>Placed</dt><dd>{formatTime(order.created_at)}</dd></div>
          <div><dt>Total</dt><dd>{formatAmount(order.totals.total_minor, order.totals.currency)}</dd></div>
          <div><dt>Order</dt><dd>{orderStateText(order)}</dd></div>
          <div><dt>Shipment</dt><dd>{shipmentText(order)}</dd></div>
        </dl>
      </div>
      {action && <Link className={secondary} href={action.href} prefetch={false}>{action.label}</Link>}
    </article>
  );
}

/** The shipment rows shown to either party of a confirmed order. */
export function ShipmentFacts({ order }: { order: OrderDetail }) {
  if (order.status !== "confirmed") return null;
  const shipped = order.fulfilment_status === "shipped";
  return (
    <>
      <div><dt>Shipment</dt><dd>{shipmentText(order)}</dd></div>
      {shipped && order.shipped_at && <div><dt>Shipped</dt><dd>{formatTime(order.shipped_at)}</dd></div>}
      {shipped && <div><dt>Tracking reference (demo)</dt><dd className="order-reference">{order.tracking_reference ?? "None given"}</dd></div>}
    </>
  );
}

/** Messages and recovery for a failed order read, shared by the order lists and the sale page. */
export function OrdersFailure({ error, fallback, path, retry, restart }: {
  error: unknown; fallback: string; path: string; retry?: () => void; restart?: () => void;
}) {
  const api = error instanceof ApiError ? error : undefined;
  const waiting = useRetryWait(error);
  let message = accountMessage(error) ?? retryWaitMessage(api, waiting) ?? fallback;
  if (api?.code === "EMAIL_UNVERIFIED") message = "Verify your email to see your orders.";
  else if (api?.code === "INVALID_CURSOR") message = "These results have expired. Restart from the newest orders.";
  else if (api?.status === 403 && !accountMessage(error)) message = "This account can’t view these orders.";
  else if (api?.status === 503) message = "Orders are temporarily unavailable. Try again in a moment.";
  return (
    <div className="orders-failure">
      <p className="error" role="alert">{message}</p>
      <RequestId error={error} />
      <div className="actions">
        {api?.status === 401 ? <Link className={buttonStyles()} href={`/sign-in?next=${encodeURIComponent(path)}`}>Sign in again</Link>
          : api?.code === "INVALID_CURSOR" && restart ? <button type="button" className={secondary} onClick={restart}>Restart from the newest</button>
            : retry && api?.status !== 403 && <button type="button" className={secondary} disabled={waiting} onClick={retry}>Try again</button>}
      </div>
    </div>
  );
}
