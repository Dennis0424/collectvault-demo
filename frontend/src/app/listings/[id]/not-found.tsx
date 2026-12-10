export default function ListingUnavailable() {
  return (
    <main id="main-content" className="site-width study-page" tabIndex={-1}>
      <h1>Listing unavailable</h1>
      <p className="intro">This listing is no longer public or the link is invalid.</p>
      <a href="/marketplace">Browse marketplace</a>
    </main>
  );
}
