"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState, type FormEvent, type RefObject } from "react";
import { buttonStyles } from "@/components/ui/button";
import { ApiError, type Member } from "@/lib/api/client";
import { getQuote, reserve, type Quote } from "@/lib/api/checkout";
import { clearAttempt, newIdempotencyKey, readAttempt, saveAttempt, type Attempt } from "@/lib/checkout/attempt";
import {
  AddressForm, addressValues, emptyAddress, fieldId, firstInvalid, serverAddressErrors, validateAddress,
  type AddressErrors, type AddressField, type AddressValues,
} from "./address-form";
import {
  AddressLines, CheckoutMember, DemoNotice, ItemFacts, RequestId, TotalsList, accountMessage, formatAmount,
  retryWaitMessage, useRetryWait,
} from "./checkout-parts";

const secondary = buttonStyles({ variant: "secondary" });

type Phase =
  | { kind: "loading" }
  | { kind: "load-failed"; error: unknown }
  | { kind: "review" }
  | { kind: "sending"; attempt: Attempt }
  | { kind: "unresolved"; attempt: Attempt; error?: unknown }
  | { kind: "key-reused"; error: unknown }
  | { kind: "blocked"; error: unknown }
  | { kind: "opening" };

export function CheckoutFlow({ listingId }: { listingId: string }) {
  const path = `/checkout/${listingId}`;
  return (
    <CheckoutMember path={path} prompt="Sign in to review this card and reserve it." action="Sign in to check out">
      {(member) => <Checkout member={member} listingId={listingId} path={path} />}
    </CheckoutMember>
  );
}

/** A definitive answer means the request was not committed, so its key must not be reused. */
function uncertain(error: unknown) {
  if (!(error instanceof ApiError)) return true;
  return error.status >= 500 || [401, 408, 429].includes(error.status) || (error.status >= 200 && error.status < 300);
}

function Checkout({ member, listingId, path }: { member: Member; listingId: string; path: string }) {
  const router = useRouter();
  const [phase, setPhase] = useState<Phase>({ kind: "loading" });
  const [quote, setQuote] = useState<Quote>();
  const [values, setValues] = useState<AddressValues>(emptyAddress);
  const [errors, setErrors] = useState<AddressErrors>({});
  const [formError, setFormError] = useState<unknown>();
  const [changed, setChanged] = useState<Quote>();
  const [accepted, setAccepted] = useState(false);
  const [storageBlocked, setStorageBlocked] = useState(false);
  const current = useRef<AbortController | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const reserveButton = useRef<HTMLButtonElement>(null);
  const waitError = phase.kind === "unresolved" ? phase.error : phase.kind === "load-failed" ? phase.error : undefined;
  const waiting = useRetryWait(waitError);

  function begin() {
    current.current?.abort();
    const controller = new AbortController();
    current.current = controller;
    return controller;
  }

  async function loadQuote(after?: Quote) {
    const controller = begin();
    setPhase({ kind: "loading" });
    try {
      const fresh = await getQuote(member, controller.signal, listingId);
      setQuote(fresh);
      setChanged(after);
      setAccepted(!after);
      setPhase({ kind: "review" });
    } catch (error) {
      if (!controller.signal.aborted) setPhase({ kind: "load-failed", error });
    }
  }

  useEffect(() => {
    const stored = readAttempt(member.id, listingId);
    if (stored) {
      setValues(addressValues(stored.body.shipping_address));
      setQuote(stored.quote);
      setPhase({ kind: "unresolved", attempt: stored });
    } else {
      setStorageBlocked(stored === false);
      void loadQuote();
    }
    return () => current.current?.abort();
    // The member and listing are fixed for this mounted checkout.
  }, []);

  useEffect(() => {
    if (["unresolved", "key-reused", "blocked", "load-failed"].includes(phase.kind)) heading.current?.focus();
  }, [phase.kind]);

  useEffect(() => {
    if (changed) heading.current?.focus();
  }, [changed]);

  function edit(field: AddressField, value: string) {
    setValues((previous) => ({ ...previous, [field]: value }));
    if (errors[field]) setErrors((previous) => ({ ...previous, [field]: undefined }));
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (phase.kind !== "review" || !quote || !accepted) return;
    setFormError(undefined);
    const { address, errors: invalid } = validateAddress(values);
    setErrors(invalid);
    if (!address) {
      const first = firstInvalid(invalid);
      if (first) document.getElementById(fieldId(first))?.focus();
      return;
    }
    const attempt: Attempt = {
      version: 1,
      key: newIdempotencyKey(),
      body: {
        listing_id: listingId,
        expected_listing_version: quote.listing_version,
        expected_total_minor: quote.totals.total_minor,
        shipping_address: address,
      },
      quote,
    };
    setStorageBlocked(!saveAttempt(member.id, attempt));
    void send(attempt);
  }

  async function send(attempt: Attempt) {
    const controller = begin();
    setPhase({ kind: "sending", attempt });
    try {
      const order = await reserve(member, controller.signal, attempt.key, attempt.body);
      clearAttempt(member.id, listingId);
      setPhase({ kind: "opening" });
      router.replace(`/orders/${order.id.toLowerCase()}`);
    } catch (error) {
      if (controller.signal.aborted) return;
      if (uncertain(error)) {
        setPhase({ kind: "unresolved", attempt, error });
        return;
      }
      clearAttempt(member.id, listingId);
      const api = error as ApiError;
      setValues(addressValues(attempt.body.shipping_address));
      if (api.code === "QUOTE_CHANGED") {
        await loadQuote(attempt.quote);
      } else if (api.code === "IDEMPOTENCY_KEY_REUSED") {
        setPhase({ kind: "key-reused", error });
      } else if (api.code === "VALIDATION_FAILED" || api.status === 422) {
        const fields = serverAddressErrors(api.details);
        setErrors(fields);
        setFormError(error);
        setPhase({ kind: "review" });
        const first = firstInvalid(fields);
        if (first) requestAnimationFrame(() => document.getElementById(fieldId(first))?.focus());
      } else {
        setPhase({ kind: "blocked", error });
      }
    }
  }

  if (phase.kind === "loading") return <p className="intro" role="status">Loading the latest price…</p>;
  if (phase.kind === "opening") return <p className="intro" role="status">Reservation confirmed. Opening your order…</p>;

  if (phase.kind === "load-failed" || phase.kind === "blocked") {
    return <Unavailable error={phase.error} listingId={listingId} path={path} heading={heading} waiting={waiting}
      retry={() => void loadQuote()} />;
  }

  if (phase.kind === "key-reused") {
    return (
      <section className="study-panel checkout-message" aria-labelledby="checkout-message">
        <h2 id="checkout-message" ref={heading} tabIndex={-1}>This request can’t be sent again</h2>
        <p className="error" role="alert">The saved checkout request was already used with different details. If an earlier request reserved this card for you, it now shows as reserved.</p>
        <RequestId error={phase.error} />
        <div className="actions">
          <button type="button" className={buttonStyles()} onClick={() => void loadQuote()}>Start a new checkout</button>
          <Link href={`/listings/${listingId}`}>View listing</Link>
        </div>
      </section>
    );
  }

  if (phase.kind === "unresolved") {
    const { attempt, error } = phase;
    const api = error instanceof ApiError ? error : undefined;
    const message = retryWaitMessage(api, waiting)
      ?? (api?.status === 401 ? "Your session ended. Sign in again with the same account, then retry."
        : api?.code === "SERVICE_UNAVAILABLE" || api?.status === 503
          ? "Checkout is paused or temporarily unavailable. Your request is kept in this tab. Retry later with the same details."
          : "We didn’t get a reply, so this card may or may not be reserved for you. Retry with the same details to find out.");
    return (
      <section className="study-panel checkout-message" aria-labelledby="checkout-message">
        <h2 id="checkout-message" ref={heading} tabIndex={-1}>Your reservation isn’t confirmed yet</h2>
        <p className="error" role="alert">{message}</p>
        <RequestId error={error} />
        <p>Retrying sends the same request, so it can’t create a second order.</p>
        <div className="checkout-retry-summary">
          <ItemFacts item={attempt.quote.item} />
          <TotalsList totals={attempt.quote.totals} label="Total you confirmed" />
          <div>
            <h3>Deliver to (made-up details)</h3>
            <AddressLines address={attempt.body.shipping_address} />
          </div>
        </div>
        {storageBlocked && <p className="intro">This browser blocks session storage. Stay on this page until the reservation is confirmed.</p>}
        <div className="actions">
          {api?.status === 401 ? (
            <Link className={buttonStyles()} href={`/sign-in?next=${encodeURIComponent(path)}`}>Sign in again</Link>
          ) : (
            <button type="button" className={buttonStyles()} disabled={waiting} onClick={() => void send(attempt)}>Retry reservation</button>
          )}
          <Link className={secondary} href="/orders">Check your orders</Link>
        </div>
        <p className="intro">If this request went through, the card is already held for you and the order is listed in your orders as pending. This tab keeps the request until we know the outcome, so you can always retry it. To change the details, first check your orders.</p>
      </section>
    );
  }

  if (!quote) return null;
  const sending = phase.kind === "sending";
  const total = formatAmount(quote.totals.total_minor, quote.totals.currency);
  const formMessage = accountMessage(formError)
    ?? (formError instanceof ApiError && formError.status === 422 ? "Correct the highlighted fields and reserve again." : undefined);

  return (
    <>
      <DemoNotice />
      {changed && (
        <section className="checkout-changed" aria-labelledby="checkout-changed">
          <h2 id="checkout-changed" ref={heading} tabIndex={-1}>The listing changed</h2>
          <p role="alert">Review the updated card and total before reserving. The total was {formatAmount(changed.totals.total_minor, changed.totals.currency)} and is now {total}.</p>
          {accepted ? <p role="status">Updated total accepted. Reserve when you’re ready.</p> : (
            <button type="button" className={buttonStyles()} onClick={() => {
              setAccepted(true);
              requestAnimationFrame(() => reserveButton.current?.focus());
            }}>Accept updated total of {total}</button>
          )}
        </section>
      )}
      <div className="checkout-grid">
        <section className="study-panel" aria-labelledby="checkout-review">
          <h2 id="checkout-review">Review your card</h2>
          <ItemFacts item={quote.item} />
          <TotalsList totals={quote.totals} />
          <p className="intro">All amounts are in Malaysian ringgit ({quote.totals.currency}). CollectVault calculates the total; you pay it on the next step.</p>
        </section>
        <form className="study-panel form" noValidate onSubmit={submit} aria-labelledby="checkout-address">
          <h2 id="checkout-address">Delivery address</h2>
          <fieldset className="form" disabled={sending} data-delivery-details>
            <legend className="intro">Use made-up details only. Nothing is shipped in this demo.</legend>
            <AddressForm values={values} errors={errors} onChange={edit} />
          </fieldset>
          {Object.values(errors).some(Boolean) && !formMessage && <p className="error" role="alert">Correct the highlighted fields to continue.</p>}
          {formMessage && <p className="error" role="alert">{formMessage}</p>}
          <RequestId error={formError} />
          {sending && <p className="intro" role="status">Reserving this card…</p>}
          {storageBlocked && <p className="intro">This browser blocks session storage. Stay on this page until the reservation is confirmed.</p>}
          <button ref={reserveButton} className={buttonStyles()} disabled={sending || !accepted}>Reserve for {total}</button>
          <p className="intro checkout-next">Next you’ll see your order and pay on Stripe’s test checkout page. No real money moves.</p>
        </form>
      </div>
    </>
  );
}

function Unavailable({ error, listingId, path, heading, waiting, retry }: {
  error: unknown; listingId: string; path: string; heading: RefObject<HTMLHeadingElement | null>;
  waiting: boolean; retry?: () => void;
}) {
  const api = error instanceof ApiError ? error : undefined;
  let title = "We couldn’t load the checkout";
  let message = accountMessage(error) ?? retryWaitMessage(api, waiting) ?? "Check your connection and try again.";
  let links = <Link href={`/listings/${listingId}`}>Back to listing</Link>;
  let canRetry = Boolean(retry) && api?.status !== 401 && api?.status !== 403;
  // A 409 other than a state conflict means the listing is held or sold.
  if (api?.code === "SELF_PURCHASE") {
    title = "This is your listing";
    message = "You can’t buy your own listing.";
    links = <Link href={`/seller/listings/${listingId}`}>Manage this listing</Link>;
  } else if (api?.code === "LISTING_UNAVAILABLE" || (api?.status === 409 && api.code !== "INVALID_STATE")) {
    title = "This card is no longer available";
    message = "This card is reserved or has sold, so it can’t be bought right now.";
    links = <><Link href={`/listings/${listingId}`}>View listing</Link><Link href="/marketplace">Browse the marketplace</Link></>;
    canRetry = false;
  } else if (api?.status === 404) {
    title = "This listing isn’t available";
    message = "It may have been paused or removed, so it can’t be bought.";
    links = <Link href="/marketplace">Browse the marketplace</Link>;
    canRetry = false;
  } else if (api?.code === "INVALID_STATE") {
    message = "This listing changed. Load the latest price before continuing.";
  } else if (api?.status === 403 && !accountMessage(error)) {
    message = "This account can’t buy this listing.";
  } else if (api?.code === "SERVICE_UNAVAILABLE" || api?.status === 503) {
    message = "Checkout is temporarily unavailable. Try again in a moment.";
  }
  return (
    <section className="study-panel checkout-message" aria-labelledby="checkout-message">
      <h2 id="checkout-message" ref={heading} tabIndex={-1}>{title}</h2>
      <p className="error" role="alert">{message}</p>
      <RequestId error={error} />
      <div className="actions">
        {api?.status === 401 && <Link className={buttonStyles()} href={`/sign-in?next=${encodeURIComponent(path)}`}>Sign in again</Link>}
        {canRetry && <button type="button" className={buttonStyles({ variant: "secondary" })} disabled={waiting} onClick={retry}>Load the latest price</button>}
        {links}
      </div>
    </section>
  );
}
