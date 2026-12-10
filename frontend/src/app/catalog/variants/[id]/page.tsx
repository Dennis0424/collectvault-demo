import type { Metadata } from "next";
import Link from "next/link";
import { Suspense } from "react";
import { notFound } from "next/navigation";
import { CardPlaceholder } from "@/components/catalogue/card-placeholder";
import { PriceHistory } from "@/components/catalogue/price-history";
import { ListingRateLimit } from "@/components/listings/member-listings";
import { AddCopy } from "@/components/vault/add-copy";
import { getVariant } from "@/lib/api/catalogue";
import { ApiError } from "@/lib/api/client";
import { browseServerApi } from "@/lib/api/public-server";
import { finishLabel, isCondition, isId } from "@/lib/collection-format";

export const metadata: Metadata = { title: "Printing details" };

export default async function PrintingPage({ params, searchParams }: PageProps<"/catalog/variants/[id]">) {
  const [{ id }, filters] = await Promise.all([params, searchParams]);
  if (!isId(id)) notFound();

  const condition = isCondition(filters.condition) ? filters.condition : "NM";
  const result = await getVariant(browseServerApi, id).then((variant) => ({ variant }), (error: unknown) => ({ error }));
  if ("error" in result) {
    const error = result.error instanceof ApiError ? result.error : undefined;
    if (error?.status === 404) notFound();
    const retry = `/catalog/variants/${id}?condition=${condition}`;
    return (
      <main id="main-content" className="site-width study-page" tabIndex={-1}>
        <Link href="/catalog">Back to catalogue</Link>
        <h1>Printing details</h1>
        {error?.status === 429 ? (
          <ListingRateLimit retryAt={error.retryAt} seconds={error.retryAfterSeconds} href={retry} label="Retry printing" />
        ) : (
          <>
            <p className="error" role="alert">We couldn’t load this printing.</p>
            <a href={retry}>Retry printing</a>
          </>
        )}
        {error?.requestId && <p className="request-id">Request ID {error.requestId}</p>}
      </main>
    );
  }
  const { variant } = result;

  return (
    <main id="main-content" className="site-width study-page" tabIndex={-1}>
      <Link href="/catalog" className="back-link">← Back to catalogue</Link>
      <div className="printing-detail">
        <CardPlaceholder large />
        <div className="printing-identity">
          <h1>{variant.card_name}</h1>
          <dl className="printing-facts">
            <div><dt>Set</dt><dd>{variant.set.name}</dd></div>
            <div><dt>Collector number</dt><dd>#{variant.collector_number}</dd></div>
            <div><dt>Finish</dt><dd>{finishLabel(variant.finish)}</dd></div>
            <div><dt>Language</dt><dd>English</dd></div>
            {variant.rarity && <div><dt>Rarity</dt><dd>{variant.rarity}</dd></div>}
          </dl>
          <p className="printing-marketplace">
            <a href={`/marketplace?variant_id=${variant.id}`}>Find listings for this printing</a>
          </p>
        </div>
      </div>
      <div className="printing-panels">
        <Suspense key={condition} fallback={<p role="status">Loading price history…</p>}>
          <PriceHistory id={id} condition={condition} />
        </Suspense>
        <AddCopy key={variant.id} variantId={variant.id} />
      </div>
    </main>
  );
}
