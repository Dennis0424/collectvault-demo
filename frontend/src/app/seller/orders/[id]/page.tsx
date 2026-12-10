import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { SaleDetail } from "@/components/orders/sale-detail";
import { isId } from "@/lib/collection-format";

export const metadata: Metadata = { title: "Your sale", referrer: "same-origin" };

export default async function SellerOrderPage({ params }: PageProps<"/seller/orders/[id]">) {
  const { id } = await params;
  if (!isId(id)) notFound();
  return (
    <main id="main-content" className="site-width study-page" tabIndex={-1}>
      <Link href="/seller/orders" className="back-link">← Your sales</Link>
      <h1>Your sale</h1>
      <SaleDetail orderId={id.toLowerCase()} />
    </main>
  );
}
