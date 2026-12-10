import type { Metadata } from "next";
import { AccountView } from "./account-view";

export const metadata: Metadata = { title: "Account" };

export default function AccountPage() {
  return <main id="main-content" className="content-width" tabIndex={-1}><AccountView /></main>;
}
