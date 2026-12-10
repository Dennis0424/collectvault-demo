import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { CheckoutFlow } from "@/components/checkout/checkout-flow";
import { isId } from "@/lib/collection-format";
import { buyingPausedMessage, checkoutPaused } from "@/lib/demo-launch";

export const metadata: Metadata = { title: "Checkout", referrer: "same-origin" };

export default async function CheckoutPage({ params }: PageProps<"/checkout/[listingId]">) {
  const { listingId } = await params;
  if (!isId(listingId)) notFound();
  const id = listingId.toLowerCase();
  return (
    <main id="main-content" className="site-width study-page" tabIndex={-1}>
      <a href={`/listings/${id}`} className="back-link">← Back to listing</a>
      <h1>Checkout</h1>
      {checkoutPaused ? <p className="intro">{buyingPausedMessage}</p> : <CheckoutFlow listingId={id} />}
    </main>
  );
}
