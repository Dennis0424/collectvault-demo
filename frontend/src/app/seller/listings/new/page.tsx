import type { Metadata } from "next";
import Link from "next/link";
import { CreateListing } from "@/components/listings/create-listing";

export const metadata: Metadata = { title: "Create a listing" };

export default function NewListingPage() {
  return (
    <main id="main-content" className="site-width study-page" tabIndex={-1}>
      <Link href="/seller/listings" className="back-link">← Your listings</Link>
      <h1>Create a listing</h1>
      <p className="intro">Start with the exact printing. You’ll add a photo of the physical card before publishing.</p>
      <CreateListing />
    </main>
  );
}
