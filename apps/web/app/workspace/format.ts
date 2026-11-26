import type { Cell } from "./contracts";

const wholeDollars = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });

function formatExactCurrency(value: string | number) {
  const parts = /^(-?)(\d+)(?:\.(\d+))?$/.exec(String(value));
  if (!parts) return null;
  const [, sign, cents, fraction] = parts;
  const rounded = BigInt(cents) + (fraction && fraction[0] >= "5" ? 1n : 0n);
  const dollars = wholeDollars.format(rounded / 100n);
  const change = (rounded % 100n).toString().padStart(2, "0");
  return sign + "$" + dollars + "." + change;
}

export function format(value: Cell | undefined, unit?: string, compact = false) {
  if (value === null || value === undefined) return "—";
  if (unit === "currency" && !compact && typeof value !== "boolean") {
    const exact = formatExactCurrency(value);
    if (exact !== null) return exact;
  }
  if (unit && typeof value !== "boolean" && Number.isFinite(Number(value))) {
    const n = Number(value);
    const options: Intl.NumberFormatOptions = compact ? { notation: "compact", maximumFractionDigits: 2 }
      : { maximumFractionDigits: 2 };
    if (unit === "currency") return new Intl.NumberFormat("en-US", { ...options, style: "currency", currency: "USD" }).format(n / 100);
    if (unit === "percent" || unit === "points") {
      return `${new Intl.NumberFormat("en-US", options).format(n)}${unit === "percent" ? "%" : " pp"}`;
    }
    return new Intl.NumberFormat("en-US", options).format(n);
  }
  return String(value);
}
