"use client";

import { useQuery } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import Link from "next/link";
import { buttonStyles } from "@/components/ui/button";
import { ApiError, type Member } from "@/lib/api/client";
import {
  editListing, getManagedListing, removePhoto, setListingVisibility, uploadPhoto, type ListingEdit, type ManagedListing,
} from "@/lib/api/listings";
import { privateQueries } from "@/lib/auth/provider";
import { conditions, isId, money } from "@/lib/collection-format";
import { ListingFields, readListingFields } from "./listing-fields";
import { ListingPhoto, listingStatuses, printingLabel } from "./listing-display";
import { ListingFailure, ListingMember, uncertainWrite, useListingAction, useListingCooldown, useListingMarker } from "./member-listings";

const secondary = buttonStyles({ variant: "secondary" });
const imageTypes = ["image/jpeg", "image/png", "image/webp"];

export function SellerEditor({ id }: { id: string }) {
  const path = `/seller/listings/${id}`;
  return <ListingMember path={path}>{(member) => <EditorLoader member={member} id={id} path={path} />}</ListingMember>;
}

function EditorLoader({ member, id, path }: { member: Member; id: string; path: string }) {
  const query = useQuery({
    queryKey: [...privateQueries, "seller-editor", member.id, id],
    queryFn: ({ signal }) => getManagedListing(member, signal, id),
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  if (query.isError) {
    return <ListingFailure error={query.error} fallback="We couldn’t load this listing." path={path} retry={() => void query.refetch()} />;
  }
  if (!query.data) return <p className="intro" role="status">Loading your listing…</p>;
  return <Editor member={member} initial={query.data} path={path} />;
}

async function fingerprint(file: File) {
  const digest = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

function Editor({ member, initial, path }: { member: Member; initial: ManagedListing; path: string }) {
  const [listing, setListing] = useState(initial);
  const [reset, setReset] = useState(0);
  const [dirty, setDirty] = useState(false);
  const [mustRefresh, setMustRefresh] = useState(false);
  const [unavailable, setUnavailable] = useState<ApiError>();
  const [message, setMessage] = useState("");
  const [error, setError] = useState<{ cause: unknown; text: string; discard?: boolean }>();
  const [file, setFile] = useState<File>();
  const [reviewedMarker, setReviewedMarker] = useState<string>();
  const [uploadRetryAt, setUploadRetryAt] = useState<number>();
  const [listingRetryAt, setListingRetryAt] = useState<number>();
  const uploadWaiting = useListingCooldown(uploadRetryAt);
  const listingWaiting = useListingCooldown(listingRetryAt);
  const action = useListingAction();
  const { id } = listing;
  const { value: marker, replace } = useListingMarker(`collectvault:listing-upload:${member.id}:${id.toLowerCase()}`);
  const [pendingId, pendingHash, decision] = typeof marker === "string" ? marker.split(":") : [];
  const pending = typeof marker === "string" && isId(pendingId) && /^[a-f0-9]{64}$/.test(pendingHash ?? "");
  const unrecoverable = marker === false || (typeof marker === "string" && !pending);
  const discarding = pending && decision === "discard";
  const reviewed = pending && !discarding && marker === reviewedMarker;
  const noHold = listing.availability !== "reserved";
  const canChangePhotos = noHold && (listing.status === "draft" || listing.status === "paused");
  const canEdit = canChangePhotos || (noHold && listing.status === "active");
  const needsRefresh = mustRefresh || action.busy || listingWaiting;
  const canStartUpload = canChangePhotos && listing.photos.length < 4 && marker === null;

  function apply(latest: ManagedListing) {
    setListing(latest);
    setMustRefresh(false);
    setDirty(false);
    setReset((n) => n + 1);
  }

  function failed(cause: unknown, text: string, refresh: boolean) {
    if (cause instanceof ApiError && [401, 403, 404].includes(cause.status)) setUnavailable(cause);
    if (refresh || (cause instanceof ApiError && [409, 412].includes(cause.status))) setMustRefresh(true);
    setError({ cause, text });
  }

  function perform(task: (signal: AbortSignal) => Promise<void>, text: string, refresh = true) {
    void action.run(async (signal) => {
      setError(undefined);
      setMessage("");
      try {
        await task(signal);
      } catch (cause) {
        if (!signal.aborted) {
          if (cause instanceof ApiError && cause.status === 429) setListingRetryAt(cause.retryAt);
          failed(cause, text, refresh && uncertainWrite(cause));
        }
      }
    });
  }

  async function refresh(signal: AbortSignal) {
    const latest = await getManagedListing(member, signal, id);
    apply(latest);
    if (discarding) {
      setMessage("Retry removal to confirm the discard.");
    } else if (pending && latest.photos.some((photo) => photo.upload_id === pendingId)) {
      if (await replace(marker, null)) {
        setReviewedMarker(undefined);
        setFile(undefined);
        setMessage("Your photo is verified.");
      }
    } else if (pending) {
      setReviewedMarker(marker);
      setMessage("The previous photo is not verified yet. Choose how to resolve the upload.");
    } else {
      setMessage("Latest listing loaded.");
    }
    return latest;
  }

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canEdit || needsRefresh || !dirty) return;
    let body: ListingEdit;
    try {
      const values = readListingFields(event.currentTarget, listing);
      body = { expected_version: listing.version };
      if (canChangePhotos && values.condition !== listing.condition) body.condition = values.condition;
      if (values.price_minor !== listing.price_minor) body.price_minor = values.price_minor;
      if (values.description !== listing.description) body.description = values.description;
      if (Object.keys(body).length === 1) throw new Error("Change the condition, price or description before saving.");
    } catch (cause) {
      setError({ cause, text: (cause as Error).message });
      return;
    }
    perform(async (signal) => {
      apply(await editListing(member, signal, id, body));
      setMessage("Listing details saved.");
    }, "We couldn’t save the listing. Check the condition, price and description.");
  }

  function visibility(publish: boolean) {
    if (needsRefresh || dirty || (publish && (!canChangePhotos || marker !== null || !listing.photos.length))
      || (!publish && (!noHold || listing.status !== "active"))) return;
    perform(async (signal) => {
      apply(await setListingVisibility(member, signal, id, listing.version, publish));
      setMessage(publish ? "Listing published." : "Listing paused.");
    }, "We couldn’t change visibility. Publishing requires verified photos and all uploads resolved.");
  }

  function sendPhoto(event: FormEvent<HTMLFormElement>, retry: boolean) {
    event.preventDefault();
    if (needsRefresh || uploadWaiting || dirty || !file || !(retry ? reviewed && canChangePhotos : canStartUpload)) return;
    const input = file;
    if (!imageTypes.includes(input.type) || input.size > 5 * 1024 * 1024 || !input.size) {
      setError({ cause: null, text: "Select a JPEG, PNG or WebP image no larger than 5 MiB." });
      return;
    }
    perform(async (signal) => {
      const digest = await fingerprint(input);
      signal.throwIfAborted();
      if (retry && digest !== pendingHash) {
        setError({ cause: null, text: "Select the original image to retry this upload. To use another file, remove the previous upload first." });
        return;
      }
      const uploadId = retry ? pendingId : crypto.randomUUID();
      const attempt = `${uploadId}:${digest}`;
      if (!await replace(retry ? attempt : null, attempt)) {
        setError({ cause: null, text: "Upload recovery changed. Refresh the listing before continuing." });
        return;
      }
      setReviewedMarker(undefined);
      try {
        await uploadPhoto(member, signal, id, uploadId, input);
      } catch (cause) {
        if (signal.aborted) return;
        if (cause instanceof ApiError && cause.status === 429) {
          setUploadRetryAt(cause.retryAt);
          if (retry) setReviewedMarker(attempt);
        }
        if (!retry && cause instanceof ApiError && [400, 401, 403, 404, 413, 415, 422, 429].includes(cause.status)) {
          await replace(attempt, null);
        }
        failed(cause, "We couldn’t verify the upload. Choose a valid photo or check the current photos before retrying.", uncertainWrite(cause));
        return;
      }
      setMustRefresh(true);
      const latest = await getManagedListing(member, signal, id);
      apply(latest);
      if (latest.photos.some((photo) => photo.upload_id === uploadId)) {
        if (await replace(attempt, null)) {
          setFile(undefined);
          setMessage("Your photo is verified.");
        }
      } else {
        setReviewedMarker(attempt);
        setMessage("The photo is not in the current listing. Review the upload before continuing.");
      }
    }, "We couldn’t refresh the photos. Load the listing before trying again.");
  }

  function deletePhoto(uploadId: string, previousUpload = false) {
    if (!canChangePhotos || action.busy || dirty || (previousUpload && !pending)) return;
    perform(async (signal) => {
      const discardMarker = previousUpload && pending ? `${pendingId}:${pendingHash}:discard` : null;
      if (discardMarker && typeof marker === "string" && marker !== discardMarker && !await replace(marker, discardMarker)) {
        setError({ cause: null, text: "Upload recovery changed. Refresh the photos before continuing." });
        return;
      }
      try {
        await removePhoto(member, signal, id, uploadId);
      } catch (cause) {
        if (signal.aborted) return;
        if (cause instanceof ApiError && [401, 403].includes(cause.status)) {
          failed(cause, "We couldn’t confirm the discard.", false);
        } else {
          if ((!previousUpload && uncertainWrite(cause)) || (cause instanceof ApiError && [409, 412].includes(cause.status))) {
            setMustRefresh(true);
          }
          setError({ cause, text: "We couldn’t confirm the discard. Try removing the photo again.", discard: true });
        }
        return;
      }
      if (discardMarker) {
        await replace(discardMarker, null);
        setReviewedMarker(undefined);
        setFile(undefined);
      }
      setListing((current) => ({ ...current, photos: current.photos.filter((photo) => photo.upload_id !== uploadId) }));
      setMustRefresh(true);
      setMessage("Photo removal confirmed. Refresh the listing before making other changes.");
      if (listingWaiting) return;
      const latest = await getManagedListing(member, signal, id);
      apply(latest);
      setMessage("Photo removed.");
    }, "We couldn’t refresh the listing after the photo was removed.");
  }

  if (unavailable) {
    return <ListingFailure error={unavailable} fallback="We couldn’t open this listing." path={path} retry={() => location.reload()} />;
  }

  return (
    <>
      <p className="intro"><Link href={`/catalog/variants/${listing.variant.id}`}>{printingLabel(listing.variant)}</Link></p>
      <p><strong>{listingStatuses[listing.status]}</strong>{listing.availability === "reserved" && " · Reserved"} · {money(listing.price_minor)}</p>
      {listing.status === "active" && <p><a href={`/listings/${listing.id}`}>Open public listing</a></p>}
      {message && <p className="intro" role="status">{message}</p>}
      {error && <ListingFailure error={error.cause} fallback={error.text} path={path}
        notFoundMessage={error.discard ? error.text : undefined} />}
      {mustRefresh && (
        <div className="study-panel listing-reload">
          <p>Loading the latest listing replaces any unsaved changes. Review it before trying again.</p>
          <button type="button" className={secondary} disabled={action.busy || listingWaiting}
            onClick={() => perform(refreshForEditor, "We couldn’t load the latest listing.")}>Load latest listing</button>
        </div>
      )}
      <div className="listing-editor-grid">
        <section className="study-panel" aria-labelledby="listing-details">
          <h2 id="listing-details">Listing details</h2>
          {canEdit ? (
            <form key={reset} onSubmit={save} onChange={() => setDirty(true)}>
              <fieldset className="form" disabled={needsRefresh}>
                <ListingFields listing={listing} conditionEditable={canChangePhotos} />
                <div className="actions">
                  <button className={buttonStyles()} disabled={!dirty}>Save details</button>
                  {dirty && <button type="button" className={secondary} onClick={() => apply(listing)}>Discard changes</button>}
                </div>
              </fieldset>
            </form>
          ) : (
            <>
              <p>{conditions[listing.condition]}</p>
              {listing.description && <p className="listing-description">{listing.description}</p>}
              <p className="intro">This listing is read-only.{!noHold && " A buyer’s checkout is holding it."}
                {!noHold && listing.status === "active" && " It becomes editable again only if that checkout ends without payment."}</p>
              {!noHold && <button className={secondary} disabled={needsRefresh}
                onClick={() => perform(refreshForEditor, "We couldn’t refresh this listing.")}>Refresh listing</button>}
            </>
          )}
        </section>
        <section className="study-panel" aria-labelledby="listing-photos">
          <h2 id="listing-photos">Verified photos</h2>
          {listing.photos.length ? (
            <ul className="listing-photo-list">
              {listing.photos.map((photo) => (
                <li key={photo.upload_id}>
                  <ListingPhoto photo={photo} title={listing.variant.card_name} />
                  {canChangePhotos && (
                    <button type="button" className={secondary} disabled={action.busy || dirty || photo.upload_id === pendingId}
                      onClick={() => deletePhoto(photo.upload_id)}>Remove photo {photo.position}</button>
                  )}
                </li>
              ))}
            </ul>
          ) : <p className="intro">No verified photos yet.</p>}
          {dirty && <p className="intro">Save or discard your changes before changing photos or visibility.</p>}
          {unrecoverable && canChangePhotos && <p className="error" role="alert">Photo recovery is unavailable in this browser. Reload with browser storage enabled.</p>}
          {pending && (
            <div className="vault-recovery">
              <h3>{discarding ? "Discard awaiting confirmation" : "Review the previous upload"}</h3>
              <p>{discarding
                ? "Retry removal before uploading another photo or publishing."
                : "Refresh the photos to retry with the original file, or remove the previous upload."}</p>
            </div>
          )}
          <div className="actions listing-photo-actions">
            {!mustRefresh && (
              <button type="button" className={secondary} disabled={action.busy || dirty || listingWaiting}
                onClick={() => perform(refreshForEditor, "We couldn’t refresh the photos.")}>Refresh photos</button>
            )}
            {pending && canChangePhotos && (
              <button type="button" className={secondary} disabled={action.busy || dirty}
                onClick={() => deletePhoto(pendingId, true)}>Remove previous upload</button>
            )}
          </div>
          {(canStartUpload || (reviewed && canChangePhotos)) && (
            <form className="form" onSubmit={(event) => sendPhoto(event, reviewed)}>
              <fieldset className="form" disabled={needsRefresh || dirty}>
                <div className="field">
                  <label htmlFor="listing-image">{reviewed ? "Original photo file" : "Photo file"}</label>
                  <input id="listing-image" key={reviewed ? "retry" : "new"} type="file" accept={imageTypes.join(",")}
                    onChange={(event) => setFile(event.target.files?.[0])} aria-describedby="photo-limits" />
                  <small id="photo-limits">JPEG, PNG or WebP. Up to 5 MiB and 16 megapixels.</small>
                  {file && <small>Selected file · {file.name}</small>}
                </div>
                {uploadWaiting && <p className="intro" role="status">Uploads can resume after the retry wait ends.</p>}
                <button className={buttonStyles()} disabled={!file || uploadWaiting}>{reviewed ? "Retry same upload" : "Upload photo"}</button>
              </fieldset>
            </form>
          )}
        </section>
        {canEdit && (
          <section className="study-panel" aria-labelledby="listing-visibility">
            <h2 id="listing-visibility">Marketplace visibility</h2>
            {listing.status === "active" ? (
              <>
                <p className="intro">Pause this listing to remove it from public results.</p>
                <button type="button" className={secondary} disabled={needsRefresh || dirty} onClick={() => visibility(false)}>Pause listing</button>
              </>
            ) : (
              <>
                <p className="intro">Publish once this listing has a verified photo and any previous upload is resolved.</p>
                <button type="button" className={buttonStyles()} disabled={needsRefresh || dirty || marker !== null || !listing.photos.length}
                  onClick={() => visibility(true)}>Publish listing</button>
              </>
            )}
          </section>
        )}
      </div>
    </>
  );

  async function refreshForEditor(signal: AbortSignal) {
    await refresh(signal);
  }
}
