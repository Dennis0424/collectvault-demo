import type { Metadata } from "next";
import { Vault } from "@/components/vault/vault";

export const metadata: Metadata = { title: "My vault" };

export default function VaultPage() {
  return (
    <main id="main-content" className="site-width study-page" tabIndex={-1}>
      <h1>My vault</h1>
      <Vault />
    </main>
  );
}
