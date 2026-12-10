"use client";

import Link from "next/link";
import { useAuth } from "@/lib/auth/provider";

export function HeaderSignInLink() {
  const { session } = useAuth();
  return session === null ? <Link href="/sign-in">Sign in</Link> : null;
}
