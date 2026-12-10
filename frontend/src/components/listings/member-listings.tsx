"use client";

import Link from "next/link";
import { useEffect, useRef, useState, useSyncExternalStore, type ReactNode } from "react";
import { buttonStyles } from "@/components/ui/button";
import { ApiError, apiConfigured, type Member } from "@/lib/api/client";
import { authConfigured, useAuth } from "@/lib/auth/provider";

export function ListingMember({ path, children }: { path: string; children: (member: Member) => ReactNode }) {
  const { client, session } = useAuth();
  if (!authConfigured || !apiConfigured) return <p className="error" role="alert">Listing management is unavailable.</p>;
  if (session === undefined) return <p className="intro" role="status">Checking your session…</p>;
  if (!client || !session) {
    return (
      <>
        <p className="intro">Sign in to manage listings.</p>
        <Link className={buttonStyles()} href={`/sign-in?next=${encodeURIComponent(path)}`}>Sign in to manage listings</Link>
      </>
    );
  }
  return <div key={session.user.id} data-private-account>{children({ client, id: session.user.id })}</div>;
}

export function ListingFailure({ error, fallback, path, retry, retryLabel = "Try again", notFoundMessage }: {
  error: unknown; fallback: string; path: string; retry?: () => void; retryLabel?: string; notFoundMessage?: string;
}) {
  const api = error instanceof ApiError ? error : undefined;
  const waiting = useListingCooldown(api?.retryAt);
  let message = fallback;
  switch (api?.code) {
    case "EMAIL_UNVERIFIED": message = "Verify your email before managing listings."; break;
    case "ACCOUNT_DISABLED": message = "This account is disabled."; break;
    case "INVALID_CURSOR": message = "These inventory results have expired. Restart from the first listings."; break;
    case "VERSION_CONFLICT": message = "This listing changed. Load the latest version and review it before editing again."; break;
    case "INVALID_STATE":
    case "LISTING_UNAVAILABLE": message = "This action is unavailable in the listing’s current state. Load the latest listing."; break;
    case "UPLOAD_IN_PROGRESS": message = "This upload is still processing. Check the photos before retrying the same file."; break;
    case "UPLOAD_ID_REUSED": message = "This upload ID cannot accept the selected file. Check the photos and resolve the previous upload."; break;
    case "PAYLOAD_TOO_LARGE": message = "Select an image no larger than 5 MiB."; break;
    case "UNSUPPORTED_MEDIA_TYPE": message = "Select a JPEG, PNG or WebP image."; break;
    default:
      if (api?.status === 401) message = "Sign in again to manage listings.";
      if (api?.status === 403) message = "This account doesn’t have permission to manage this listing.";
      if (api?.status === 404) message = notFoundMessage ?? "This listing is unavailable to this account.";
      if (api?.status === 409) message = "This listing changed or a buyer reserved it. Load the latest listing.";
  }

  if (api?.status === 429) message = rateLimitMessage(api.retryAfterSeconds, waiting);

  return (
    <div>
      <p className="error" role="alert">{message}</p>
      {api?.requestId && <p className="request-id">Request ID {api.requestId}</p>}
      {api?.status === 401 ? <Link href={`/sign-in?next=${encodeURIComponent(path)}`}>Sign in again</Link>
        : retry && api?.status !== 403 && <button type="button" className={buttonStyles({ variant: "secondary" })} onClick={retry} disabled={waiting}>{retryLabel}</button>}
    </div>
  );
}

function rateLimitMessage(seconds: number | undefined, waiting: boolean) {
  if (seconds === undefined) return "Too many requests. Wait a moment, then try again.";
  if (!waiting) return "The wait has ended. You can try again.";
  return `Too many requests. Wait ${seconds} ${seconds === 1 ? "second" : "seconds"} before trying again.`;
}

export function useListingCooldown(until?: number) {
  const [readyThrough, setReadyThrough] = useState(0);
  useEffect(() => {
    const deadline = until;
    if (deadline === undefined) return;
    let timer: ReturnType<typeof setTimeout>;
    const check = () => {
      const now = Date.now();
      if (deadline <= now) setReadyThrough(now);
      else timer = setTimeout(check, Math.min(deadline - now, 2_147_483_647));
    };
    check();
    return () => clearTimeout(timer);
  }, [until]);
  return until !== undefined && until > readyThrough;
}

export function ListingRateLimit({ retryAt, seconds, href, label }: {
  retryAt?: number; seconds?: number; href: string; label: string;
}) {
  const waiting = useListingCooldown(retryAt);
  return (
    <>
      <p className="error" role="alert">{rateLimitMessage(seconds, waiting)}</p>
      {!waiting && <a href={href}>{label}</a>}
    </>
  );
}

export function useListingAction() {
  const current = useRef<AbortController | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => () => current.current?.abort(), []);

  async function run(task: (signal: AbortSignal) => Promise<void>) {
    if (current.current) return;
    const action = new AbortController();
    current.current = action;
    setBusy(true);
    try {
      await task(action.signal);
    } finally {
      current.current = null;
      if (!action.signal.aborted) setBusy(false);
    }
  }

  return { busy, run };
}

const markerChanged = "collectvault:listing-recovery";

function subscribe(callback: () => void) {
  window.addEventListener(markerChanged, callback);
  window.addEventListener("storage", callback);
  return () => {
    window.removeEventListener(markerChanged, callback);
    window.removeEventListener("storage", callback);
  };
}

export function useListingMarker(key: string) {
  const value = useSyncExternalStore(subscribe, () => {
    try {
      return window.localStorage.getItem(key);
    } catch {
      return false;
    }
  }, () => undefined);

  async function replace(expected: string | null, next: string | null) {
    function update() {
      try {
        if (window.localStorage.getItem(key) !== expected) return false;
        if (next === null) window.localStorage.removeItem(key);
        else window.localStorage.setItem(key, next);
      } catch {
        return false;
      }
      window.dispatchEvent(new Event(markerChanged));
      return true;
    }

    return navigator.locks ? navigator.locks.request(key, update) : update();
  }

  return { value, replace };
}

export function uncertainWrite(error: unknown) {
  return !(error instanceof ApiError) || error.status >= 500 || error.status === 408
    || (error.status >= 200 && error.status < 300);
}
