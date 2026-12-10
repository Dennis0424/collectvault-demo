import Link from "next/link";

export default function MissingPrinting() {
  return (
    <main id="main-content" className="site-width study-page" tabIndex={-1}>
      <h1>Printing unavailable</h1>
      <p className="intro">This printing could not be found in the catalogue.</p>
      <Link href="/catalog">Browse catalogue</Link>
    </main>
  );
}
