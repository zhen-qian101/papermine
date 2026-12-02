// Left facet rail: one group per facet, values with counts that ignore the
// facet's own selection. Broad facets first (relevance, variant, venue, year).
import { useState } from "react";
import { useData, variantColor } from "../../data/index.ts";
import { cx } from "../../lib/cx.ts";
import { fmtInt } from "../../lib/format.ts";
import { facetValues, FACETS, type FacetDef, type FacetKey, type Filters } from "./facets.ts";

export interface FacetRailProps {
  filters: Filters;
  counts: Record<FacetKey, Map<string, number>>;
  onToggle: (key: FacetKey, value: string) => void;
  onClearFacet: (key: FacetKey) => void;
}

export function FacetRail({ filters, counts, onToggle, onClearFacet }: FacetRailProps) {
  const kb = useData();
  // a search that matches nothing leaves every facet empty: say so instead of a blank column
  const empty = FACETS.every((def) => facetValues(kb, def, counts[def.key], filters[def.key]).length === 0);
  if (empty) return <p className="pt-2 text-xs text-ink-3">No filters to show: the search matches no paper.</p>;
  return (
    <div className="flex flex-col gap-1" role="group" aria-label="Filters">
      {FACETS.map((def) => (
        <FacetGroup key={def.key} def={def} selected={filters[def.key]} counts={counts[def.key]} onToggle={onToggle} onClear={onClearFacet} />
      ))}
    </div>
  );
}

function FacetGroup({ def, selected, counts, onToggle, onClear }: {
  def: FacetDef; selected: string[]; counts: Map<string, number>; onToggle: (key: FacetKey, value: string) => void; onClear: (key: FacetKey) => void;
}) {
  const kb = useData();
  const [expanded, setExpanded] = useState(false);
  const [open, setOpen] = useState(true);
  const values = facetValues(kb, def, counts, selected);
  if (!values.length) return null;
  const shown = expanded ? values : values.slice(0, def.initial);
  // keep selected values visible even when collapsed
  for (const v of values.slice(def.initial)) if (!expanded && selected.includes(v.value)) shown.push(v);
  const headingId = `facet-${def.key}`;
  const swatch = def.key === "variant" ? (v: string) => variantColor(kb, v) : def.swatch ? (v: string) => def.swatch?.(kb, v) : null;
  return (
    <section className="border-b border-line pb-2 last:border-b-0" aria-labelledby={headingId}>
      <div className="flex items-center gap-1 pt-2">
        <button
          type="button"
          id={headingId}
          className="flex min-w-0 flex-1 items-center gap-1.5 rounded py-1 text-left text-xs font-semibold text-ink"
          aria-expanded={open}
          onClick={() => setOpen((o) => !o)}
        >
          <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true" className={cx("shrink-0 text-ink-3 transition-transform", open && "rotate-90")}>
            <path d="M3.5 2 7 5 3.5 8" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
          <span className="truncate">{def.label}</span>
          {selected.length ? <span className="tnum rounded bg-accent-soft px-1 text-2xs font-semibold text-accent">{selected.length}</span> : null}
        </button>
        {selected.length ? (
          <button type="button" className="rounded px-1 text-2xs text-ink-3 hover:text-ink" onClick={() => onClear(def.key)} aria-label={`Clear ${def.label} filter`}>
            Clear
          </button>
        ) : null}
      </div>
      {open ? (
        <>
          <ul className="mt-0.5">
            {shown.map(({ value, count }) => {
              const on = selected.includes(value);
              const disabled = !on && count === 0;
              const text = def.valueLabel(kb, value);
              return (
                <li key={value}>
                  <label
                    className={cx(
                      "group flex h-7 cursor-pointer items-center gap-2 rounded px-1.5 text-[0.8125rem]",
                      on ? "bg-accent-soft text-ink" : "text-ink-2 hover:bg-subtle hover:text-ink",
                      disabled && "cursor-default opacity-45 hover:bg-transparent",
                    )}
                    title={text}
                  >
                    <input
                      type="checkbox"
                      className="h-3.5 w-3.5 shrink-0 accent-[var(--accent)]"
                      checked={on}
                      disabled={disabled}
                      onChange={() => onToggle(def.key, value)}
                    />
                    {swatch ? <span aria-hidden="true" className="h-2 w-2 shrink-0 rounded-[2px]" style={{ background: swatch(value) }} /> : null}
                    <span className="min-w-0 flex-1 truncate">{text}</span>
                    <span className="tnum shrink-0 text-xs text-ink-3">{fmtInt(count)}</span>
                  </label>
                </li>
              );
            })}
          </ul>
          {values.length > def.initial ? (
            <button type="button" className="mt-0.5 rounded px-1.5 py-0.5 text-xs text-accent hover:underline" onClick={() => setExpanded((e) => !e)} aria-expanded={expanded}>
              {expanded ? "Show fewer" : `Show all ${fmtInt(values.length)}`}
            </button>
          ) : null}
          {def.hint && selected.length ? <p className="px-1.5 pt-1 text-2xs text-ink-3">{def.hint}</p> : null}
        </>
      ) : null}
    </section>
  );
}
