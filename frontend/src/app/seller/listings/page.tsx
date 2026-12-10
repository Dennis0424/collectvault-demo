import type { Metadata } from "next";
import Link from "next/link";
import { SellerInventory } from "@/components/listings/seller-inventory";

export const metadata: Metadata = { title: "Your listings" };

export default function SellerListingsPage() {
  return (
    <main id="main-content" className="site-width study-page" tabIndex={-1}>
      <h1>Your listings</h1>
      <p className="intro"><Link href="/seller/orders">Your sales</Link> lists confirmed orders for your cards and lets you mark them shipped.</p>
      <SellerInventory />
    </main>
  );
}
