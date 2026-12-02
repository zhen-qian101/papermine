// Pipeline funnel from meta.funnel: one horizontal bar per stage with its count, the
// change from the previous stage and the share of the first stage. The stages span
// several orders of magnitude, so the default scale is logarithmic (switchable).
import { fmtInt } from "../../lib/format.ts";
import type { Meta } from "../../types.ts";

export type FunnelScale = "log" | "linear";

export function funnelStages(meta: Meta): Meta["funnel"] {
  if (meta.funnel.length) return meta.funnel;
  const c = meta.counts;
  return [
    { stage: "Corpus", count: c.corpus },
    { stage: "Candidates", count: c.candidates },
    { stage: "Pre-screened", count: c.llm_screened },
    { stage: "Judged", count: c.judged },
    { stage: "Relevant (score 2-3)", count: c.score3 + c.score2 },
    { stage: "Summarized", count: c.summarized },
  ].filter((s) => Number.isFinite(s.count));
}

const pctText = (x: number) => (x === 0 ? "0%" : x < 0.001 ? "<0.1%" : x < 0.1 ? `${(100 * x).toFixed(1)}%` : `${Math.round(100 * x)}%`);

export function Funnel({ stages, scale }: { stages: Meta["funnel"]; scale: FunnelScale }) {
  const max = Math.max(1, ...stages.map((s) => s.count));
  const first = stages[0]?.count ?? 0;
  const w = (n: number) => {
    if (n <= 0) return 0;
    const f = scale === "log" ? Math.log10(n + 1) / Math.log10(max + 1) : n / max;
    return Math.max(0.6, f * 100);
  };
  const overlap = stages.some((s, i) => i > 0 && s.count > stages[i - 1].count);
  return (
    <div>
      <ol className="grid grid-cols-1 gap-2" aria-label="Pipeline funnel">
        {stages.map((s, i) => {
          const prev = i > 0 ? stages[i - 1].count : null;
          const diff = prev === null ? null : s.count - prev;
          const change = diff === null ? null
            : diff === 0 ? "no change"
              : diff < 0 ? `−${fmtInt(-diff)}${prev ? ` (−${pctText(-diff / prev)})` : ""}`
                : `+${fmtInt(diff)}`;
          return (
            <li key={`${s.stage}-${i}`} className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-1 sm:grid-cols-[220px_minmax(0,1fr)_128px]">
              <div className="min-w-0">
                <p className="truncate text-[0.8125rem] font-medium text-ink">{s.stage}</p>
                {s.note ? <p className="truncate text-xs text-ink-3" title={s.note}>{s.note}</p> : null}
              </div>
              <div className="order-3 col-span-2 flex h-5 min-w-0 items-center gap-2 sm:order-none sm:col-span-1">
                <div aria-hidden="true" className="h-4 min-w-[2px] shrink rounded-r-[4px]" style={{ width: `${Math.min(w(s.count), i > 0 ? 82 : 100)}%`, background: "var(--seq-4)" }} />
                {i > 0 && first > 0 ? <span className="tnum shrink-0 whitespace-nowrap text-2xs text-ink-3">{pctText(s.count / first)} of {stages[0].stage.toLowerCase()}</span> : null}
              </div>
              <div className="text-right">
                <p className="tnum text-[0.9375rem] font-semibold leading-tight text-ink">{fmtInt(s.count)}</p>
                <p className="tnum whitespace-nowrap text-2xs text-ink-3" title={i > 0 ? "Change from the previous stage" : undefined}>{change ?? "first stage"}</p>
              </div>
            </li>
          );
        })}
      </ol>
      <p className="mt-3 text-2xs text-ink-3">
        {scale === "log" ? "Bar length uses a logarithmic scale; the numbers are exact." : "Bar length is proportional to the count."}
        {overlap ? " A stage can be larger than the one before it when it also includes papers that skipped that step (for example, papers judged without a pre-screen)." : ""}
      </p>
    </div>
  );
}
