import { useId } from "react";
import type { VaultItem } from "@/lib/api/vault";
import { conditionCodes, conditions, isCondition } from "@/lib/collection-format";

export function readCopy(form: HTMLFormElement) {
  const data = new FormData(form);
  const condition = data.get("condition");
  const note = String(data.get("note") ?? "").trim();
  const cost = String(data.get("cost") ?? "").trim();
  if (!isCondition(condition)) throw new Error("Choose a condition.");

  let acquisition_cost_minor = null;
  if (cost) {
    if (!/^\d{1,7}(?:\.\d{1,2})?$/.test(cost)) {
      throw new Error("Enter an MYR cost with up to two decimal places, or leave it blank.");
    }
    const [ringgit, sen = ""] = cost.split(".");
    acquisition_cost_minor = Number(ringgit) * 100 + Number(sen.padEnd(2, "0"));
    if (acquisition_cost_minor > 100_000_000) throw new Error("Cost cannot exceed RM 1,000,000.");
  }
  return { condition, acquisition_cost_minor, note: note || null };
}

export function CopyFields({ item }: { item?: VaultItem }) {
  const id = useId();
  return (
    <>
      <div className="field">
        <label htmlFor={`${id}-condition`}>Copy condition</label>
        <select id={`${id}-condition`} name="condition" defaultValue={item?.condition ?? "NM"}>
          {conditionCodes.map((code) => <option key={code} value={code}>{conditions[code]} ({code})</option>)}
        </select>
      </div>
      <div className="field">
        <label htmlFor={`${id}-cost`}>Acquisition cost (MYR)</label>
        <input id={`${id}-cost`} name="cost" inputMode="decimal" maxLength={10} aria-describedby={`${id}-cost-hint`}
          defaultValue={item?.acquisition_cost_minor == null ? "" : (item.acquisition_cost_minor / 100).toFixed(2)} />
        <small id={`${id}-cost-hint`}>Leave blank if unknown. Enter 0 for a free copy.</small>
      </div>
      <div className="field">
        <label htmlFor={`${id}-note`}>Private note <span className="field-optional">(optional)</span></label>
        <textarea id={`${id}-note`} name="note" rows={2} maxLength={500} defaultValue={item?.note ?? ""} />
      </div>
    </>
  );
}
