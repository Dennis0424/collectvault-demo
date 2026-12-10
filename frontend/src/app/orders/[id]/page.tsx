import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { OrderStatusPage } from "@/components/checkout/order-status";
import { isId } from "@/lib/collection-format";

export const metadata: Metadata = { title: "Your order", referrer: "same-origin" };

export default async function OrderPage({ params }: PageProps<"/orders/[id]">) {
  const { id } = await params;
  if (!isId(id)) notFound();
  return (
    <main id="main-content" className="site-width study-page" tabIndex={-1}>
      <a href="/orders" className="back-link">← Your orders</a>
      <h1>Your order</h1>
      <OrderStatusPage orderId={id.toLowerCase()} />
    </main>
  );
}
