import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { CardPlaceholder } from "@/components/catalogue/card-placeholder";
import { BuyAction } from "@/components/checkout/buy-action";
import { ListingRateLimit } from "@/components/listings/member-listings";
import { ListingPhoto, printingLabel } from "@/components/listings/listing-display";
import { ApiError } from "@/lib/api/client";
import { getListing } from "@/lib/api/listings";
import { browseServerApi } from "@/lib/api/public-server";
import { conditions, isId, money } from "@/lib/collection-format";
import { buyingPausedMessage, checkoutPaused } from "@/lib/demo-launch";

export const metadata: Metadata = { title: "Listing details" };

export default async function ListingPage({ params }: PageProps<"/listings/[id]">) {
  const { id } = await params;
  if (!isId(id)) notFound();
  const result = await getListing(browseServerApi, id).then((listing) => ({ listing }), (error: unknown) => ({ error }));
  if ("error" in result) {
    const error = result.error instanceof ApiError ? result.error : undefined;
    if (error?.status === 404) notFound();
    return (
      <main id="main-content" className="site-width study-page" tabIndex={-1}>
        <a href="/marketplace" className="back-link">← Back to marketplace</a>
        <h1>Listing details</h1>
        {error?.status === 429 ? (
          <ListingRateLimit retryAt={error.retryAt} seconds={error.retryAfterSeconds}
            href={`/listings/${id}`} label="Retry listing" />
        ) : (
          <>
            <p className="error" role="alert">We couldn’t load this listing.</p>
            <a href={`/listings/${id}`}>Retry listing</a>
          </>
        )}
        {error?.requestId && <p className="request-id">Request ID {error.requestId}</p>}
      </main>
    );
  }
  const { listing } = result;
  const { variant } = listing;
  return (
    <main id="main-content" className="site-width study-page" tabIndex={-1}>
      <a href="/marketplace" className="back-link">← Back to marketplace</a>
      <div className="listing-detail">
        {listing.photos.length > 0 ? (
          <section aria-label="Seller photos" className="listing-gallery">
            {listing.photos.map((photo) => <ListingPhoto key={photo.upload_id} photo={photo} title={variant.card_name} />)}
          </section>
        ) : (
          <div role="img" aria-label="Seller photos are unavailable"><CardPlaceholder large /></div>
        )}
        <div>
          <h1>{variant.card_name}</h1>
          <p className="intro"><Link href={`/catalog/variants/${variant.id}`}>{printingLabel(variant)}</Link></p>
          <p className="listing-price">{money(listing.price_minor)}</p>
          <dl className="printing-facts">
            <div><dt>Availability</dt><dd>{listing.availability === "reserved" ? "Reserved" : "Available"}</dd></div>
            <div><dt>Condition</dt><dd>{conditions[listing.condition]}</dd></div>
            <div><dt>Seller</dt><dd>{listing.seller_display_name}</dd></div>
          </dl>
          {listing.description && <p className="intro listing-description">{listing.description}</p>}
          {checkoutPaused
            ? <p className="listing-buy intro">{buyingPausedMessage}</p>
            : <BuyAction listingId={listing.id.toLowerCase()} reserved={listing.availability === "reserved"} />}
        </div>
      </div>
    </main>
  );
}
