import type { Metadata } from "next";
import { Moderation } from "@/components/listings/moderation";

export const metadata: Metadata = { title: "Listing moderation" };

export default function ModerationPage() {
  return (
    <main id="main-content" className="site-width study-page" tabIndex={-1}>
      <h1>Listing moderation</h1>
      <Moderation />
    </main>
  );
}
