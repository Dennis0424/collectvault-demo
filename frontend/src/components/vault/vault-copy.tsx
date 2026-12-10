"use client";

import { useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState, type FormEvent } from "react";
import { CardPlaceholder } from "@/components/catalogue/card-placeholder";
import { buttonStyles } from "@/components/ui/button";
import { ApiError, type Member } from "@/lib/api/client";
import { editCopy, removeCopy, type CopyInput, type VaultItem } from "@/lib/api/vault";
import { vaultQueryKey } from "@/lib/auth/provider";
import { conditions, finishLabel, money } from "@/lib/collection-format";
import { CopyFields, readCopy } from "./copy-fields";
import { useVaultAction, VaultFailure } from "./vault-feedback";

export function VaultCopy({ member, item }: { member: Member; item: VaultItem }) {
  const queries = useQueryClient();
  const { begin, current } = useVaultAction();
  const [mode, setMode] = useState<"view" | "edit" | "remove">("view");
  const [pending, setPending] = useState(false);
  const [original, setOriginal] = useState(item);
  const [invalid, setInvalid] = useState("");
  const [error, setError] = useState<unknown>();

  async function change(update?: CopyInput) {
    if (current.current) return;
    const action = begin();
    setError(undefined);
    setPending(true);
    try {
      if (update) await editCopy(member, action.signal, item.id, update);
      else await removeCopy(member, action.signal, item.id);
      await queries.invalidateQueries({ queryKey: vaultQueryKey(member.id) });
      if (!action.signal.aborted) setMode("view");
    } catch (error) {
      if (action.signal.aborted) return;
      setError(error);
      if (!(error instanceof ApiError) || error.status === 404 || error.status >= 500) {
        await queries.invalidateQueries({ queryKey: vaultQueryKey(member.id) });
      }
    } finally {
      current.current = null;
      if (!action.signal.aborted) setPending(false);
    }
  }

  function edit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    let form;
    try {
      form = readCopy(event.currentTarget);
      setInvalid("");
    } catch (error) {
      setInvalid(error instanceof Error ? error.message : "Check the copy details.");
      return;
    }
    const patch: CopyInput = {};
    if (form.condition !== original.condition) patch.condition = form.condition;
    if (form.acquisition_cost_minor !== original.acquisition_cost_minor) patch.acquisition_cost_minor = form.acquisition_cost_minor;
    if (form.note !== original.note) patch.note = form.note;
    if (Object.keys(patch).length) void change(patch);
    else setMode("view");
  }

  function open(next: typeof mode) {
    if (next === "edit") setOriginal(item);
    setError(undefined);
    setInvalid("");
    setMode(next);
  }

  return (
    <article className="vault-copy">
      <div className="vault-copy-details">
        <CardPlaceholder />
        <div>
          <h3><Link href={`/catalog/variants/${item.variant.id}`}>{item.variant.card_name}</Link></h3>
          <p>{item.variant.set.name} · #{item.variant.collector_number} · {finishLabel(item.variant.finish)}</p>
          <p>{conditions[item.condition]} · {item.acquisition_cost_minor === null ? "Unknown cost" : money(item.acquisition_cost_minor)}</p>
          {item.note && <p className="copy-note">{item.note}</p>}
        </div>
      </div>
      {mode === "view" ? (
        <div className="actions">
          <button type="button" className={buttonStyles({ variant: "secondary" })} onClick={() => open("edit")}>Edit copy</button>
          <button type="button" className={buttonStyles({ variant: "secondary" })} onClick={() => open("remove")}>Remove copy</button>
        </div>
      ) : mode === "edit" ? (
        <form className="form copy-edit" method="post" onSubmit={edit} aria-label="Edit copy">
          <CopyFields item={original} />
          {invalid && <p className="error" role="alert">{invalid}</p>}
          {error !== undefined && <VaultFailure error={error} fallback="We couldn’t confirm the update. Review the latest copy and try again." />}
          <div className="actions">
            <button className={buttonStyles()} disabled={pending}>{pending ? "Saving…" : "Save changes"}</button>
            <button type="button" className={buttonStyles({ variant: "secondary" })} disabled={pending} onClick={() => open("view")}>Cancel</button>
          </div>
        </form>
      ) : (
        <div className="copy-edit">
          <p>Remove this physical copy from your vault?</p>
          {error !== undefined && <VaultFailure error={error} fallback="We couldn’t confirm removal. Review your copies before trying again." />}
          <div className="actions">
            <button type="button" className={buttonStyles()} disabled={pending} onClick={() => void change()}>{pending ? "Removing…" : "Confirm removal"}</button>
            <button type="button" className={buttonStyles({ variant: "secondary" })} disabled={pending} onClick={() => open("view")}>Cancel</button>
          </div>
        </div>
      )}
    </article>
  );
}
