import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { SellerEditor } from "@/components/listings/seller-editor";
import { isId } from "@/lib/collection-format";

export const metadata: Metadata = { title: "Manage listing" };

export default async function SellerListingPage({ params }: PageProps<"/seller/listings/[id]">) {
  const { id } = await params;
  if (!isId(id)) notFound();
  return (
    <main id="main-content" className="site-width study-page" tabIndex={-1}>
      <Link href="/seller/listings" className="back-link">← Your listings</Link>
      <h1>Manage listing</h1>
      <SellerEditor id={id.toLowerCase()} />
    </main>
  );
}
