import type { Metadata } from "next";
import Link from "next/link";
import "@fontsource-variable/geist/wght.css";
import "./globals.css";
import { HeaderSignInLink } from "@/components/auth/header-sign-in-link";
import { AuthProvider } from "@/lib/auth/provider";
import { buyingPausedMessage, checkoutPaused } from "@/lib/demo-launch";

export const metadata: Metadata = {
  title: { default: "CollectVault", template: "%s · CollectVault" },
  description: "Your private account for your trading card collection.",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body>
        <a className="skip-link" href="#main-content">Skip to content</a>
        <AuthProvider>
          <header className="site-header">
            <div className="site-width header-inner">
              <Link href="/" className="brand" aria-label="CollectVault home">
                <span className="brand-mark" aria-hidden="true" />
                CollectVault
              </Link>
              <nav aria-label="Main">
                <Link href="/catalog">Catalogue</Link>
                <a href="/marketplace">Marketplace</a>
                <Link href="/vault">Vault</Link>
                <Link href="/orders">Orders</Link>
                <Link href="/seller/listings">Sell</Link>
                <Link href="/seller/orders">Sales</Link>
                <Link href="/account">Account</Link>
                <HeaderSignInLink />
              </nav>
            </div>
            <div className="sandbox-note">
              <p className="site-width">
                <strong>Sandbox demo</strong> · {checkoutPaused ? buyingPausedMessage : "Checkout uses test payments. Use made-up delivery details."}
              </p>
            </div>
          </header>
          {children}
        </AuthProvider>
      </body>
    </html>
  );
}
