import type { Metadata } from "next";
import { CredentialsForm } from "@/lib/auth/credentials-form";
import { signupClosed } from "@/lib/demo-launch";

export const metadata: Metadata = { title: signupClosed ? "Accounts by invitation" : "Create your account" };

export default function SignUpPage() {
  return <main id="main-content" className="content-width" tabIndex={-1}><CredentialsForm mode="sign-up" /></main>;
}
