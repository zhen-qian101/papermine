// "Columns" popover: toggle optional table columns. The choice is a per-browser
// convenience (localStorage, guarded); the table works without it.
import { useCallback, useEffect, useRef, useState } from "react";
import { readJSON, writeJSON } from "../../lib/storage.ts";
import { COLS, DEFAULT_VISIBILITY } from "./columns.tsx";

const KEY = "library.columns";

export function useColumnVisibility(): [Record<string, boolean>, (id: string, on: boolean) => void, () => void] {
  const [vis, setVis] = useState<Record<string, boolean>>(() => {
    const saved = readJSON<unknown>(KEY, null);
    const out = { ...DEFAULT_VISIBILITY };
    if (saved && typeof saved === "object") {
      for (const c of COLS) {
        const v = (saved as Record<string, unknown>)[c.id];
        if (c.hideable && typeof v === "boolean") out[c.id] = v;
      }
    }
    return out;
  });
  const set = useCallback((id: string, on: boolean) => {
    setVis((cur) => {
      const next = { ...cur, [id]: on };
      writeJSON(KEY, next);
      return next;
    });
  }, []);
  const reset = useCallback(() => {
    writeJSON(KEY, null);
    setVis({ ...DEFAULT_VISIBILITY });
  }, []);
  return [vis, set, reset];
}

export function ColumnPicker({ visibility, onChange, onReset }: { visibility: Record<string, boolean>; onChange: (id: string, on: boolean) => void; onReset: () => void }) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => { if (root.current && !root.current.contains(e.target as Node)) setOpen(false); };
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") { e.stopPropagation(); setOpen(false); } };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => { document.removeEventListener("mousedown", onDown); document.removeEventListener("keydown", onKey); };
  }, [open]);
  const shown = COLS.filter((c) => c.hideable && visibility[c.id]).length;
  return (
    <div ref={root} className="relative">
      <button type="button" className="btn" aria-expanded={open} aria-haspopup="true" onClick={() => setOpen((o) => !o)}>
        <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.5"><rect x="2" y="2.5" width="12" height="11" rx="1" /><path d="M6 2.5v11M10 2.5v11" /></svg>
        Columns
        <span className="tnum text-xs text-ink-3">{shown}</span>
      </button>
      {open ? (
        <div className="absolute right-0 top-full z-30 mt-1 w-56 rounded-lg border border-line bg-surface p-1.5" style={{ boxShadow: "var(--shadow-pop)" }} role="group" aria-label="Visible columns">
          <p className="px-2 pb-1 pt-1 text-2xs font-medium text-ink-3">Show columns</p>
          {COLS.filter((c) => c.hideable).map((c) => (
            <label key={c.id} className="flex h-7 cursor-pointer items-center gap-2 rounded px-2 text-[0.8125rem] text-ink hover:bg-subtle">
              <input type="checkbox" className="h-3.5 w-3.5 accent-[var(--accent)]" checked={Boolean(visibility[c.id])} onChange={(e) => onChange(c.id, e.target.checked)} />
              {c.label}
            </label>
          ))}
          <div className="mt-1 border-t border-line pt-1">
            <button type="button" className="w-full rounded px-2 py-1 text-left text-xs text-ink-2 hover:bg-subtle hover:text-ink" onClick={onReset}>Reset to default</button>
          </div>
        </div>
      ) : null}
    </div>
  );
}
