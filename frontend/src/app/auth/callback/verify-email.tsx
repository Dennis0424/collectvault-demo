"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { buttonStyles } from "@/components/ui/button";
import { authConfigured, useAuth } from "@/lib/auth/provider";

export function VerifyEmail() {
  const { client } = useAuth();
  const exchange = useRef<Promise<boolean> | null>(null);
  const [verified, setVerified] = useState<boolean>();

  useEffect(() => {
    if (!client && authConfigured) return;
    if (!exchange.current) {
      const params = new URL(window.location.href).searchParams;
      const code = params.get("code");
      window.history.replaceState(null, "", "/auth/callback");
      exchange.current = client && code && !params.has("error") && !params.has("error_code")
        ? client.auth.exchangeCodeForSession(code).then(
          ({ data, error }) => !error && Boolean(data.session?.user.email_confirmed_at),
          () => false,
        )
        : Promise.resolve(false);
    }
    let current = true;
    void exchange.current.then((result) => {
      if (current) setVerified(result);
    });
    return () => { current = false; };
  }, [client]);

  if (!authConfigured || verified === false) {
    return (
      <>
        <h1>We couldn’t sign you in from this link</h1>
        <p className="intro" role="alert">Your email may already be confirmed. Try signing in with the email and password you used to register. If sign-in asks for confirmation, open a valid confirmation link in the browser where you signed up.</p>
        <Link href="/sign-in" className={buttonStyles()}>Go to sign in</Link>
      </>
    );
  }

  if (!verified) {
    return <><h1>Verify your email</h1><p className="intro" role="status">Checking your confirmation link…</p></>;
  }

  return (
    <>
      <h1>Email verified</h1>
      <p className="intro" role="status">You can now open your CollectVault account.</p>
      <Link href="/account" className={buttonStyles()}>Continue to account</Link>
    </>
  );
}
