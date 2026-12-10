"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { buttonStyles } from "@/components/ui/button";
import { ApiError, type Member } from "@/lib/api/client";
import { getManagedListing, hideListing, type ManagedListing } from "@/lib/api/listings";
import { privateQueries } from "@/lib/auth/provider";
import { conditions, isId, money } from "@/lib/collection-format";
import { ListingPhoto, listingStatuses, printingLabel } from "./listing-display";
import { ListingFailure, ListingMember, useListingAction, useListingCooldown } from "./member-listings";

const base = "/admin/listings";

export function Moderation({ id }: { id?: string }) {
  const path = id ? `${base}/${id}` : base;
  return (
    <ListingMember path={path}>{(member) => <ModerationView key={id} member={member} id={id} path={path} />}</ListingMember>
  );
}

function ModerationView({ member, id, path }: { member: Member; id?: string; path: string }) {
  const router = useRouter();
  const [invalid, setInvalid] = useState(false);
  const query = useQuery({
    queryKey: [...privateQueries, "moderation", member.id, id],
    queryFn: ({ signal }) => getManagedListing(member, signal, id!, true),
    enabled: Boolean(id),
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });

  function lookup(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const value = String(new FormData(event.currentTarget).get("listing") ?? "").trim();
    setInvalid(!isId(value));
    if (!isId(value)) return;
    if (value.toLowerCase() === id) void query.refetch();
    else router.push(`${base}/${value.toLowerCase()}`);
  }

  return (
    <>
      <form className="form listing-search listing-lookup" onSubmit={lookup}>
        <div className="field">
          <label htmlFor="lookup-id">Listing ID</label>
          <input id="lookup-id" name="listing" required defaultValue={id} autoComplete="off"
            aria-invalid={invalid} aria-describedby={invalid ? "lookup-error" : undefined} />
        </div>
        <button className={buttonStyles({ variant: "secondary" })}>Look up listing</button>
        {invalid && <p id="lookup-error" className="error" role="alert">Enter a valid listing ID.</p>}
      </form>
      {id && (query.isError
        ? <ListingFailure error={query.error} fallback="We couldn’t look up this listing." path={path} retry={() => void query.refetch()} />
        : query.data
          ? <HideListing key={query.dataUpdatedAt} listing={query.data} member={member} path={path} />
          : <p className="intro" role="status">Looking up listing…</p>)}
    </>
  );
}

function HideListing({ listing: initial, member, path }: { listing: ManagedListing; member: Member; path: string }) {
  const [listing, setListing] = useState(initial);
  const [error, setError] = useState<unknown>();
  const [validation, setValidation] = useState("");
  const [message, setMessage] = useState("");
  const [blocked, setBlocked] = useState(false);
  const action = useListingAction();
  const waiting = useListingCooldown(error instanceof ApiError ? error.retryAt : undefined);

  function hide(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (blocked || waiting) return;
    const reason = String(new FormData(event.currentTarget).get("reason") ?? "").trim();
    if (!reason || Array.from(reason).length > 500) {
      setValidation("Enter a reason of 1–500 characters.");
      return;
    }
    setValidation("");
    void action.run(async (signal) => {
      setError(undefined);
      try {
        setListing(await hideListing(member, signal, listing.id, reason));
        setMessage("Listing hidden from the marketplace.");
      } catch (cause) {
        if (!signal.aborted) {
          setError(cause);
          setBlocked(!(cause instanceof ApiError && cause.status === 429));
        }
      }
    });
  }

  function refresh() {
    void action.run(async (signal) => {
      try {
        const latest = await getManagedListing(member, signal, listing.id, true);
        setListing(latest);
        setMessage(latest.status === "moderated" ? "Listing hidden from the marketplace." : "Latest listing loaded.");
        setError(undefined);
        setBlocked(false);
      } catch (cause) {
        if (!signal.aborted) setError(cause);
      }
    });
  }

  const permissionLost = error instanceof ApiError && [401, 403, 404].includes(error.status);
  if (permissionLost) {
    return <ListingFailure error={error} fallback="We couldn’t load this listing." path={path} />;
  }

  return (
    <section className="study-panel listing-moderation" aria-labelledby="moderation-heading">
      <h2 id="moderation-heading">{listing.variant.card_name}</h2>
      <p className="intro"><Link href={`/catalog/variants/${listing.variant.id}`}>{printingLabel(listing.variant)}</Link></p>
      <dl className="printing-facts">
        <div><dt>Status</dt><dd>{listingStatuses[listing.status]}{listing.availability === "reserved" && " · Reserved"}</dd></div>
        <div><dt>Seller</dt><dd>{listing.seller_display_name}</dd></div>
        <div><dt>Condition</dt><dd>{conditions[listing.condition]}</dd></div>
        <div><dt>Price</dt><dd>{money(listing.price_minor)}</dd></div>
      </dl>
      {listing.description && <p className="intro listing-description">{listing.description}</p>}
      {listing.photos.length > 0 && (
        <ul className="listing-photo-list">
          {listing.photos.map((photo) => <li key={photo.upload_id}><ListingPhoto photo={photo} title={listing.variant.card_name} /></li>)}
        </ul>
      )}
      {message && <p className="intro" role="status">{message}</p>}
      {(listing.status === "active" || listing.status === "paused") ? (
        <form className="form moderation-form" onSubmit={hide}>
          <div className="field">
            <label htmlFor="hide-reason">Reason for hiding</label>
            <textarea id="hide-reason" name="reason" required maxLength={1000} rows={3}
              aria-invalid={Boolean(validation)} aria-describedby="hide-reason-hint" />
            <small id="hide-reason-hint">The reason is recorded in the moderation audit.</small>
          </div>
          {validation && <p className="error" role="alert">{validation}</p>}
          <button className={buttonStyles()} disabled={action.busy || blocked || waiting}>Hide listing</button>
        </form>
      ) : <p className="intro">Moderation actions are unavailable for this status.</p>}
      {error !== undefined && <ListingFailure error={error} fallback="We couldn’t confirm the hide. Refresh the listing before trying again."
        path={path} retry={blocked && !action.busy ? refresh : undefined} retryLabel="Refresh listing" />}
    </section>
  );
}
