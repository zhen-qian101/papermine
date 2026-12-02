// Relevance judgment card: final score (curated judge, usually Claude) with
// variants, D/M/F sub-scores and rationale, and the glm pre-screen beside it
// with an explicit agreement indicator (text + glyph, never color alone).
import { ScoreBadge, VariantChip } from "../../components/index.ts";
import { agreement } from "../../data/index.ts";
import { cx } from "../../lib/cx.ts";
import { fmtDate } from "../../lib/format.ts";
import { humanize, JUDGE_KIND } from "../../lib/labels.ts";
import { libraryHref } from "../../lib/urlState.ts";
import type { Judgment, Paper } from "../../types.ts";

const SUB = [
  { k: "d", label: "Dataset", tip: "D: does the paper introduce or use a claim verification dataset? (0-3)" },
  { k: "m", label: "Method", tip: "M: is the method claim → evidence → verdict over scientific evidence? (0-3)" },
  { k: "f", label: "Framework", tip: "F: is it an end-to-end verification system or framework? (0-3)" },
] as const;

function SubScore({ label, tip, value }: { label: string; tip: string; value: number | null }) {
  const v = value === null ? null : Math.max(0, Math.min(3, Math.round(value)));
  return (
    <div className="flex items-center gap-2" title={tip}>
      <span className="w-[4.75rem] text-xs text-ink-2">{label}</span>
      <span className="flex gap-0.5" aria-hidden="true">
        {[0, 1, 2].map((i) => (
          <span key={i} className={cx("h-2 w-4 rounded-[2px]", v !== null && i < v ? "bg-ink-2" : "border border-line-2", v === null && "border-dashed")} />
        ))}
      </span>
      <span className="tnum text-xs font-medium text-ink">{v === null ? <span className="font-normal text-ink-3">not rated</span> : `${v}/3`}</span>
      <span className="sr-only">{tip}</span>
    </div>
  );
}

function judgeName(j: Judgment): string {
  const kind = JUDGE_KIND(j.judge);
  return kind === "claude" ? `${j.judge} (curated)` : kind === "glm" ? `${j.judge} (automatic)` : j.judge;
}

function Agreement({ p }: { p: Paper }) {
  const a = agreement(p);
  const g = p.llm_judgment?.score;
  const cfg = {
    agree: { glyph: "✓", cls: "border-line text-ok", text: `glm pre-screen agrees (${g})` },
    disagree: { glyph: "≠", cls: "border-warn-line bg-warn-soft text-warn", text: `glm pre-screen said ${g}, final ${p.judgment.score} (${g !== undefined && g > p.judgment.score ? "glm higher" : "glm lower"} by ${Math.abs((g ?? 0) - p.judgment.score)})` },
    "glm-only": { glyph: "!", cls: "border-warn-line bg-warn-soft text-warn", text: "Final score is the automatic glm screen; not reviewed yet" },
    "no-glm": { glyph: "–", cls: "border-line text-ink-3", text: "No glm pre-screen for this paper" },
  }[a];
  return (
    <span className={cx("inline-flex items-center gap-1.5 rounded border px-2 py-0.5 text-xs font-medium", cfg.cls)}>
      <span aria-hidden="true" className="font-semibold">{cfg.glyph}</span>
      {cfg.text}
    </span>
  );
}

export function JudgmentCard({ p }: { p: Paper }) {
  const j = p.judgment;
  const g = p.llm_judgment;
  const finalSet = new Set(j.variants);
  const showGlm = g && JUDGE_KIND(j.judge) !== "glm";
  return (
    <div className="card overflow-hidden">
      <div className="px-4 py-4">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
          <ScoreBadge score={j.score} size="lg" judge={j.judge} />
          <Agreement p={p} />
        </div>
        <p className="mt-2 text-xs text-ink-3">
          Final judgment by <span className="text-ink-2">{judgeName(j)}</span> from the {j.pass === "fulltext" ? "full text" : "abstract"}
          {j.judged_at ? <> on {fmtDate(j.judged_at)}</> : null}.
        </p>

        {j.variants.length ? (
          <div className="mt-3">
            <p className="mb-1 text-xs font-medium text-ink-2">Topic variants</p>
            <ul className="flex flex-wrap gap-1.5">
              {j.variants.map((v) => <li key={v} className="max-w-full"><VariantChip variant={v} href={libraryHref({ variant: [v] })} /></li>)}
            </ul>
          </div>
        ) : null}

        <div className="mt-3 grid gap-1.5 sm:grid-cols-[auto_1fr] sm:gap-x-8">
          <div className="grid gap-1">
            {SUB.map((s) => <SubScore key={s.k} label={s.label} tip={s.tip} value={j[s.k]} />)}
          </div>
          <dl className="grid content-start gap-1 text-xs">
            {j.evidence_modality ? <div className="flex gap-2"><dt className="text-ink-3">Evidence</dt><dd className="text-ink">{humanize(j.evidence_modality)}</dd></div> : null}
            {j.domain ? <div className="flex gap-2"><dt className="text-ink-3">Domain</dt><dd className="text-ink">{humanize(j.domain)}</dd></div> : null}
          </dl>
        </div>

        {j.rationale ? (
          <blockquote className="mt-3 border-l-2 border-line-2 pl-3 text-[0.8125rem] leading-relaxed text-ink">{j.rationale}</blockquote>
        ) : (
          <p className="mt-3 text-xs text-ink-3">No rationale was recorded.</p>
        )}
      </div>

      {showGlm && g ? (
        <div className="border-t border-line bg-subtle px-4 py-3">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <span className="text-xs font-medium text-ink-2">glm pre-screen</span>
            <ScoreBadge score={g.score} size="sm" judge={g.judge} />
            <span className="text-2xs text-ink-3">{g.judge}{g.judged_at ? ` · ${fmtDate(g.judged_at)}` : ""} · abstract only</span>
          </div>
          {g.variants.length ? (
            <ul className="mt-1.5 flex flex-wrap gap-1">
              {g.variants.map((v) => (
                <li key={v} className={cx(!finalSet.has(v) && "opacity-70")} title={finalSet.has(v) ? "Also chosen by the final judge" : "Not chosen by the final judge"}>
                  <VariantChip variant={v} display="code" className={finalSet.has(v) ? "border-line-2" : "border-dashed"} />
                </li>
              ))}
            </ul>
          ) : null}
          {g.rationale ? <p className="mt-1.5 text-xs leading-relaxed text-ink-2">{g.rationale}</p> : null}
        </div>
      ) : null}
    </div>
  );
}
