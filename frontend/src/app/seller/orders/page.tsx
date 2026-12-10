import type { Metadata } from "next";
import Link from "next/link";
import { SalesList } from "@/components/orders/sales";

export const metadata: Metadata = { title: "Your sales", referrer: "same-origin" };

export default function SellerOrdersPage() {
  return (
    <main id="main-content" className="site-width study-page" tabIndex={-1}>
      <Link href="/seller/listings" className="back-link">← Your listings</Link>
      <h1>Your sales</h1>
      <SalesList />
    </main>
  );
}
