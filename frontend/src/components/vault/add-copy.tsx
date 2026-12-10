"use client";

import { useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";
import { buttonStyles } from "@/components/ui/button";
import { ApiError, apiConfigured, type Member } from "@/lib/api/client";
import { addCopy, getCopies, getSummary, type VaultItem } from "@/lib/api/vault";
import { authConfigured, useAuth, vaultQueryKey } from "@/lib/auth/provider";
import { conditions, money } from "@/lib/collection-format";
import { CopyFields, readCopy } from "./copy-fields";
import { useVaultAction, VaultFailure } from "./vault-feedback";

export function AddCopy({ variantId }: { variantId: string }) {
  const { client, session } = useAuth();

  return (
    <section className="study-panel add-panel" aria-labelledby="add-heading">
      <div className="section-intro">
        <h2 id="add-heading">Add a copy</h2>
        <p>Save one physical copy of this printing to your private vault.</p>
      </div>
      {!authConfigured || !apiConfigured ? (
        <p role="alert">Vault access is unavailable.</p>
      ) : session === undefined ? (
        <p role="status">Checking your session…</p>
      ) : !session || !client ? (
        <Link href={`/sign-in?next=${encodeURIComponent(`/catalog/variants/${variantId}`)}`} className={buttonStyles()}>Sign in to add a copy</Link>
      ) : (
        <AddCopyForm key={`${session.user.id}/${variantId}`} member={{ client, id: session.user.id }} id={variantId} />
      )}
    </section>
  );
}

function pendingSave(key: string) {
  try {
    const storage = window.localStorage;
    const attempt = storage.getItem(key);
    if (attempt !== null) return attempt;

    // Earlier builds keyed this marker by the spelling in the URL.
    const split = key.lastIndexOf(":") + 1;
    const prefix = key.slice(0, split);
    const printingId = key.slice(split).toLowerCase();
    const legacyKey = Object.keys(storage).find((name) =>
      name !== key && name.startsWith(prefix) && name.slice(split).toLowerCase() === printingId,
    );
    const legacyAttempt = legacyKey === undefined ? null : storage.getItem(legacyKey);
    if (legacyKey !== undefined && legacyAttempt !== null) {
      const current = storage.getItem(key);
      if (current !== null) return current;
      storage.setItem(key, legacyAttempt);
      storage.removeItem(legacyKey);
    }
    return legacyAttempt;
  } catch {
    return undefined;
  }
}

function phaseForPendingSave(value: ReturnType<typeof pendingSave>) {
  if (value === undefined) return "storage-unavailable";
  return value === null ? "idle" : "recheck";
}

function clearPendingSave(key: string, attempt: string) {
  try {
    if (window.localStorage.getItem(key) === attempt) {
      window.localStorage.removeItem(key);
    }
  } catch {
    // Leave the recovery guard in place whenever it cannot be cleared.
  }
}

function AddCopyForm({ member, id }: { member: Member; id: string }) {
  const router = useRouter();
  const queries = useQueryClient();
  const { begin, current } = useVaultAction();
  const key = `collectvault:vault-create:${member.id}:${id}`;
  const [phase, setPhase] = useState<
    "initializing" | "idle" | "saving" | "recheck" | "checking" | "review" | "check-failed" | "storage-unavailable"
  >("initializing");
  const [error, setError] = useState<unknown>();
  const [invalid, setInvalid] = useState("");
  const [review, setReview] = useState<{ attempt: string; recent: VaultItem[] }>();

  useEffect(() => {
    setPhase(phaseForPendingSave(pendingSave(key)));
  }, [key]);

  async function refreshBeforeRetry(action: AbortController, attempt: string) {
    setPhase("checking");
    try {
      const [page] = await Promise.all([getCopies(member, action.signal), getSummary(member, action.signal)]);
      if (action.signal.aborted) return;
      await queries.invalidateQueries({ queryKey: vaultQueryKey(member.id) });
      if (action.signal.aborted) return;
      const stored = pendingSave(key);
      if (stored !== attempt) {
        setPhase(phaseForPendingSave(stored));
        return;
      }
      setReview({ attempt, recent: page.items.filter((copy) => copy.variant.id === id) });
      setPhase("review");
    } catch {
      if (!action.signal.aborted) setPhase("check-failed");
    }
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (phase !== "idle" || current.current) return;
    const stored = pendingSave(key);
    if (stored !== null) {
      setPhase(phaseForPendingSave(stored));
      return;
    }

    let copy;
    try {
      copy = readCopy(event.currentTarget);
      setInvalid("");
    } catch (error) {
      setInvalid(error instanceof Error ? error.message : "Check the copy details.");
      return;
    }

    const attempt = crypto.randomUUID();
    try {
      // Persist only the attempt marker before a reload can interrupt the POST.
      window.localStorage.setItem(key, attempt);
    } catch {
      setPhase("storage-unavailable");
      return;
    }

    const action = begin();
    setPhase("saving");
    setError(undefined);
    try {
      const result = await addCopy(member, action.signal, { variant_id: id, ...copy }).then(
        () => ({ saved: true } as const),
        (error: unknown) => ({ saved: false, error } as const),
      );
      if (action.signal.aborted) return;

      if (!result.saved) {
        const { error } = result;
        if (!(error instanceof ApiError) || error.status >= 500 || error.status < 400) {
          await refreshBeforeRetry(action, attempt);
        } else {
          clearPendingSave(key, attempt);
          setError(error);
          setPhase(phaseForPendingSave(pendingSave(key)));
        }
        return;
      }

      clearPendingSave(key, attempt);
      await queries.invalidateQueries({ queryKey: vaultQueryKey(member.id) });
      if (!action.signal.aborted) router.push("/vault");
    } finally {
      current.current = null;
    }
  }

  async function recheck() {
    if (current.current) return;
    const attempt = pendingSave(key);
    if (!attempt) {
      setPhase(phaseForPendingSave(attempt));
      return;
    }
    try {
      await refreshBeforeRetry(begin(), attempt);
    } finally {
      current.current = null;
    }
  }

  function acknowledgeReview() {
    if (!review) return;
    clearPendingSave(key, review.attempt);
    setReview(undefined);
    setPhase(phaseForPendingSave(pendingSave(key)));
  }

  return (
    <div data-private-account>
      <form className="form" method="post" onSubmit={save}>
        <CopyFields />
        {invalid && <p className="error" role="alert">{invalid}</p>}
        {error !== undefined && <VaultFailure error={error} fallback="We couldn’t add the copy." signInTo={`/catalog/variants/${id}`} />}
        <button className={buttonStyles()} disabled={phase !== "idle"}>{phase === "saving" ? "Adding…" : "Add to vault"}</button>
      </form>
      {phase === "checking" && <p role="status">The save result is unclear. Checking your vault before you try again…</p>}
      {phase === "storage-unavailable" && (
        <p className="error" role="alert">Enable browser storage, then reload to add a copy safely.</p>
      )}
      {(phase === "recheck" || phase === "check-failed") && (
        <>
          <p className="error" role="alert">
            {phase === "check-failed"
              ? "The save result is unclear and we couldn’t refresh your vault. Check again before retrying."
              : "A previous save may have gone through. Refresh your vault before adding another copy."}
          </p>
          <button type="button" className={buttonStyles({ variant: "secondary" })} onClick={() => void recheck()}>Refresh vault</button>
        </>
      )}
      {phase === "review" && review && (
        <div className="vault-recovery">
          <p role="alert">The save result is unclear. We refreshed your vault. Review the recent copies before adding another.</p>
          {review.recent.length ? (
            <ul>{review.recent.map((copy) => (
              <li key={copy.id}>{conditions[copy.condition]} · {copy.acquisition_cost_minor === null ? "Unknown cost" : money(copy.acquisition_cost_minor)}{copy.note && ` · ${copy.note}`}</li>
            ))}</ul>
          ) : <p>No copies of this printing appear on the latest vault page.</p>}
          <div className="actions">
            <Link href="/vault">Review vault</Link>
            <button type="button" className={buttonStyles({ variant: "secondary" })} onClick={acknowledgeReview}>Let me add another copy</button>
          </div>
        </div>
      )}
    </div>
  );
}
