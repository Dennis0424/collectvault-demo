import Link from "next/link";
import type { Variant } from "@/lib/api/catalogue";
import type { Listing, ManagedListing } from "@/lib/api/listings";
import { conditions, finishLabel, money } from "@/lib/collection-format";
import { CardPlaceholder } from "@/components/catalogue/card-placeholder";

export const listingStatuses = {
  draft: "Draft",
  active: "Active",
  paused: "Paused",
  moderated: "Hidden by a moderator",
  sold: "Sold",
} satisfies Record<ManagedListing["status"], string>;

export function printingLabel(variant: Variant) {
  return `${variant.card_name} · ${variant.set.name} · #${variant.collector_number} · ${finishLabel(variant.finish)}`;
}

export function ListingPhoto({ photo, title, thumbnail = false }: {
  photo: Listing["photos"][number]; title: string; thumbnail?: boolean;
}) {
  // Read the short-lived URL directly and keep it out of the Next image cache.
  return <img src={photo.url} alt={thumbnail ? "" : `${title}, seller photo ${photo.position}`}
    className={thumbnail ? "listing-thumbnail" : "listing-photo"} referrerPolicy="no-referrer" />;
}

export function ListingRow({ listing, seller = false }: { listing: Listing | ManagedListing; seller?: boolean }) {
  const publicPhoto = seller ? undefined : listing.photos[0];
  return (
    <Link href={`${seller ? "/seller" : ""}/listings/${listing.id}`} prefetch={false} className="printing-row">
      {publicPhoto ? <ListingPhoto photo={publicPhoto} title={listing.variant.card_name} thumbnail /> : <CardPlaceholder />}
      <div>
        <h3>{listing.variant.card_name}</h3>
        <p>{listing.variant.set.name} · #{listing.variant.collector_number} · {finishLabel(listing.variant.finish)}</p>
        <p>
          {conditions[listing.condition]} · {seller && "status" in listing
            ? listing.availability === "reserved" ? "Reserved" : listingStatuses[listing.status]
            : listing.seller_display_name}
        </p>
      </div>
      <div className="listing-row-end">
        <strong>{money(listing.price_minor)}</strong>
        <span className="printing-link">{seller ? "Manage" : "View listing"} <span aria-hidden="true">→</span></span>
      </div>
    </Link>
  );
}
