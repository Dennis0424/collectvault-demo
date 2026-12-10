"use client";

import Link from "next/link";
import type { ReactNode } from "react";
import { buttonStyles } from "@/components/ui/button";
import { useListingCooldown } from "@/components/listings/member-listings";
import { ApiError, apiConfigured, type Member } from "@/lib/api/client";
import type { ItemSnapshot, ShippingAddress, Totals } from "@/lib/api/checkout";
import { authConfigured, useAuth } from "@/lib/auth/provider";
import { conditions, finishLabel } from "@/lib/collection-format";

export function CheckoutMember({ path, prompt, action, children }: {
  path: string; prompt: string; action: string; children: (member: Member) => ReactNode;
}) {
  const { client, session } = useAuth();
  if (!authConfigured || !apiConfigured) return <p className="error" role="alert">Checkout is unavailable. Check the local configuration.</p>;
  if (session === undefined) return <p className="intro" role="status">Checking your session…</p>;
  if (!client || !session) {
    return (
      <>
        <p className="intro">{prompt}</p>
        <Link className={buttonStyles()} href={`/sign-in?next=${encodeURIComponent(path)}`}>{action}</Link>
      </>
    );
  }
  return <div key={session.user.id} data-private-account>{children({ client, id: session.user.id })}</div>;
}

export function formatAmount(minor: number, currency: string) {
  return new Intl.NumberFormat("en-MY", { style: "currency", currency }).format(minor / 100);
}

const localTime = new Intl.DateTimeFormat("en-GB", {
  day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", timeZoneName: "short",
});

export function formatTime(value: string | number) {
  return localTime.format(new Date(value));
}

export function ItemFacts({ item }: { item: ItemSnapshot }) {
  return (
    <dl className="checkout-facts" aria-label="Card">
      <div><dt>Card</dt><dd>{item.card_name}</dd></div>
      <div><dt>Set</dt><dd>{item.set_name}</dd></div>
      <div><dt>Number</dt><dd>#{item.collector_number}</dd></div>
      <div><dt>Finish</dt><dd>{finishLabel(item.finish)}</dd></div>
      <div><dt>Condition</dt><dd>{conditions[item.condition] ?? item.condition}</dd></div>
      <div><dt>Language</dt><dd>{item.language === "en" ? "English" : item.language}</dd></div>
    </dl>
  );
}

export function TotalsList({ totals, label = "Order total" }: { totals: Totals; label?: string }) {
  const amount = (minor: number) => formatAmount(minor, totals.currency);
  return (
    <dl className="checkout-totals" aria-label={label}>
      <div><dt>Subtotal</dt><dd>{amount(totals.subtotal_minor)}</dd></div>
      <div><dt>Shipping (simulated)</dt><dd>{amount(totals.shipping_minor)}</dd></div>
      <div><dt>Tax</dt><dd>{amount(totals.tax_minor)}</dd></div>
      <div className="checkout-total"><dt>Total ({totals.currency})</dt><dd>{amount(totals.total_minor)}</dd></div>
    </dl>
  );
}

/** Made-up delivery details. `data-delivery-details` lets evidence captures mask every address block. */
export function AddressLines({ address }: { address: ShippingAddress }) {
  return (
    <address className="checkout-address" data-delivery-details>
      {address.recipient_name}<br />
      {address.line1}<br />
      {address.line2 && <>{address.line2}<br /></>}
      {address.postal_code} {address.city}<br />
      {address.state}, Malaysia
    </address>
  );
}

export function DemoNotice() {
  return (
    <aside className="checkout-demo" aria-labelledby="demo-notice">
      <h2 id="demo-notice">Demo checkout · use made-up details</h2>
      <p>CollectVault is a sandbox demo. Nothing is shipped and no real money moves. Enter a fictional name and address, never your own or anyone else’s real details.</p>
    </aside>
  );
}

export function retryWaitMessage(error: ApiError | undefined, waiting: boolean) {
  if (error?.status !== 429) return undefined;
  if (error.retryAfterSeconds === undefined) return "Too many requests. Wait a moment, then try again.";
  if (!waiting) return "The wait has ended. You can try again.";
  const seconds = error.retryAfterSeconds;
  return `Too many requests. Wait ${seconds} ${seconds === 1 ? "second" : "seconds"} before trying again.`;
}

export function useRetryWait(error: unknown) {
  const api = error instanceof ApiError ? error : undefined;
  return useListingCooldown(api?.status === 429 ? api.retryAt : undefined);
}

export function RequestId({ error }: { error: unknown }) {
  return error instanceof ApiError && error.requestId ? <p className="request-id">Request ID {error.requestId}</p> : null;
}

/** Messages for errors that both checkout pages can receive. */
export function accountMessage(error: unknown) {
  if (!(error instanceof ApiError)) return undefined;
  if (error.code === "EMAIL_UNVERIFIED") return "Verify your email before buying.";
  if (error.code === "ACCOUNT_DISABLED") return "This account is disabled.";
  if (error.status === 401) return "Your session has ended. Sign in again to continue.";
  return undefined;
}
