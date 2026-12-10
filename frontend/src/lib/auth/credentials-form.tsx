"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { buttonStyles } from "@/components/ui/button";
import { invitationMessage, signupClosed } from "@/lib/demo-launch";
import { authConfigured, useAuth } from "./provider";

const authUrl = process.env.NEXT_PUBLIC_SUPABASE_URL;
const loopbackHosts = ["127.0.0.1", "localhost", "[::1]"];

function authErrorMessage(code?: string) {
  switch (code) {
    case "email_not_confirmed":
      return "Verify your email before signing in. Open the confirmation link in your inbox.";
    case "invalid_credentials":
      return "That email and password did not match. Check them and try again.";
    case "weak_password":
      return "Choose a stronger password and try again.";
    case "over_email_send_rate_limit":
    case "over_request_rate_limit":
      return "Too many attempts. Wait a while and try again.";
    default:
      return "CollectVault couldn’t complete that request. Try again in a moment.";
  }
}

export function CredentialsForm({ mode, destination = "/account" }: { mode: "sign-in" | "sign-up"; destination?: string }) {
  const router = useRouter();
  const { client } = useAuth();
  const [pending, setPending] = useState(false);
  const [submittedEmail, setSubmittedEmail] = useState<string>();
  const [error, setError] = useState<string>();
  const [signupDisabledByAuth, setSignupDisabledByAuth] = useState(false);
  const signingUp = mode === "sign-up";

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!client || pending) return;
    const form = new FormData(event.currentTarget);
    const email = String(form.get("email")).trim();
    const password = String(form.get("password"));
    setPending(true);
    setError(undefined);

    try {
      if (signingUp) {
        const result = await client.auth.signUp({
          email,
          password,
          options: { emailRedirectTo: new URL("/auth/callback", window.location.origin).href },
        });
        if (result.error) {
          if (result.error.code === "signup_disabled") setSignupDisabledByAuth(true);
          else setError(authErrorMessage(result.error.code));
          return;
        }
        if (!result.data.session) {
          setSubmittedEmail(email);
          return;
        }
      } else {
        const result = await client.auth.signInWithPassword({ email, password });
        if (result.error) {
          setError(authErrorMessage(result.error.code));
          return;
        }
      }
      router.replace(destination);
    } catch {
      setError(authErrorMessage());
    } finally {
      setPending(false);
    }
  }

  if (signingUp && (signupClosed || signupDisabledByAuth)) {
    return (
      <>
        <h1>Accounts by invitation</h1>
        <p className="intro" role={signupDisabledByAuth ? "alert" : undefined}>{invitationMessage}</p>
        <div className="actions">
          <Link href="/marketplace" className={buttonStyles()}>Browse marketplace</Link>
          <Link href="/sign-in" className={buttonStyles({ variant: "secondary" })}>Sign in</Link>
        </div>
      </>
    );
  }

  if (submittedEmail) {
    const localInbox = authUrl && loopbackHosts.includes(new URL(authUrl).hostname)
      && loopbackHosts.includes(window.location.hostname);
    return (
      <>
        <h1>Check your inbox</h1>
        <div className="intro">
          <p role="status">Look for the confirmation email for <strong>{submittedEmail}</strong> and open its link in this browser.</p>
          {localInbox && <p>Confirmation emails for this local demo appear in the local inbox. <a href="http://127.0.0.1:54324" target="_blank" rel="noopener noreferrer">Open local inbox</a> (opens in a new tab).</p>}
        </div>
        <Link href="/sign-in" className={buttonStyles({ variant: "secondary" })}>Go to sign in</Link>
      </>
    );
  }

  return (
    <>
      <h1>{signingUp ? "Create your account" : "Sign in"}</h1>
      <p className="intro">{signingUp ? "Verify your email to open your private account." : "Use the email and password for your CollectVault account."}</p>
      {!authConfigured && <p className="error" role="alert">Account access is unavailable right now.</p>}
      <form method="post" onSubmit={submit} className="form">
        <div className="field">
          <label htmlFor="email">Email address</label>
          <input id="email" name="email" type="email" autoComplete="email" required />
        </div>
        <div className="field">
          <label htmlFor="password">Password</label>
          <input id="password" name="password" type="password" autoComplete={signingUp ? "new-password" : "current-password"} minLength={signingUp ? 8 : undefined} aria-describedby={signingUp ? "password-hint" : undefined} required />
          {signingUp && <small id="password-hint">Use at least 8 characters.</small>}
        </div>
        {error && <p className="error" role="alert">{error}</p>}
        <button className={buttonStyles()} disabled={!client || pending}>
          {pending ? "Please wait…" : signingUp ? "Create account" : "Sign in"}
        </button>
      </form>
      {signupClosed && !signingUp ? (
        <div className="form-footer">
          <p>{invitationMessage}</p>
          <Link href="/marketplace">Browse marketplace</Link>
        </div>
      ) : (
        <p className="form-footer">
          {signingUp ? <>Already have an account? <Link href="/sign-in">Sign in</Link></> : <>New to CollectVault? <Link href="/sign-up">Create an account</Link></>}
        </p>
      )}
    </>
  );
}
