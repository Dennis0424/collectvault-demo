"use client";

import { createClient, type Session, type SupabaseClient } from "@supabase/supabase-js";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createContext, useContext, useEffect, useState } from "react";
import { clearCheckoutState } from "@/lib/checkout/attempt";

const url = process.env.NEXT_PUBLIC_SUPABASE_URL;
const key = process.env.NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY;
export const authConfigured = Boolean(url && key);
export const privateQueries = ["private"] as const;
export const accountQueryKey = [...privateQueries, "account"] as const;

export function vaultQueryKey(id: string) {
  return [...privateQueries, "vault", id] as const;
}

let browserClient: SupabaseClient | undefined;

function createBrowserClient() {
  if (!browserClient && url && key) {
    browserClient = createClient(url, key, {
      auth: {
        flowType: "pkce",
        detectSessionInUrl: false,
        autoRefreshToken: true,
        persistSession: true,
      },
    });
  }
  return browserClient;
}

const AuthContext = createContext<{
  client: SupabaseClient | undefined;
  session: Session | null | undefined;
}>({ client: undefined, session: undefined });

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [queries] = useState(() => new QueryClient());
  const [client, setClient] = useState<SupabaseClient>();
  const [session, setSession] = useState<Session | null>();

  useEffect(() => {
    const authClient = createBrowserClient();
    if (!authClient) return;
    setClient(authClient);
    let accountId: string | undefined;

    const { data: { subscription } } = authClient.auth.onAuthStateChange((_event, nextSession) => {
      const nextId = nextSession?.user.id;
      if (nextId !== accountId) {
        queries.removeQueries({ queryKey: privateQueries });
        // Unresolved checkout requests hold a synthetic address; keep them only for their own account.
        clearCheckoutState(nextId);
        accountId = nextId;
      }
      setSession(nextSession);
    });

    return () => subscription.unsubscribe();
  }, [queries]);

  useEffect(() => {
    function hidePage() {
      document.documentElement.dataset.pageHidden = "";
    }
    function restorePage(event: PageTransitionEvent) {
      // A restored document can still contain the previous identity's private markup.
      if (event.persisted) window.location.reload();
      else delete document.documentElement.dataset.pageHidden;
    }
    window.addEventListener("pagehide", hidePage);
    window.addEventListener("pageshow", restorePage);
    return () => {
      window.removeEventListener("pagehide", hidePage);
      window.removeEventListener("pageshow", restorePage);
    };
  }, []);

  return (
    <QueryClientProvider client={queries}>
      <AuthContext.Provider value={{ client, session }}>{children}</AuthContext.Provider>
    </QueryClientProvider>
  );
}

export function useAuth() {
  return useContext(AuthContext);
}
