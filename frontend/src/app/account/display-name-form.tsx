"use client";

import type { Session, SupabaseClient } from "@supabase/supabase-js";
import { useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { buttonStyles } from "@/components/ui/button";
import { AccountError, displayNameLimit, normalizeDisplayName, updateDisplayName, type Account } from "@/lib/api/account";
import { accountQueryKey } from "@/lib/auth/provider";

const fieldId = "display-name";
const problems = {
  empty: "Enter a display name.",
  long: `Use ${displayNameLimit} characters or fewer.`,
  control: "Remove tabs and other control characters.",
};

function nameError(details: Record<string, unknown> | undefined) {
  const fields = Array.isArray(details?.fields) ? details.fields as { path?: unknown }[] : [];
  return fields.some((field) => typeof field?.path === "string" && field.path.split(".").at(-1) === "display_name")
    ? `Enter 1 to ${displayNameLimit} characters, without tabs or line breaks.` : undefined;
}

/** Edits the name buyers see on this member's listings. The saved account replaces the cached one. */
export function DisplayNameForm({ client, session, account }: { client: SupabaseClient; session: Session; account: Account }) {
  const queries = useQueryClient();
  const [value, setValue] = useState(account.display_name);
  const [fieldError, setFieldError] = useState<string>();
  const [failure, setFailure] = useState<unknown>();
  const [saved, setSaved] = useState<string>();
  const [busy, setBusy] = useState(false);
  const current = useRef<AbortController | null>(null);
  const field = useRef<HTMLInputElement>(null);

  useEffect(() => () => current.current?.abort(), []);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    setSaved(undefined);
    setFailure(undefined);
    const normalized = normalizeDisplayName(value);
    if ("problem" in normalized) {
      setFieldError(problems[normalized.problem]);
      field.current?.focus();
      return;
    }
    setFieldError(undefined);
    current.current?.abort();
    const controller = new AbortController();
    current.current = controller;
    setBusy(true);
    try {
      const updated = await updateDisplayName(client, session, controller.signal, normalized.name);
      queries.setQueryData([...accountQueryKey, session.user.id], updated);
      setValue(updated.display_name);
      setSaved(updated.display_name);
    } catch (error) {
      if (controller.signal.aborted) return;
      const api = error instanceof AccountError ? error : undefined;
      const invalid = api?.status === 422 ? nameError(api.details) : undefined;
      if (invalid) {
        setFieldError(invalid);
        field.current?.focus();
      } else {
        setFailure(error);
      }
    } finally {
      if (current.current === controller) setBusy(false);
    }
  }

  const api = failure instanceof AccountError ? failure : undefined;
  const message = failure === undefined ? undefined
    : api?.code === "EMAIL_UNVERIFIED" ? "Verify your email before changing your name."
    : api?.code === "ACCOUNT_DISABLED" ? "This account is disabled, so its name can’t be changed."
    : api?.status === 401 ? "Your session has ended. Sign in again to change your name."
    : api?.status === 429 ? "Too many requests. Wait a moment, then try again."
    : "We couldn’t confirm the change. Try again; saving the same name twice is safe.";
  const describedBy = ["display-name-hint", fieldError && "display-name-error"].filter(Boolean).join(" ");

  return (
    <form className="form account-name" noValidate onSubmit={submit} aria-labelledby="account-name-heading">
      <h2 id="account-name-heading">Your seller name</h2>
      <div className="field">
        <label htmlFor={fieldId}>Display name</label>
        <input id={fieldId} ref={field} name="display_name" autoComplete="nickname" value={value} readOnly={busy}
          aria-invalid={fieldError ? true : undefined} aria-describedby={describedBy}
          onChange={(event) => {
            setValue(event.target.value);
            setSaved(undefined);
            if (fieldError) setFieldError(undefined);
          }} />
        <small id="display-name-hint">Buyers see this name on your listings. Use 1 to {displayNameLimit} characters, not your real name.</small>
        {fieldError && <p id="display-name-error" className="field-error">{fieldError}</p>}
      </div>
      {saved !== undefined && <p className="checkout-notice" role="status">Saved. Buyers now see “{saved}”.</p>}
      {busy && <p className="intro" role="status">Saving your name…</p>}
      {message && <p className="error" role="alert">{message}</p>}
      {api?.requestId && <p className="request-id">Request ID {api.requestId}</p>}
      {api?.status === 401 && <Link className={buttonStyles({ variant: "secondary" })} href="/sign-in?next=%2Faccount">Sign in again</Link>}
      {/* Not disabled while saving, so keyboard focus stays on the button; a second submit is ignored. */}
      <button className={buttonStyles()} aria-disabled={busy || undefined}>Save name</button>
    </form>
  );
}
