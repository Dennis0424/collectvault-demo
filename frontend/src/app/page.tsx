import Link from "next/link";
import { buttonStyles } from "@/components/ui/button";
import { invitationMessage, signupClosed } from "@/lib/demo-launch";

export default function HomePage() {
  return (
    <main id="main-content" className="site-width landing" tabIndex={-1}>
      <div className="landing-copy">
        <h1>A home for your trading cards.</h1>
        <p>Find an exact printing, explore demo price history, and track your copies in a private vault.</p>
        {signupClosed && <p>{invitationMessage}</p>}
        <div className="actions">
          <Link href="/catalog" className={buttonStyles()}>Browse catalogue</Link>
          {signupClosed
            ? <Link href="/marketplace" className={buttonStyles({ variant: "secondary" })}>Browse marketplace</Link>
            : <Link href="/sign-up" className={buttonStyles({ variant: "secondary" })}>Create account</Link>}
        </div>
      </div>
      <div className="landing-art" aria-hidden="true">
        <div className="art-card art-back" />
        <div className="art-card art-front"><span className="brand-mark" /></div>
      </div>
    </main>
  );
}
