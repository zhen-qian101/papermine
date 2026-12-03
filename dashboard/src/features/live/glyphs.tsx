// Status glyphs for live searches: determinate ring, spinner and per-status icons.
// Separate from ui.tsx because the header indicator (in every page's chunk) needs them.
import type { Status } from "../../../shared/live.ts";
import { IconWarning } from "../../components/icons.tsx";
import { IconCheck, IconPause, IconStop } from "./icons.tsx";

export function StatusGlyph({ status, pct, size = 16 }: { status: Status; pct: number | null; size?: number }) {
  switch (status) {
    case "scoring": return <ProgressRing value={(pct ?? 0) / 100} size={size} />;
    case "queued": case "keyword": case "drafting": case "planning": return <Spinner size={size} />;
    case "review": return <span aria-hidden="true" className="flex shrink-0 items-center justify-center" style={{ width: size, height: size }}><span className="h-2 w-2 rounded-full bg-accent" /></span>;
    case "paused": return <IconPause size={size} className="shrink-0 text-warn" />;
    case "stopped": return <IconStop size={size} className="shrink-0 text-ink-2" />;
    case "done": return <IconCheck size={size} className="shrink-0 text-ok" />;
    case "failed": return <IconWarning size={size} className="shrink-0 text-danger" />;
  }
}

/** Determinate ring. Track = lightest accent step, fill = accent (same ramp, like the bar). */
export function ProgressRing({ value, size = 16 }: { value: number; size?: number }) {
  const r = size / 2 - 2;
  const c = 2 * Math.PI * r;
  const v = Math.max(0, Math.min(1, value));
  return (
    <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} aria-hidden="true" className="shrink-0 -rotate-90">
      <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="var(--seq-1)" strokeWidth={2.5} />
      <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="var(--accent)" strokeWidth={2.5} strokeLinecap="round"
        strokeDasharray={`${Math.max(v > 0 ? 1.5 : 0, v * c)} ${c}`} />
    </svg>
  );
}

/** Indeterminate quarter arc. Under reduced motion it stands still (index.css). */
export function Spinner({ size = 16 }: { size?: number }) {
  const r = size / 2 - 2;
  const c = 2 * Math.PI * r;
  return (
    <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} aria-hidden="true" className="pm-spin shrink-0">
      <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="var(--seq-1)" strokeWidth={2.5} />
      <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="var(--accent)" strokeWidth={2.5} strokeLinecap="round" strokeDasharray={`${c / 4} ${c}`} />
    </svg>
  );
}
