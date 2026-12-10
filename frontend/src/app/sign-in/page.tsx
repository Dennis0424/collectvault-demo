import type { Metadata } from "next";
import { isId } from "@/lib/collection-format";
import { CredentialsForm } from "@/lib/auth/credentials-form";

export const metadata: Metadata = { title: "Sign in" };

export default async function SignInPage({ searchParams }: PageProps<"/sign-in">) {
  const { next } = await searchParams;
  const printing = typeof next === "string" && /^\/catalog\/variants\/([^/]+)$/.exec(next);
  const managed = typeof next === "string" && /^\/(seller|admin)\/listings(?:\/([^/]+))?$/.exec(next);
  const listingDestination = managed && (!managed[2] || isId(managed[2]) || (managed[1] === "seller" && managed[2] === "new"))
    ? next as string : undefined;
  const purchase = typeof next === "string" && /^\/(listings|checkout|orders|seller\/orders)\/([^/]+)$/.exec(next);
  const purchaseDestination = purchase && isId(purchase[2]) ? `/${purchase[1]}/${purchase[2].toLowerCase()}` : undefined;
  const fixed = ["/vault", "/orders", "/seller/orders"].find((path) => path === next);
  const destination = printing && isId(printing[1]) ? `/catalog/variants/${printing[1]}`
    : fixed ?? listingDestination ?? purchaseDestination;
  return <main id="main-content" className="content-width" tabIndex={-1}><CredentialsForm mode="sign-in" destination={destination} /></main>;
}
