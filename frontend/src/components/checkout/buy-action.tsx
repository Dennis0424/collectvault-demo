"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { buttonStyles } from "@/components/ui/button";
import { apiConfigured } from "@/lib/api/client";
import { getManagedListing } from "@/lib/api/listings";
import { authConfigured, useAuth } from "@/lib/auth/provider";

/** The buy area of a public listing. The API still refuses self-purchase if this check is skipped. */
export function BuyAction({ listingId, reserved }: { listingId: string; reserved: boolean }) {
  const { client, session } = useAuth();
  const memberId = session?.user.id;
  const [ownership, setOwnership] = useState<{ member: string; own: boolean }>();

  useEffect(() => {
    if (reserved || !client || !memberId) return;
    const controller = new AbortController();
    // Only the seller can read the private listing; anyone else gets 404. Any failure leaves the buy action,
    // and checkout then reports a self-purchase.
    getManagedListing({ client, id: memberId }, controller.signal, listingId).then(
      () => setOwnership({ member: memberId, own: true }),
      () => {
        if (!controller.signal.aborted) setOwnership({ member: memberId, own: false });
      },
    );
    return () => controller.abort();
  }, [client, memberId, listingId, reserved]);

  if (reserved) {
    return (
      <section className="listing-buy" aria-labelledby="listing-buy">
        <h2 id="listing-buy">Unavailable</h2>
        <p>This card is reserved while another checkout finishes, so it can’t be bought right now.</p>
        <Link href="/marketplace">Browse available listings</Link>
      </section>
    );
  }
  if (!authConfigured || !apiConfigured) return null;
  if (session === undefined) return <p className="listing-buy intro" role="status">Checking your session…</p>;
  if (!session) {
    return (
      <section className="listing-buy" aria-labelledby="listing-buy">
        <h2 id="listing-buy">Purchase</h2>
        <p>Sign in to review the total and reserve it.</p>
        <Link className={buttonStyles()} href={`/sign-in?next=${encodeURIComponent(`/listings/${listingId}`)}`}>Sign in to buy</Link>
      </section>
    );
  }
  if (!ownership || ownership.member !== memberId) return <p className="listing-buy intro" role="status">Checking purchase options…</p>;
  if (ownership.own) {
    return (
      <section className="listing-buy" aria-labelledby="listing-buy" data-private-account>
        <h2 id="listing-buy">Your listing</h2>
        <p>You can’t buy your own card.</p>
        <Link className={buttonStyles({ variant: "secondary" })} href={`/seller/listings/${listingId}`}>Manage this listing</Link>
      </section>
    );
  }
  return (
    <section className="listing-buy" aria-labelledby="listing-buy">
      <h2 id="listing-buy">Purchase</h2>
      <p>Review the total, including simulated shipping, before you reserve it.</p>
      <Link className={buttonStyles()} href={`/checkout/${listingId}`} prefetch={false}>Buy this card</Link>
    </section>
  );
}
