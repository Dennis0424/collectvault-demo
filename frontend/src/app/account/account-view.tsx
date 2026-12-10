"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { buttonStyles } from "@/components/ui/button";
import { AccountError, accountApiConfigured, getAccount } from "@/lib/api/account";
import { accountQueryKey, authConfigured, privateQueries, useAuth } from "@/lib/auth/provider";
import { DisplayNameForm } from "./display-name-form";

export function AccountView() {
  const router = useRouter();
  const { client, session } = useAuth();
  const queries = useQueryClient();
  const [signingOut, setSigningOut] = useState(false);
  const [signOutError, setSignOutError] = useState(false);
  const account = useQuery({
    queryKey: [...accountQueryKey, session?.user.id],
    enabled: Boolean(client && session && !signingOut && accountApiConfigured),
    queryFn: ({ signal }) => getAccount(client!, session!, signal),
    retry: false,
    staleTime: 0,
    gcTime: 0,
  });

  async function signOut() {
    if (!client || signingOut) return;
    setSigningOut(true);
    setSignOutError(false);
    queries.removeQueries({ queryKey: privateQueries });

    try {
      const { error } = await client.auth.signOut({ scope: "local" });
      if (!error) {
        router.replace("/sign-in");
        return;
      }
    } catch {
      // Keep the session available for a sign-out retry.
    }
    setSignOutError(true);
    setSigningOut(false);
  }

  if (!authConfigured || !accountApiConfigured) {
    return <><h1>Account</h1><p className="error" role="alert">Account access is unavailable. Check the local configuration.</p></>;
  }

  if (signingOut || session === undefined) {
    return <><h1>Account</h1><p className="intro" role="status">{signingOut ? "Signing out…" : "Checking your session…"}</p></>;
  }

  if (!session) {
    return (
      <>
        <h1>Sign in to view your account</h1>
        <p className="intro">Your CollectVault account is private.</p>
        <Link href="/sign-in" className={buttonStyles()}>Sign in</Link>
      </>
    );
  }

  const failure = account.error instanceof AccountError ? account.error : undefined;
  const signInAgain = failure?.status === 401 || failure?.code === "EMAIL_UNVERIFIED";
  const denied = failure?.status === 403;
  const message = failure?.code === "EMAIL_UNVERIFIED"
    ? "Verify your email before opening your account."
    : failure?.code === "ACCOUNT_DISABLED"
    ? "This account is disabled. Contact support if you need help."
    : failure?.status === 401
    ? "Your session has ended. Sign in again to view your account."
    : denied
    ? "This session can’t open your account. Contact support if you need help."
    : failure?.status === 429
    ? "Too many requests. Wait a while, then try again."
    : "We couldn’t load your account. Try again in a moment.";

  return (
    <>
      <h1>Account</h1>
      {account.isError ? (
        <>
          <p className="error" role="alert">{message}</p>
          {failure?.requestId && <p className="request-id">Request ID {failure.requestId}</p>}
        </>
      ) : account.data ? (
        <section aria-label="Account details" data-private-account>
          <dl className="account-data">
            <div><dt>Display name</dt><dd>{account.data.display_name}</dd></div>
            <div><dt>Account ID</dt><dd data-testid="account-id">{account.data.id}</dd></div>
            <div><dt>Role</dt><dd>{account.data.is_moderator ? "Moderator" : "Member"}</dd></div>
          </dl>
          {client && <DisplayNameForm key={session.user.id} client={client} session={session} account={account.data} />}
        </section>
      ) : (
        <p className="intro" role="status">Loading your account…</p>
      )}
      <div className="actions">
        {account.isSuccess && <Link href="/vault" className={buttonStyles()}>Open vault</Link>}
        {account.isSuccess && <Link href="/orders" className={buttonStyles({ variant: "secondary" })}>Your orders</Link>}
        {account.isSuccess && <Link href="/seller/listings" className={buttonStyles({ variant: "secondary" })}>Manage listings</Link>}
        {account.isSuccess && <Link href="/seller/orders" className={buttonStyles({ variant: "secondary" })}>Your sales</Link>}
        {account.isSuccess && account.data.is_moderator && (
          <Link href="/admin/listings" className={buttonStyles({ variant: "secondary" })}>Moderate listings</Link>
        )}
        <Link href="/catalog" className={buttonStyles({ variant: "secondary" })}>Browse catalogue</Link>
        {signInAgain && <Link href="/sign-in" className={buttonStyles()}>Sign in again</Link>}
        {account.isError && !signInAgain && !denied && (
          <button type="button" className={buttonStyles()} disabled={account.isFetching} onClick={() => void account.refetch()}>Try again</button>
        )}
        <button type="button" className={buttonStyles({ variant: "secondary" })} onClick={signOut}>Sign out</button>
      </div>
      {signOutError && <p className="error" role="alert">We couldn’t sign you out. Try again.</p>}
    </>
  );
}
