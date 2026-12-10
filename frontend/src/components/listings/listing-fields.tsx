import { useId } from "react";
import { conditionCodes, conditions, isCondition } from "@/lib/collection-format";
import type { ListingCreate, ManagedListing } from "@/lib/api/listings";

export function readListingFields(form: HTMLFormElement, current?: ManagedListing): Omit<ListingCreate, "variant_id"> {
  const data = new FormData(form);
  const condition = data.get("condition") ?? current?.condition;
  const price = String(data.get("price") ?? "").trim();
  const description = String(data.get("description") ?? "").trim();
  if (!isCondition(condition)) throw new Error("Choose a condition.");
  if (!/^\d{1,7}(?:\.\d{1,2})?$/.test(price)) throw new Error("Enter a price in MYR with up to two decimal places.");
  const [ringgit, sen = ""] = price.split(".");
  const price_minor = Number(ringgit) * 100 + Number(sen.padEnd(2, "0"));
  if (price_minor < 200 || price_minor > 100_000_000) throw new Error("Enter a price from RM 2 to RM 1,000,000.");
  if (Array.from(description).length > 1000) throw new Error("Use 1,000 characters or fewer for the description.");
  return { condition, price_minor, description: description || null };
}

export function ListingFields({ listing, conditionEditable = true }: { listing?: ManagedListing; conditionEditable?: boolean }) {
  const id = useId();
  return (
    <>
      <div className="field">
        <label htmlFor={`${id}-condition`}>Condition</label>
        <select id={`${id}-condition`} name="condition" defaultValue={listing?.condition ?? "NM"} disabled={!conditionEditable}>
          {conditionCodes.map((code) => <option key={code} value={code}>{conditions[code]}</option>)}
        </select>
      </div>
      <div className="field">
        <label htmlFor={`${id}-price`}>Price (MYR)</label>
        <input id={`${id}-price`} name="price" inputMode="decimal" required maxLength={10}
          defaultValue={listing ? (listing.price_minor / 100).toFixed(2) : ""} />
      </div>
      <div className="field">
        <label htmlFor={`${id}-description`}>Description <span className="field-optional">(optional)</span></label>
        <textarea id={`${id}-description`} name="description" rows={3} maxLength={2000} defaultValue={listing?.description ?? ""} />
      </div>
    </>
  );
}
