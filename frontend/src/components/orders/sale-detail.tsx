"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { buttonStyles } from "@/components/ui/button";
import {
  AddressLines, CheckoutMember, ItemFacts, RequestId, TotalsList, accountMessage, formatTime, retryWaitMessage, useRetryWait,
} from "@/components/checkout/checkout-parts";
import { ApiError, type Member } from "@/lib/api/client";
import { getOrder } from "@/lib/api/checkout";
import { normalizeReference, shipOrder, trackingLimit, viewerIsBuyer, type OrderDetail } from "@/lib/api/orders";
import { ShipmentFacts } from "./order-parts";

const secondary = buttonStyles({ variant: "secondary" });
const fieldId = "tracking-reference";

export function SaleDetail({ orderId }: { orderId: string }) {
  const path = `/seller/orders/${orderId}`;
  return (
    <CheckoutMember path={path} prompt="Sign in to see this sale and mark it shipped." action="Sign in to view this sale">
      {(member) => <Sale member={member} id={orderId} path={path} />}
    </CheckoutMember>
  );
}

type Load =
  | { kind: "loading" }
  | { kind: "failed"; error: unknown }
  | { kind: "missing"; error: unknown }
  | { kind: "buyer" }
  | { kind: "ready"; order: OrderDetail };

/** A reply that may hide a committed shipment, so the same reference must be sent again. */
function uncertain(error: unknown) {
  if (!(error instanceof ApiError)) return true;
  return error.status >= 500 || [408, 429].includes(error.status) || (error.status >= 200 && error.status < 300);
}

function referenceError(details: Record<string, unknown> | undefined) {
  const fields = Array.isArray(details?.fields) ? details.fields as { path?: unknown; message?: unknown }[] : [];
  const entry = fields.find((field) => typeof field?.path === "string" && field.path.split(".").at(-1) === "tracking_reference");
  if (!entry) return undefined;
  return typeof entry.message === "string" && entry.message ? `Check the reference: ${entry.message}` : "Check the reference.";
}

function Sale({ member, id, path }: { member: Member; id: string; path: string }) {
  const router = useRouter();
  const [load, setLoad] = useState<Load>({ kind: "loading" });
  const [reference, setReference] = useState("");
  const [fieldError, setFieldError] = useState<string>();
  const [unresolved, setUnresolved] = useState<{ reference: string | null; error: unknown }>();
  const [shipError, setShipError] = useState<unknown>();
  const [notice, setNotice] = useState<string>();
  const [busy, setBusy] = useState(false);
  const current = useRef<AbortController | null>(null);
  const statusHeading = useRef<HTMLHeadingElement>(null);
  const waiting = useRetryWait(unresolved?.error);

  function begin() {
    current.current?.abort();
    const controller = new AbortController();
    current.current = controller;
    return controller;
  }

  async function open() {
    const controller = begin();
    setLoad({ kind: "loading" });
    try {
      const order = await getOrder(member, controller.signal, id);
      // The order read serves both parties. Only the buyer can read the checkout status, so a buyer who
      // opened the seller's address for this order is sent to their own order page.
      const buyer = await viewerIsBuyer(member, controller.signal, id);
      if (controller.signal.aborted) return;
      if (buyer) {
        setLoad({ kind: "buyer" });
        router.replace(`/orders/${id}`);
        return;
      }
      setLoad({ kind: "ready", order });
    } catch (error) {
      if (controller.signal.aborted) return;
      setLoad(error instanceof ApiError && [403, 404].includes(error.status) ? { kind: "missing", error } : { kind: "failed", error });
    }
  }

  useEffect(() => {
    void open();
    return () => current.current?.abort();
    // The member and order are fixed for this mounted page.
  }, []);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    if (unresolved) {
      void send(unresolved.reference);
      return;
    }
    const normalized = normalizeReference(reference);
    if ("problem" in normalized) {
      setFieldError(normalized.problem === "long" ? `Use ${trackingLimit} characters or fewer, or leave it empty.`
        : "Remove tabs and other control characters.");
      document.getElementById(fieldId)?.focus();
      return;
    }
    setFieldError(undefined);
    void send(normalized.reference);
  }

  async function send(value: string | null) {
    const controller = begin();
    setBusy(true);
    setNotice(undefined);
    setShipError(undefined);
    try {
      const order = await shipOrder(member, controller.signal, id, value);
      setUnresolved(undefined);
      setLoad({ kind: "ready", order });
      setNotice(order.tracking_reference ? `Marked as shipped with tracking reference ${order.tracking_reference}.` : "Marked as shipped without a tracking reference.");
      requestAnimationFrame(() => statusHeading.current?.focus());
    } catch (error) {
      if (controller.signal.aborted) return;
      const api = error instanceof ApiError ? error : undefined;
      if (uncertain(error)) {
        setUnresolved({ reference: value, error });
      } else if (api?.status === 409) {
        // Something else was committed first. Show the saved state; nothing changed.
        setUnresolved(undefined);
        try {
          const order = await getOrder(member, controller.signal, id);
          setLoad({ kind: "ready", order });
          setNotice(order.fulfilment_status === "shipped"
            ? "This sale was already marked shipped with a different tracking reference, so nothing changed. The saved shipment is shown here."
            : "This sale changed, so nothing was saved. Its current state is shown here.");
          requestAnimationFrame(() => statusHeading.current?.focus());
        } catch (reload) {
          if (!controller.signal.aborted) setShipError(reload);
        }
      } else if (api?.status === 422) {
        setUnresolved(undefined);
        setFieldError(referenceError(api.details) ?? `Enter 1 to ${trackingLimit} characters, or leave it empty.`);
        requestAnimationFrame(() => document.getElementById(fieldId)?.focus());
      } else {
        setUnresolved(undefined);
        setShipError(error);
      }
    } finally {
      if (current.current === controller) setBusy(false);
    }
  }

  if (load.kind === "loading") return <p className="intro" role="status">Loading this sale…</p>;
  if (load.kind === "buyer") return <p className="intro" role="status">This is your purchase. Opening your order…</p>;
  if (load.kind === "missing" || load.kind === "failed") {
    const api = load.error instanceof ApiError ? load.error : undefined;
    return (
      <section className="study-panel checkout-message" aria-labelledby="sale-message">
        <h2 id="sale-message">{load.kind === "missing" ? "Sale not found" : "We couldn’t load this sale"}</h2>
        <p className="error" role="alert">{accountMessage(load.error) ?? retryWaitMessage(api, false)
          ?? (load.kind === "missing" ? "This sale doesn’t exist, isn’t confirmed yet or belongs to another account." : "Check your connection and try again.")}</p>
        <RequestId error={load.error} />
        <div className="actions">
          {api?.status === 401 ? <Link className={buttonStyles()} href={`/sign-in?next=${encodeURIComponent(path)}`}>Sign in again</Link>
            : load.kind === "failed" && <button type="button" className={secondary} onClick={() => void open()}>Try again</button>}
          <Link href="/seller/orders">Your sales</Link>
        </div>
      </section>
    );
  }

  const { order } = load;
  const shipped = order.fulfilment_status === "shipped";
  const canShip = order.status === "confirmed" && !shipped;
  const unresolvedApi = unresolved?.error instanceof ApiError ? unresolved.error : undefined;
  const unresolvedMessage = unresolved && (retryWaitMessage(unresolvedApi, waiting)
    ?? (unresolvedApi?.status === 503 ? "The service is temporarily unavailable. Send it again with the same reference in a moment."
      : "We didn’t get a reply, so this sale may already be marked shipped. Send it again with the same reference to find out. It can’t be shipped twice."));
  const shipApi = shipError instanceof ApiError ? shipError : undefined;
  const shipMessage = shipError === undefined ? undefined : accountMessage(shipError)
    ?? (shipApi && [403, 404].includes(shipApi.status) ? "This sale can’t be shipped from this account." : "We couldn’t mark this sale shipped. Try again.");
  const describedBy = ["tracking-reference-hint", fieldError && "tracking-reference-error"].filter(Boolean).join(" ");

  return (
    <div className="order-grid">
      <section className="study-panel order-status" aria-labelledby="sale-status">
        <div role="status">
          <h2 id="sale-status" ref={statusHeading} tabIndex={-1}>{shipped ? "Shipped" : order.status === "confirmed" ? "Ready to ship" : "Not ready to ship"}</h2>
          <p>{shipped
            ? `You marked this sale shipped${order.shipped_at ? ` on ${formatTime(order.shipped_at)}` : ""} (simulated). The buyer sees the same shipment state.`
            : order.status === "confirmed"
              ? "The buyer’s payment is confirmed. Mark the card shipped once, after you’ve sent it. Nothing is posted in this demo."
              : "Only a confirmed sale can be marked shipped."}</p>
        </div>
        {notice && <p className="checkout-notice" role="status">{notice}</p>}
        {shipMessage && <p className="error" role="alert">{shipMessage}</p>}
        <RequestId error={shipError} />
        {shipApi?.status === 401 && <Link className={buttonStyles()} href={`/sign-in?next=${encodeURIComponent(path)}`}>Sign in again</Link>}
        {canShip && (
          <form className="form ship-form" noValidate onSubmit={submit} aria-labelledby="ship-heading">
            <h3 id="ship-heading">Mark as shipped</h3>
            <div className="field">
              <label htmlFor={fieldId}>Tracking reference (optional, demo)</label>
              <input id={fieldId} name="tracking_reference" autoComplete="off" value={unresolved ? unresolved.reference ?? "" : reference}
                readOnly={Boolean(unresolved)} aria-invalid={fieldError ? true : undefined} aria-describedby={describedBy}
                onChange={(event) => {
                  setReference(event.target.value);
                  if (fieldError) setFieldError(undefined);
                }} />
              <small id="tracking-reference-hint">
                {unresolved ? "Kept as sent until we know whether it was saved." : `Optional. Up to ${trackingLimit} characters. Use a made-up reference; nothing is posted.`}
              </small>
              {fieldError && <p id="tracking-reference-error" className="field-error">{fieldError}</p>}
            </div>
            {unresolvedMessage && <p className="error" role="alert">{unresolvedMessage}</p>}
            <RequestId error={unresolved?.error} />
            {busy && <p className="intro" role="status">Saving the shipment…</p>}
            <button className={buttonStyles()} disabled={busy || waiting}>{unresolved ? "Send again with the same reference" : "Mark as shipped"}</button>
          </form>
        )}
      </section>
      <section className="study-panel" aria-labelledby="sale-details">
        <h2 id="sale-details">Sale details</h2>
        <dl className="checkout-facts">
          <div><dt>Order</dt><dd className="order-id">{order.id}</dd></div>
          <div><dt>Placed</dt><dd>{formatTime(order.created_at)}</dd></div>
          {order.confirmed_at && <div><dt>Payment confirmed</dt><dd>{formatTime(order.confirmed_at)}</dd></div>}
          <ShipmentFacts order={order} />
        </dl>
        <ItemFacts item={order.item} />
        <TotalsList totals={order.totals} label="Sale total" />
        <h3>Deliver to (made-up details)</h3>
        <AddressLines address={order.shipping_address} />
      </section>
    </div>
  );
}
