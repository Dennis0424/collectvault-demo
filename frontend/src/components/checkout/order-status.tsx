"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { ShipmentFacts } from "@/components/orders/order-parts";
import { buttonStyles } from "@/components/ui/button";
import { ApiError, type Member } from "@/lib/api/client";
import {
  cancelOrder, getCheckoutView, getOrder, stripeCheckoutUrl, type CheckoutView, type OrderDetail,
} from "@/lib/api/checkout";
import { clearPaymentStarted, markPaymentStarted, paymentStarted } from "@/lib/checkout/attempt";
import { buyingPausedMessage, checkoutPaused } from "@/lib/demo-launch";
import {
  AddressLines, CheckoutMember, ItemFacts, RequestId, TotalsList, accountMessage, formatTime, retryWaitMessage, useRetryWait,
} from "./checkout-parts";

const secondary = buttonStyles({ variant: "secondary" });
export const firstPollDelay = 2_000;
export const maxPollDelay = 10_000;
const manualRefreshAfter = 60_000;

/** The polled status without the hosted URL, which is read again only when the buyer chooses to pay. */
type Status = Omit<CheckoutView, "checkout_url"> & { payable: boolean };

export function OrderStatusPage({ orderId }: { orderId: string }) {
  const path = `/orders/${orderId}`;
  useEffect(() => {
    // A payment return may carry Stripe parameters. They never change what this page shows.
    if (window.location.search || window.location.hash) {
      window.history.replaceState(window.history.state, "", window.location.pathname);
    }
  }, []);
  return (
    <CheckoutMember path={path} prompt="Sign in to see this order." action="Sign in to view your order">
      {(member) => <OrderStatus member={member} id={orderId} path={path} />}
    </CheckoutMember>
  );
}

const closedReasons = {
  buyer_cancelled: "You cancelled this order. No payment was taken.",
  moderated: "A moderator removed this listing, so the order was cancelled. No payment was taken.",
  expired: "The payment window ended before payment was completed. No payment was taken.",
  setup_timeout: "The payment page couldn’t be prepared in time, so the order was cancelled. No payment was taken.",
} satisfies Record<NonNullable<OrderDetail["closed_reason"]>, string>;

/** `returned` means this tab left for Stripe's page for this order, so the buyer may have just paid. */
function describe(status: Status, detail: OrderDetail | undefined, returned: boolean) {
  if (status.order_status === "confirmed") {
    if (detail?.fulfilment_status === "shipped") {
      const shippedAt = detail.shipped_at ? ` on ${formatTime(detail.shipped_at)}` : "";
      return { title: "Shipped", body: `The seller marked this card shipped${shippedAt} (simulated). Nothing is posted in this demo.` };
    }
    const at = detail?.confirmed_at ? ` on ${formatTime(detail.confirmed_at)}` : "";
    return { title: "Payment confirmed", body: `CollectVault verified your payment with Stripe${at}. The seller ships this card next (simulated).` };
  }
  if (status.order_status === "cancelled") {
    const reason = detail?.closed_reason;
    return { title: "Order cancelled", body: reason ? closedReasons[reason] : "This order was cancelled. No payment was taken." };
  }
  if (checkoutPaused && (status.state === "preparing" || status.state === "ready")) {
    return { title: "Payment paused", body: buyingPausedMessage };
  }
  switch (status.state) {
    case "preparing":
      return { title: "Preparing your payment page", body: "This usually takes a few seconds. The card is held for you meanwhile." };
    case "ready":
      return returned
        ? { title: "Checking your payment", body: "You’re back from Stripe. If you paid, CollectVault is now confirming the payment with Stripe. This can take a moment and the page updates on its own. Don’t pay again." }
        : { title: "Ready for payment", body: "Pay on Stripe’s test checkout page. If you’ve already paid, don’t pay again: confirmation can take a moment and this page updates on its own." };
    case "closing":
      return detail?.cancel_requested
        ? { title: "Cancelling your order", body: "We’re checking with Stripe that no payment was taken. The card stays reserved until then. If a payment already went through, the order is confirmed instead." }
        : { title: "Payment window closing", body: "We’re confirming the final payment result with Stripe. The card stays reserved until then." };
    case "review":
      return { title: "Payment being checked", body: "We couldn’t verify this payment automatically, so it needs a manual check. The card stays reserved for you. Don’t pay again." };
    default:
      return { title: "Checking your order", body: "The order status is being updated." };
  }
}

function OrderStatus({ member, id, path }: { member: Member; id: string; path: string }) {
  const router = useRouter();
  const [returned] = useState(() => paymentStarted(member.id, id));
  const [sale, setSale] = useState(false);
  const [detail, setDetail] = useState<OrderDetail>();
  const [status, setStatus] = useState<Status>();
  const [blocking, setBlocking] = useState<unknown>();
  const [pollError, setPollError] = useState<unknown>();
  const [checkedAt, setCheckedAt] = useState<number>();
  const [manualOffered, setManualOffered] = useState(false);
  const [notice, setNotice] = useState<string>();
  const [actionError, setActionError] = useState<unknown>();
  const [confirmingCancel, setConfirmingCancel] = useState(false);
  const [busy, setBusy] = useState<"cancel" | "pay" | "refresh">();
  const control = useRef<{ refresh: () => Promise<void> } | null>(null);
  const action = useRef<AbortController | null>(null);
  const confirmHeading = useRef<HTMLParagraphElement>(null);
  const waitingPoll = useRetryWait(pollError);
  const waitingAction = useRetryWait(actionError);
  const { client, id: memberId } = member;

  useEffect(() => {
    const who: Member = { client, id: memberId };
    let disposed = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let delay = firstPollDelay;
    let lastKey: string | undefined;
    let terminal = false;
    let blockedUntil = 0;
    let inflight: AbortController | undefined;
    const offerManual = setTimeout(() => setManualOffered(true), manualRefreshAfter);

    function schedule() {
      clearTimeout(timer);
      if (disposed || terminal || document.visibilityState === "hidden") return;
      timer = setTimeout(() => void check(false), Math.max(delay, blockedUntil - Date.now()));
    }

    async function check(reset: boolean) {
      clearTimeout(timer);
      inflight?.abort();
      const controller = new AbortController();
      inflight = controller;
      try {
        const view = await getCheckoutView(who, controller.signal, id);
        const key = `${view.state}:${view.order_status}`;
        const changed = key !== lastKey;
        const order = changed || reset ? await getOrder(who, controller.signal, id) : undefined;
        if (disposed || controller.signal.aborted) return;
        lastKey = key;
        setStatus({
          order_id: view.order_id, order_status: view.order_status, state: view.state, expires_at: view.expires_at,
          payable: !checkoutPaused && view.state === "ready" && Boolean(stripeCheckoutUrl(view.checkout_url)),
        });
        if (order) setDetail(order);
        setCheckedAt(Date.now());
        setPollError(undefined);
        terminal = view.state === "closed";
        if (terminal) clearPaymentStarted(who.id, id);
        delay = changed || reset ? firstPollDelay : Math.min(maxPollDelay, Math.round(delay * 1.5));
      } catch (error) {
        if (disposed || controller.signal.aborted) return;
        if (error instanceof ApiError && (error.status === 404 || error.code === "FORBIDDEN") && lastKey === undefined) {
          // The status read is buyer-only. The seller of a confirmed order can still read the order,
          // so take them to the sale instead of reporting it missing.
          const seller = await getOrder(who, controller.signal, id).then(() => true, () => false);
          if (disposed || controller.signal.aborted) return;
          if (seller) {
            terminal = true;
            setSale(true);
            router.replace(`/seller/orders/${id}`);
            return;
          }
        }
        if (error instanceof ApiError && [401, 403, 404].includes(error.status)) {
          terminal = true;
          setBlocking(error);
          return;
        }
        if (error instanceof ApiError && error.retryAt) blockedUntil = error.retryAt;
        setPollError(error);
        delay = Math.min(maxPollDelay, Math.round(delay * 1.5));
      } finally {
        if (inflight === controller) inflight = undefined;
      }
      schedule();
    }

    function visibility() {
      if (document.visibilityState === "hidden") clearTimeout(timer);
      else if (!terminal && !inflight) void check(false);
    }

    control.current = {
      refresh: async () => {
        terminal = false;
        delay = firstPollDelay;
        await check(true);
      },
    };
    document.addEventListener("visibilitychange", visibility);
    void check(true);
    return () => {
      disposed = true;
      clearTimeout(timer);
      clearTimeout(offerManual);
      inflight?.abort();
      document.removeEventListener("visibilitychange", visibility);
      control.current = null;
    };
  }, [client, memberId, id]);

  useEffect(() => () => action.current?.abort(), []);

  useEffect(() => {
    if (confirmingCancel) confirmHeading.current?.focus();
  }, [confirmingCancel]);

  function startAction(kind: "cancel" | "pay" | "refresh") {
    action.current?.abort();
    const controller = new AbortController();
    action.current = controller;
    setBusy(kind);
    setActionError(undefined);
    setNotice(undefined);
    return controller;
  }

  async function refresh() {
    if (busy) return;
    startAction("refresh");
    try {
      await control.current?.refresh();
    } finally {
      setBusy(undefined);
    }
  }

  async function pay() {
    if (busy) return;
    const controller = startAction("pay");
    try {
      // Read the hosted link only now, after the buyer asked to pay.
      const view = await getCheckoutView(member, controller.signal, id);
      const url = view.state === "ready" ? stripeCheckoutUrl(view.checkout_url) : undefined;
      if (url) {
        markPaymentStarted(member.id, id);
        window.location.assign(url);
        // If the navigation is cancelled, let the buyer try again.
        setTimeout(() => setBusy((value) => (value === "pay" ? undefined : value)), 8_000);
        return;
      }
      setNotice(view.state === "ready" ? "The payment link isn’t valid. Refresh the status, then try again." : "The order status changed. Review it below.");
      await control.current?.refresh();
    } catch (error) {
      if (!controller.signal.aborted) setActionError(error);
    }
    if (!controller.signal.aborted) setBusy(undefined);
  }

  async function cancel() {
    if (busy) return;
    const controller = startAction("cancel");
    try {
      const { order, status: code } = await cancelOrder(member, controller.signal, id);
      setDetail(order);
      setConfirmingCancel(false);
      setNotice(code === 202
        ? "Cancellation requested. The card stays reserved until Stripe confirms that no payment was taken."
        : "This order was already cancelled.");
      await control.current?.refresh();
    } catch (error) {
      if (controller.signal.aborted) return;
      setConfirmingCancel(false);
      if (error instanceof ApiError && error.status === 409) {
        setNotice("This order can’t be cancelled because its payment is already confirmed.");
        await control.current?.refresh();
      } else {
        setActionError(error);
      }
    }
    if (!controller.signal.aborted) setBusy(undefined);
  }

  if (sale) {
    return (
      <p className="intro" role="status">This is your sale. Opening the seller view… <Link href={`/seller/orders/${id}`}>Open your sale</Link></p>
    );
  }

  if (blocking) {
    const api = blocking instanceof ApiError ? blocking : undefined;
    return (
      <section className="study-panel checkout-message" aria-labelledby="order-message">
        <h2 id="order-message">{api?.status === 401 ? "Sign in again" : "Order not found"}</h2>
        <p className="error" role="alert">{accountMessage(blocking) ?? "This order doesn’t exist or belongs to another account."}</p>
        <RequestId error={blocking} />
        <div className="actions">
          {api?.status === 401 ? <Link className={buttonStyles()} href={`/sign-in?next=${encodeURIComponent(path)}`}>Sign in again</Link>
            : <><Link href="/orders">Your orders</Link><Link href="/marketplace">Browse the marketplace</Link></>}
        </div>
      </section>
    );
  }

  const pollApi = pollError instanceof ApiError ? pollError : undefined;
  const pollMessage = pollError ? retryWaitMessage(pollApi, waitingPoll)
    ?? "We couldn’t refresh the status. Retrying automatically." : undefined;

  if (!status || !detail) {
    return (
      <>
        <p className="intro" role="status">Loading your order…</p>
        {pollMessage && <p className="error" role="alert">{pollMessage}</p>}
        <RequestId error={pollError} />
        {pollError !== undefined && (
          <button type="button" className={secondary} disabled={Boolean(busy) || waitingPoll} onClick={() => void refresh()}>Refresh status</button>
        )}
      </>
    );
  }

  const copy = describe(status, detail, returned);
  const checking = returned && status.state === "ready" && status.order_status === "pending_payment";
  const pending = status.order_status === "pending_payment";
  const closed = status.state === "closed";
  const canCancel = pending && !closed && status.state !== "closing" && !detail.cancel_requested;
  const actionApi = actionError instanceof ApiError ? actionError : undefined;
  const actionMessage = actionError === undefined ? undefined
    : accountMessage(actionError) ?? retryWaitMessage(actionApi, waitingAction)
      ?? serviceMessage(actionApi) ?? "We couldn’t confirm that action. Refresh the status to check it, then try again if needed.";

  return (
    <div className="order-grid">
      <section className="study-panel order-status" aria-labelledby="order-status">
        <div role="status">
          <h2 id="order-status">{copy.title}</h2>
          <p>{copy.body}</p>
        </div>
        {pending && status.expires_at && <p><strong>Payment window closes</strong> {formatTime(status.expires_at)}</p>}
        {notice && <p className="checkout-notice" role="status">{notice}</p>}
        {actionMessage && <p className="error" role="alert">{actionMessage}</p>}
        <RequestId error={actionError} />
        {status.state === "ready" && pending && status.payable && !checking && (
          <div className="actions">
            <button type="button" className={buttonStyles()} disabled={Boolean(busy)} onClick={() => void pay()}>
              {busy === "pay" ? "Opening Stripe…" : "Pay with Stripe (test mode)"}
            </button>
          </div>
        )}
        {checking && status.payable && (
          <div className="order-return">
            <p>Left Stripe without paying? The same payment page is still open until the window closes.</p>
            <button type="button" className={secondary} disabled={Boolean(busy)} onClick={() => void pay()}>
              {busy === "pay" ? "Opening Stripe…" : "Return to the payment page"}
            </button>
          </div>
        )}
        {!checkoutPaused && status.state === "ready" && pending && !status.payable && (
          <p className="error" role="alert">The payment link isn’t available. Refresh the status.</p>
        )}
        {canCancel && !confirmingCancel && (
          <div className="actions">
            <button type="button" className={secondary} disabled={Boolean(busy)} onClick={() => setConfirmingCancel(true)}>Cancel order</button>
          </div>
        )}
        {canCancel && confirmingCancel && (
          <div className="checkout-confirm">
            <p ref={confirmHeading} tabIndex={-1}><strong>Cancel this order?</strong> If you’ve already paid on Stripe, the payment still counts and the order is confirmed.</p>
            <div className="actions">
              <button type="button" className={buttonStyles()} disabled={Boolean(busy)} onClick={() => void cancel()}>
                {busy === "cancel" ? "Cancelling…" : "Yes, cancel order"}
              </button>
              <button type="button" className={secondary} disabled={Boolean(busy)} onClick={() => setConfirmingCancel(false)}>Keep order</button>
            </div>
          </div>
        )}
        {!closed && (
          <div className="order-poll">
            {pollMessage && <p className="error" role="alert">{pollMessage}</p>}
            <RequestId error={pollError} />
            {checkedAt && <p className="intro">Checked automatically · last update {formatTime(checkedAt)}</p>}
            {(manualOffered || pollError !== undefined || (!checkoutPaused && status.state === "ready" && !status.payable)) && (
              <>
                {manualOffered && <p className="intro">Still waiting? Refresh to check the latest status.</p>}
                <button type="button" className={secondary} disabled={Boolean(busy) || waitingPoll} onClick={() => void refresh()}>
                  {busy === "refresh" ? "Refreshing…" : "Refresh status"}
                </button>
              </>
            )}
          </div>
        )}
      </section>
      <section className="study-panel" aria-labelledby="order-details">
        <h2 id="order-details">Order details</h2>
        <dl className="checkout-facts">
          <div><dt>Order</dt><dd className="order-id">{detail.id}</dd></div>
          <div><dt>Placed</dt><dd>{formatTime(detail.created_at)}</dd></div>
          <ShipmentFacts order={detail} />
        </dl>
        <ItemFacts item={detail.item} />
        <TotalsList totals={detail.totals} />
        <h3>Deliver to (made-up details)</h3>
        <AddressLines address={detail.shipping_address} />
      </section>
    </div>
  );
}

function serviceMessage(error: ApiError | undefined) {
  if (error?.status === 503) return "The service is temporarily unavailable. Try again in a moment.";
  return undefined;
}
