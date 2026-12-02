// glm-5.3-flash pre-screen vs final judgment: confusion matrix (click a cell to
// list its papers), agreement statistics and the list of disagreements.
// URL state: ?cm=<glm>-<final> selects a matrix cell.
import { useMemo, useState } from "react";
import { Link } from "react-router";
import { ScoreBadge } from "../../components/index.ts";
import { cx } from "../../lib/cx.ts";
import { seqInkVar, seqVar } from "../../lib/colors.ts";
import { fmtInt, fmtPct, plural, truncate } from "../../lib/format.ts";
import { scoreLabel } from "../../lib/labels.ts";
import { usePaperSelection, useParam } from "../../lib/urlState.ts";
import { kappaWords, type AgreementStats, type JudgePair } from "./agreement.ts";

const SCORES = [0, 1, 2, 3] as const;

export function AgreementPanel({ stats }: { stats: AgreementStats }) {
  const [cellRaw, setCell] = useParam("cm");
  const cell = parseCell(cellRaw);
  if (!stats.n) {
    return (
      <p className="rounded-lg border border-dashed border-line-2 px-4 py-6 text-center text-[0.8125rem] text-ink-2">
        No paper has both a {stats.glmModel} pre-screen and a final judgment from another judge yet, so there is nothing to compare.
        {stats.glmOnly ? ` ${plural(stats.glmOnly, "candidate")} were pre-screened and await a final judgment.` : ""}
      </p>
    );
  }
  return (
    <div>
      <div className="grid items-start gap-x-10 gap-y-6 lg:grid-cols-[auto_minmax(0,1fr)]">
        <ConfusionMatrix stats={stats} cell={cell} onCell={(g, f) => setCell(cell && cell[0] === g && cell[1] === f ? null : `${g}-${f}`)} />
        <AgreementFacts stats={stats} />
      </div>
      <PairList stats={stats} cell={cell} onClear={() => setCell(null)} />
    </div>
  );
}

function parseCell(raw: string | null): [number, number] | null {
  const m = raw ? /^([0-3])-([0-3])$/.exec(raw) : null;
  return m ? [Number(m[1]), Number(m[2])] : null;
}

function ConfusionMatrix({ stats, cell, onCell }: { stats: AgreementStats; cell: [number, number] | null; onCell: (g: number, f: number) => void }) {
  const max = Math.max(1, ...stats.matrix.flat());
  const rowTotals = stats.matrix.map((r) => r.reduce((a, b) => a + b, 0));
  const colTotals = SCORES.map((j) => stats.matrix.reduce((a, r) => a + r[j], 0));
  return (
    <div className="max-w-full overflow-x-auto">
      <table className="border-separate border-spacing-[3px] text-xs" aria-label={`Confusion matrix: ${stats.glmModel} score (rows) against final score (columns)`}>
        <thead>
          <tr>
            <th scope="col" className="px-1 pb-1 text-left align-bottom font-normal text-ink-3" rowSpan={2}>
              <span className="block text-2xs">Rows: {stats.glmModel}</span>
              <span className="block text-2xs">Columns: final</span>
            </th>
            <th scope="colgroup" colSpan={4} className="pb-0.5 text-center text-2xs font-medium text-ink-2">Final score</th>
            <th rowSpan={2} />
          </tr>
          <tr>
            {SCORES.map((f) => <th key={f} scope="col" className="w-14 text-center font-medium text-ink-2" title={scoreLabel(f)}>{f}</th>)}
          </tr>
        </thead>
        <tbody>
          {SCORES.map((g) => (
            <tr key={g}>
              <th scope="row" className="whitespace-nowrap pr-2 text-right font-medium text-ink-2" title={scoreLabel(g)}>
                <span className="text-2xs font-normal text-ink-3">glm </span>{g}
              </th>
              {SCORES.map((f) => {
                const v = stats.matrix[g][f];
                const t = v / max;
                const diag = g === f;
                const sel = cell?.[0] === g && cell?.[1] === f;
                const label = `${stats.glmModel} ${g}, final ${f}: ${plural(v, "paper")}${diag ? " (agree)" : ""}`;
                return (
                  <td key={f} className="p-0">
                    <button
                      type="button"
                      disabled={v === 0}
                      onClick={() => onCell(g, f)}
                      aria-pressed={sel}
                      aria-label={label}
                      title={label}
                      className={cx(
                        "tnum flex h-10 w-14 items-center justify-center rounded text-[0.8125rem] font-semibold outline-offset-1 transition-[box-shadow]",
                        v === 0 ? "cursor-default" : "cursor-pointer hover:shadow-[0_0_0_1.5px_var(--ink)]",
                        sel && "shadow-[0_0_0_2px_var(--ink)]",
                      )}
                      style={{
                        background: v > 0 ? seqVar(t) : "var(--subtle)",
                        color: v > 0 ? seqInkVar(t) : "var(--ink-3)",
                        backgroundImage: diag ? "linear-gradient(135deg, transparent 0 calc(100% - 9px), var(--ok) calc(100% - 9px))" : undefined,
                      }}
                    >
                      {v > 0 ? fmtInt(v) : "·"}
                    </button>
                  </td>
                );
              })}
              <td className="tnum pl-2 text-ink-3">{fmtInt(rowTotals[g])}</td>
            </tr>
          ))}
          <tr>
            <th scope="row" className="pr-2 text-right text-2xs font-normal text-ink-3">total</th>
            {colTotals.map((c, j) => <td key={j} className="tnum text-center text-ink-3">{fmtInt(c)}</td>)}
            <td className="tnum pl-2 font-medium text-ink-2">{fmtInt(stats.n)}</td>
          </tr>
        </tbody>
      </table>
      <p className="mt-2 flex items-center gap-1.5 text-2xs text-ink-3">
        <span aria-hidden="true" className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: "linear-gradient(135deg, transparent 0 40%, var(--ok) 40%)", boxShadow: "inset 0 0 0 1px var(--line-2)" }} />
        Corner mark: both models gave the same score. Darker cells hold more papers. Click a cell to list its papers.
      </p>
    </div>
  );
}

function AgreementFacts({ stats }: { stats: AgreementStats }) {
  const k = stats.kappa, wk = stats.weightedKappa;
  return (
    <div className="min-w-0">
      <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border border-line bg-line sm:grid-cols-3">
        <Fact label="Same score" value={fmtPct(stats.exact, stats.n)} hint={`${fmtInt(stats.exact)} of ${fmtInt(stats.n)} papers`} />
        <Fact label="Within one point" value={fmtPct(stats.withinOne, stats.n)} hint={`${fmtInt(stats.withinOne)} papers`} />
        <Fact label="Weighted kappa" value={wk === null ? "—" : wk.toFixed(2)} hint={`${kappaWords(wk)} agreement; near misses count partly`} />
        <Fact label="Cohen's kappa" value={k === null ? "—" : k.toFixed(2)} hint={`${kappaWords(k)}; exact matches only`} />
        <Fact label="glm scored higher" value={fmtInt(stats.glmHigher)} hint="pre-screen more generous" />
        <Fact label="glm scored lower" value={fmtInt(stats.glmLower)} hint="pre-screen stricter" />
      </dl>
      <p className="mt-3 max-w-[72ch] text-xs leading-relaxed text-ink-2">
        Compared on {plural(stats.n, "candidate")} that have both a {stats.glmModel} pre-screen (title and abstract only) and a final judgment by {stats.judgeModel}.
        Kappa corrects for agreement expected by chance; 1 is perfect agreement, 0 is chance level.
        {stats.finalOnly ? ` ${plural(stats.finalOnly, "paper")} were judged without a pre-screen` : ""}
        {stats.selfJudged ? `${stats.finalOnly ? "," : ""} ${plural(stats.selfJudged, "paper")} carry only the glm score` : ""}
        {stats.glmOnly ? `${stats.finalOnly || stats.selfJudged ? " and" : ""} ${plural(stats.glmOnly, "candidate")} still wait for a final judgment` : ""}
        {stats.finalOnly || stats.selfJudged || stats.glmOnly ? "; they are not counted here." : ""}
      </p>
    </div>
  );
}

function Fact({ label, value, hint }: { label: string; value: string; hint: string }) {
  return (
    <div className="bg-surface px-3.5 py-2.5">
      <dt className="text-2xs font-medium text-ink-3">{label}</dt>
      <dd className="mt-0.5 text-lg font-semibold leading-tight text-ink">{value}</dd>
      <dd className="text-2xs text-ink-3">{hint}</dd>
    </div>
  );
}

function PairList({ stats, cell, onClear }: { stats: AgreementStats; cell: [number, number] | null; onClear: () => void }) {
  const { hrefFor } = usePaperSelection();
  const [limit, setLimit] = useState(12);
  const rows = useMemo(() => {
    const base = cell ? stats.pairs.filter((p) => p.glm === cell[0] && p.final === cell[1]) : stats.pairs.filter((p) => p.glm !== p.final);
    return [...base].sort((a, b) => Math.abs(b.glm - b.final) - Math.abs(a.glm - a.final) || b.final - a.final || a.title.localeCompare(b.title));
  }, [stats.pairs, cell]);
  const heading = cell
    ? `${plural(rows.length, "paper")} with ${stats.glmModel} ${cell[0]} and final ${cell[1]}`
    : `${plural(rows.length, "disagreement")}, largest gaps first`;
  return (
    <div className="mt-6">
      <div className="mb-2 flex flex-wrap items-center gap-3">
        <h3 className="text-sm font-semibold">{heading}</h3>
        {cell ? <button type="button" className="btn btn-ghost h-7 px-2 text-xs" onClick={onClear}>Show all disagreements</button> : null}
      </div>
      {rows.length === 0 ? <p className="text-[0.8125rem] text-ink-2">The two judges agree on every paper.</p> : (
        <ul className="divide-y divide-line rounded-lg border border-line">
          {rows.slice(0, limit).map((r) => <PairRow key={r.id} r={r} glmModel={stats.glmModel} href={r.inKb ? hrefFor(r.id) : null} />)}
        </ul>
      )}
      {rows.length > limit ? (
        <button type="button" className="btn mt-2" onClick={() => setLimit((l) => l + 30)}>Show more ({fmtInt(rows.length - limit)} left)</button>
      ) : null}
    </div>
  );
}

function PairRow({ r, glmModel, href }: { r: JudgePair; glmModel: string; href: string | null }) {
  return (
    <li className="px-4 py-3">
      <div className="flex flex-wrap items-baseline gap-x-2">
        {href ? (
          <Link to={href} preventScrollReset className="text-[0.8125rem] font-medium text-ink hover:text-accent">{r.title}</Link>
        ) : <span className="text-[0.8125rem] font-medium text-ink">{r.title}</span>}
        <span className="text-2xs text-ink-3">{r.venue}{!r.inKb ? " · excluded (final score 0), so not in the library" : ""}</span>
      </div>
      <div className="mt-1.5 grid gap-2 text-xs sm:grid-cols-2">
        <Verdict who={glmModel} note="pre-screen, abstract" score={r.glm} text={r.glmRationale} />
        <Verdict who={r.finalJudge} note="final" score={r.final} text={r.finalRationale} />
      </div>
    </li>
  );
}

function Verdict({ who, note, score, text }: { who: string; note: string; score: number; text: string | null }) {
  return (
    <div className="rounded-md bg-subtle px-2.5 py-1.5">
      <div className="flex items-center gap-2">
        <ScoreBadge score={score} judge={who} size="sm" />
        <span className="truncate text-2xs text-ink-3">{who} · {note}</span>
      </div>
      <p className="mt-1 leading-relaxed text-ink-2">{text ? truncate(text, 260) : <span className="text-ink-3">No rationale recorded.</span>}</p>
    </div>
  );
}
