import Form from "next/form";
import Link from "next/link";
import { ListingRateLimit } from "@/components/listings/member-listings";
import { buttonStyles } from "@/components/ui/button";
import { getPriceSeries, type Condition } from "@/lib/api/catalogue";
import { ApiError } from "@/lib/api/client";
import { browseServerApi } from "@/lib/api/public-server";
import { conditionCodes, conditions, money, observationDate } from "@/lib/collection-format";

export async function PriceHistory({ id, condition }: { id: string; condition: Condition }) {
  const href = `/catalog/variants/${id}`;
  const result = await getPriceSeries(browseServerApi, id, condition).then(
    (series) => ({ series }),
    (error: unknown) => ({ error }),
  );
  const points = "series" in result ? result.series?.points : undefined;
  const error = "error" in result && result.error instanceof ApiError ? result.error : undefined;
  const retry = `${href}?condition=${condition}`;
  const max = Math.max(1, ...(points?.map(({ amount_minor }) => amount_minor) ?? []));

  return (
    <section className="study-panel" aria-labelledby="price-heading">
      <div className="section-intro">
        <h2 id="price-heading">Demo price history</h2>
        <p>Illustrative observations in MYR over the past 90 days.</p>
      </div>
      <Form action={href} className="condition-filter" key={condition} prefetch={false}>
        <div className="field">
          <label htmlFor="price-condition">Price condition</label>
          <select id="price-condition" name="condition" defaultValue={condition}>
            {conditionCodes.map((code) => <option key={code} value={code}>{conditions[code]} ({code})</option>)}
          </select>
        </div>
        <button className={buttonStyles({ variant: "secondary" })}>Show prices</button>
      </Form>
      {!points ? (
        <>
          {error?.status === 429 ? (
            <ListingRateLimit retryAt={error.retryAt} seconds={error.retryAfterSeconds} href={retry} label="Retry prices" />
          ) : (
            <>
              <p className="error" role="alert">We couldn’t load the price history.</p>
              <a href={retry}>Retry prices</a>
            </>
          )}
          {error?.requestId && <p className="request-id">Request ID {error.requestId}</p>}
        </>
      ) : !points.length ? (
        <p>No demo observations for {conditions[condition]} in this period.</p>
      ) : (
        <figure className="price-chart" aria-labelledby="chart-caption">
          <figcaption id="chart-caption">
            {conditions[condition]} · {points.length} {points.length === 1 ? "observation" : "observations"} · {observationDate(points[0].observed_on)}
            {points.length > 1 && ` to ${observationDate(points[points.length - 1].observed_on)}`} (UTC)
          </figcaption>
          <div className="price-plot" aria-hidden="true">
            <div className="plot-scale"><span>{money(max)}</span><span>{money(0)}</span></div>
            <div className="plot-series">
              <div className="plot-bars" style={{ gridTemplateColumns: `repeat(${points.length}, minmax(0, 1fr))` }}>
                {points.map((point) => (
                  <span key={point.observed_on} style={{ height: `${(point.amount_minor / max) * 100}%` }} title={`${observationDate(point.observed_on)}: ${money(point.amount_minor)}`} />
                ))}
              </div>
              <div className="plot-dates">
                <span>{observationDate(points[0].observed_on)}</span>
                {points.length > 1 && <span>{observationDate(points[points.length - 1].observed_on)}</span>}
              </div>
            </div>
          </div>
          <table className="price-table">
            <caption>Dated observations for {conditions[condition]}</caption>
            <thead><tr><th scope="col">Date (UTC)</th><th scope="col">MYR</th><th scope="col">Source</th></tr></thead>
            <tbody>{points.map((point) => (
              <tr key={point.observed_on}>
                <td><time dateTime={point.observed_on}>{observationDate(point.observed_on)}</time></td>
                <td>{money(point.amount_minor)}</td>
                <td>Demo seed</td>
              </tr>
            ))}</tbody>
          </table>
        </figure>
      )}
      <p className="price-help">Vault estimates use eligible observations from the last 30 days. <Link href="/vault">View vault</Link>.</p>
    </section>
  );
}
