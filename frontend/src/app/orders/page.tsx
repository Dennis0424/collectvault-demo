import type { Metadata } from "next";
import { PurchaseHistory } from "@/components/orders/purchase-history";

export const metadata: Metadata = { title: "Your orders", referrer: "same-origin" };

export default function OrdersPage() {
  return (
    <main id="main-content" className="site-width study-page" tabIndex={-1}>
      <h1>Your orders</h1>
      <PurchaseHistory />
    </main>
  );
}
