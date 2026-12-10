"use client";

import { useEffect, useRef } from "react";
import Link from "next/link";
import { ApiError } from "@/lib/api/client";
import { buttonStyles } from "@/components/ui/button";

export function useVaultAction() {
  const current = useRef<AbortController | null>(null);
  useEffect(() => () => current.current?.abort(), []);
  return {
    current,
    begin() {
      const action = new AbortController();
      current.current = action;
      return action;
    },
  };
}

export function VaultFailure({ error, fallback, retry, signInTo = "/vault" }: {
  error: unknown; fallback: string; retry?: () => void; signInTo?: string;
}) {
  const failure = error instanceof ApiError ? error : undefined;
  let message = fallback;
  if (failure?.status === 401) message = "Sign in again to open your vault.";
  if (failure?.status === 403) {
    message = failure.code === "EMAIL_UNVERIFIED" ? "Verify your email to use your vault."
      : failure.code === "ACCOUNT_DISABLED" ? "This account is disabled."
      : "This account can’t access the vault.";
  }
  if (failure?.status === 404) message = "This copy is no longer available.";
  if (failure?.status === 429) message = "Too many requests. Wait a moment before trying again.";
  if (failure?.status === 422) message = "Check the copy condition, cost and note.";

  return (
    <div>
      <p className="error" role="alert">{message}</p>
      {failure?.requestId && <p className="request-id">Request ID {failure.requestId}</p>}
      {failure?.status === 401 ? (
        <Link href={`/sign-in?next=${encodeURIComponent(signInTo)}`}>Sign in again</Link>
      ) : retry && failure?.status !== 403 ? (
        <button type="button" className={buttonStyles({ variant: "secondary" })} onClick={retry}>Try again</button>
      ) : null}
    </div>
  );
}
