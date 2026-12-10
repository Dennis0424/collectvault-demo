import type { Metadata } from "next";
import { VerifyEmail } from "./verify-email";

export const metadata: Metadata = { title: "Verify your email" };

export default function AuthCallbackPage() {
  return <main id="main-content" className="content-width" tabIndex={-1}><VerifyEmail /></main>;
}
