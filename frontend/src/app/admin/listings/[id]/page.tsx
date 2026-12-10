import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { Moderation } from "@/components/listings/moderation";
import { isId } from "@/lib/collection-format";

export const metadata: Metadata = { title: "Listing moderation" };

export default async function ModerateListingPage({ params }: PageProps<"/admin/listings/[id]">) {
  const { id } = await params;
  if (!isId(id)) notFound();
  return (
    <main id="main-content" className="site-width study-page" tabIndex={-1}>
      <h1>Listing moderation</h1>
      <Moderation id={id.toLowerCase()} />
    </main>
  );
}
