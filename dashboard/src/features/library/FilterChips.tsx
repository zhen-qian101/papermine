// Applied-filter chips: one per selected value, each with a remove button, plus "Clear all".
import { useData } from "../../data/index.ts";
import { IconClose } from "../../components/index.ts";
import { FACET_BY_KEY, FACET_KEYS, type FacetKey, type Filters } from "./facets.ts";

export function FilterChips({ q, filters, onRemove, onClearQ, onClearAll }: {
  q: string; filters: Filters; onRemove: (key: FacetKey, value: string) => void; onClearQ: () => void; onClearAll: () => void;
}) {
  const kb = useData();
  const chips: { key: FacetKey; value: string; facet: string; text: string }[] = [];
  for (const k of FACET_KEYS) {
    const def = FACET_BY_KEY.get(k);
    for (const v of filters[k]) chips.push({ key: k, value: v, facet: def?.label ?? k, text: def ? def.valueLabel(kb, v) : v });
  }
  if (!chips.length && !q.trim()) return null;
  return (
    <ul className="flex flex-wrap items-center gap-1.5" aria-label="Active filters">
      {q.trim() ? (
        <li>
          <span className="chip h-6 gap-1 pr-0.5">
            <span className="text-ink-3">Search</span>
            <span className="chip-text max-w-[24ch] font-medium text-ink">“{q.trim()}”</span>
            <button type="button" className="ml-0.5 flex h-5 w-5 items-center justify-center rounded hover:bg-sunken" onClick={onClearQ} aria-label="Clear search">
              <IconClose size={12} />
            </button>
          </span>
        </li>
      ) : null}
      {chips.map((c) => (
        <li key={`${c.key}:${c.value}`}>
          <span className="chip h-6 gap-1 pr-0.5">
            <span className="text-ink-3">{c.facet}</span>
            <span className="chip-text max-w-[28ch] font-medium text-ink" title={c.text}>{c.text}</span>
            <button type="button" className="ml-0.5 flex h-5 w-5 items-center justify-center rounded hover:bg-sunken" onClick={() => onRemove(c.key, c.value)} aria-label={`Remove filter ${c.facet}: ${c.text}`}>
              <IconClose size={12} />
            </button>
          </span>
        </li>
      ))}
      <li>
        <button type="button" className="rounded px-1.5 py-0.5 text-xs font-medium text-accent hover:underline" onClick={onClearAll}>Clear all</button>
      </li>
    </ul>
  );
}
