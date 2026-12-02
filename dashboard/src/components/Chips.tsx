// Small labelled chips. Each one prints its meaning as text; color is secondary.
import { Link } from "react-router";
import { useData, variantColor } from "../data/index.ts";
import { cx } from "../lib/cx.ts";
import { ROLE_DESCRIPTION, ROLE_LABEL, TIER_LABEL, variantCode } from "../lib/labels.ts";
import { libraryHref } from "../lib/urlState.ts";
import { fmtDate } from "../lib/format.ts";
import type { DatasetRole, Tier } from "../types.ts";
import { IconChip } from "./icons.tsx";

function ChipShell({ href, title, className, children }: { href?: string; title?: string; className?: string; children: React.ReactNode }) {
  if (href) return <Link to={href} className={cx("chip", className)} title={title}>{children}</Link>;
  return <span className={cx("chip", className)} title={title}>{children}</span>;
}

// ---------------------------------------------------------------- variant
export interface VariantChipProps {
  variant: string;
  /** "label" = code + label (default), "code" = code only (tooltip has the label) */
  display?: "label" | "code";
  /** link target; defaults to none. Use variantHref(key) or libraryHref({variant:[key]}). */
  href?: string;
  className?: string;
}

export function VariantChip({ variant, display = "label", href, className }: VariantChipProps) {
  const kb = useData();
  const v = kb.variantByKey.get(variant);
  const label = v?.label ?? variant;
  const title = v ? `${variantCode(variant)} ${v.label}${v.definition ? `: ${v.definition}` : ""}` : variant;
  return (
    <ChipShell href={href} title={title} className={className}>
      <span aria-hidden="true" className="inline-block h-2 w-2 shrink-0 rounded-[2px]" style={{ background: variantColor(kb, variant) }} />
      <span className="tnum font-medium text-ink">{variantCode(variant)}</span>
      {display === "label" ? <span className="chip-text">{label}</span> : <span className="sr-only">{label}</span>}
    </ChipShell>
  );
}

// ---------------------------------------------------------------- venue
export interface VenueChipProps {
  venueKey: string;
  /** fallback label when the key is not in meta.venues */
  label?: string;
  tier?: Tier | null;
  /** link to the filtered library (default true) */
  link?: boolean;
  className?: string;
}

export function VenueChip({ venueKey, label, tier, link = true, className }: VenueChipProps) {
  const kb = useData();
  const v = kb.venueByKey.get(venueKey);
  const name = v?.label ?? label ?? venueKey;
  const extra = tier && tier !== "main" && tier !== "journal" && tier !== "workshop" ? TIER_LABEL[tier] : null;
  const title = v ? `${name}: ${v.family === "nlp" ? "NLP" : "ML"} ${v.kind}${extra ? `, ${extra}` : ""}` : name;
  return (
    <ChipShell href={link ? libraryHref({ venue: [venueKey] }) : undefined} title={title} className={className}>
      <span className="chip-text font-medium text-ink">{name}</span>
      {extra ? <span className="text-ink-3">{extra}</span> : null}
    </ChipShell>
  );
}

// ---------------------------------------------------------------- dataset role
const ROLE_STYLE: Record<DatasetRole, string> = {
  new: "border-[color:var(--accent)] bg-accent-soft",
  existing: "",
  curated: "border-dashed border-[color:var(--accent)]",
  unknown: "border-dotted",
};

function RoleGlyph({ role }: { role: DatasetRole }) {
  // new = filled star point, existing = solid dot, curated = half-filled diamond, unknown = hollow ring
  return (
    <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true" className="shrink-0">
      {role === "new" ? <path d="M5 .8 6.2 3.8 9.2 5 6.2 6.2 5 9.2 3.8 6.2.8 5 3.8 3.8z" fill="var(--accent)" /> : null}
      {role === "existing" ? <circle cx="5" cy="5" r="3" fill="var(--ink-3)" /> : null}
      {role === "curated" ? <><path d="M5 1.2 8.8 5 5 8.8 1.2 5z" fill="none" stroke="var(--accent)" strokeWidth="1.2" /><path d="M5 1.2 8.8 5 5 8.8z" fill="var(--accent)" /></> : null}
      {role === "unknown" ? <circle cx="5" cy="5" r="3" fill="none" stroke="var(--ink-3)" strokeWidth="1.2" /> : null}
    </svg>
  );
}

export interface DatasetRoleChipProps {
  role: DatasetRole;
  /** dataset name; without it the chip shows only the role */
  name?: string;
  href?: string;
  className?: string;
}

export function DatasetRoleChip({ role, name, href, className }: DatasetRoleChipProps) {
  const roleText = ROLE_LABEL[role] ?? role;
  return (
    <ChipShell href={href} title={`${name ? `${name}: ` : ""}${ROLE_DESCRIPTION[role] ?? role}`} className={cx(ROLE_STYLE[role], className)}>
      <RoleGlyph role={role} />
      {name ? <span className="chip-text font-medium text-ink">{name}</span> : null}
      <span className={name ? "text-ink-3" : "text-ink-2"}>{name ? roleText.toLowerCase() : roleText}</span>
    </ChipShell>
  );
}

// ---------------------------------------------------------------- AI provenance
export interface AIProvenanceProps {
  model: string;
  date?: string | null;
  /** e.g. "full text" / "abstract only" */
  detail?: string | null;
  className?: string;
}

/** "AI-generated · model · date" label for any LLM-written field. */
export function AIProvenance({ model, date, detail, className }: AIProvenanceProps) {
  const parts = ["AI-generated", model, date ? fmtDate(date) : null, detail ?? null].filter(Boolean);
  return (
    <span
      className={cx("inline-flex items-center gap-1 whitespace-nowrap rounded border border-line bg-subtle px-1.5 py-0.5 text-2xs text-ink-2", className)}
      title={`Written by the language model ${model}${date ? ` on ${fmtDate(date)}` : ""}. It may contain mistakes; check the source paper.`}
    >
      <IconChip size={12} />
      <span>{parts.join(" · ")}</span>
    </span>
  );
}
