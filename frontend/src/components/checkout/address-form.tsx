"use client";

import type { ShippingAddress } from "@/lib/api/checkout";

export type AddressValues = {
  recipient_name: string; line1: string; line2: string; city: string; state: string; postal_code: string;
};
export type AddressField = keyof AddressValues;
export type AddressErrors = Partial<Record<AddressField, string>>;

export const emptyAddress: AddressValues = { recipient_name: "", line1: "", line2: "", city: "", state: "", postal_code: "" };

export const malaysianStates = [
  "Johor", "Kedah", "Kelantan", "Melaka", "Negeri Sembilan", "Pahang", "Perak", "Perlis", "Pulau Pinang", "Sabah",
  "Sarawak", "Selangor", "Terengganu", "Kuala Lumpur", "Labuan", "Putrajaya",
];

const fieldOrder: AddressField[] = ["recipient_name", "line1", "line2", "city", "state", "postal_code"];

export function addressValues(address: ShippingAddress): AddressValues {
  return { ...address, line2: address.line2 ?? "" };
}

function within(value: string, max: number) {
  return value.length >= 1 && value.length <= max;
}

export function validateAddress(values: AddressValues): { address?: ShippingAddress; errors: AddressErrors } {
  const v = Object.fromEntries(fieldOrder.map((field) => [field, values[field].trim()])) as AddressValues;
  const errors: AddressErrors = {};
  if (!within(v.recipient_name, 80)) {
    errors.recipient_name = v.recipient_name ? "Shorten the recipient name to 80 characters or fewer." : "Enter a made-up recipient name.";
  }
  if (!within(v.line1, 120)) {
    errors.line1 = v.line1 ? "Shorten address line 1 to 120 characters or fewer." : "Enter a made-up street address.";
  }
  if (v.line2.length > 120) errors.line2 = "Shorten address line 2 to 120 characters or fewer, or leave it blank.";
  if (!within(v.city, 80)) errors.city = v.city ? "Shorten the city to 80 characters or fewer." : "Enter a city or town.";
  if (!malaysianStates.includes(v.state)) errors.state = "Choose a Malaysian state or federal territory.";
  if (!/^\d{5}$/.test(v.postal_code)) errors.postal_code = "Enter a 5-digit Malaysian postcode, for example 40000.";
  if (Object.keys(errors).length) return { errors };
  const address: ShippingAddress = {
    recipient_name: v.recipient_name, line1: v.line1, city: v.city, state: v.state, postal_code: v.postal_code, country: "MY",
  };
  if (v.line2) address.line2 = v.line2;
  return { address, errors };
}

/** Map a 422 `details.fields` array to the address fields it names. */
export function serverAddressErrors(details: Record<string, unknown> | undefined) {
  const errors: AddressErrors = {};
  const fields = Array.isArray(details?.fields) ? details.fields : [];
  for (const entry of fields as { path?: unknown; message?: unknown }[]) {
    const path = Array.isArray(entry?.path) ? entry.path.map(String) : typeof entry?.path === "string" ? entry.path.split(".") : [];
    const field = fieldOrder.find((name) => path.at(-1) === name);
    if (field && path.includes("shipping_address")) {
      errors[field] = typeof entry.message === "string" && entry.message ? `Check this field: ${entry.message}` : "Check this field.";
    }
  }
  return errors;
}

export function firstInvalid(errors: AddressErrors) {
  return fieldOrder.find((field) => errors[field]);
}

export function fieldId(field: AddressField) {
  return `address-${field.replace("_", "-")}`;
}

function Field({ field, label, hint, optional, values, errors, onChange, inputMode }: {
  field: AddressField; label: string; hint?: string; optional?: boolean; values: AddressValues; errors: AddressErrors;
  onChange: (field: AddressField, value: string) => void; inputMode?: "numeric";
}) {
  const id = fieldId(field);
  const error = errors[field];
  const describedBy = [hint && `${id}-hint`, error && `${id}-error`].filter(Boolean).join(" ") || undefined;
  return (
    <div className="field">
      <label htmlFor={id}>{label}{optional && <span className="field-optional"> (optional)</span>}</label>
      <input id={id} name={field} value={values[field]} autoComplete="off" inputMode={inputMode}
        aria-invalid={error ? true : undefined} aria-required={optional ? undefined : true} aria-describedby={describedBy}
        onChange={(event) => onChange(field, event.target.value)} />
      {hint && <small id={`${id}-hint`}>{hint}</small>}
      {error && <p id={`${id}-error`} className="field-error">{error}</p>}
    </div>
  );
}

export function AddressForm({ values, errors, onChange }: {
  values: AddressValues; errors: AddressErrors; onChange: (field: AddressField, value: string) => void;
}) {
  const shared = { values, errors, onChange };
  const stateId = fieldId("state");
  return (
    <>
      <Field field="recipient_name" label="Recipient name" hint="A made-up name, for example Demo Buyer." {...shared} />
      <Field field="line1" label="Address line 1" hint="A made-up street address." {...shared} />
      <Field field="line2" label="Address line 2" optional {...shared} />
      <Field field="city" label="City or town" {...shared} />
      <div className="field">
        <label htmlFor={stateId}>State or federal territory</label>
        <select id={stateId} name="state" value={values.state} aria-required
          aria-invalid={errors.state ? true : undefined} aria-describedby={errors.state ? `${stateId}-error` : undefined}
          onChange={(event) => onChange("state", event.target.value)}>
          <option value="">Choose a state</option>
          {malaysianStates.map((state) => <option key={state} value={state}>{state}</option>)}
        </select>
        {errors.state && <p id={`${stateId}-error`} className="field-error">{errors.state}</p>}
      </div>
      <Field field="postal_code" label="Postcode" hint="Five digits." inputMode="numeric" {...shared} />
      <p className="checkout-country"><strong>Country</strong> Malaysia (MY). This demo delivers only within Malaysia.</p>
    </>
  );
}
