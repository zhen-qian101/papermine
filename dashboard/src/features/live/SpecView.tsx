// The topic spec glm drafted from the query: a read-only, collapsible view, and the
// editor a full screening shows in its review stage (the sweep costs hours, so the
// user checks the spec first). Search phrases only order the reading queue.
import { useId, useState, type ReactNode } from "react";
import type { Spec, SpecVariant } from "../../../shared/live.ts";
import { ScoreMeter } from "../../components/ScoreBadge.tsx";
import { IconClose, IconWarning } from "../../components/icons.tsx";
import { categoricalVar } from "../../lib/colors.ts";
import { cx } from "../../lib/cx.ts";
import { fmtInt } from "../../lib/format.ts";
import { SCORE_LABEL } from "../../lib/labels.ts";
import { IconPlay } from "./icons.tsx";
import { cleanSpec, CORPUS_PAPERS, FULL_SWEEP_BATCHES, FULL_SWEEP_TEXT, PRIOR_BATCH_S, sameSpec, specDraftOnUpdate, specProblems } from "./model.ts";

const SCORES = ["3", "2", "1", "0"] as const;

// ---------------------------------------------------------------- read-only

export function SpecSummary({ spec, seconds, className }: { spec: Spec; seconds: number | null; className?: string }) {
  return (
    <details className={cx("group rounded-lg border border-line bg-surface", className)}>
      <summary className="flex cursor-pointer list-none flex-wrap items-baseline gap-x-3 gap-y-1 rounded-lg px-4 py-3 marker:hidden">
        <span className="text-[0.9375rem] font-semibold">Topic spec</span>
        <span className="min-w-0 truncate text-[0.8125rem] text-ink-2">{spec.label}</span>
        <span className="tnum text-xs text-ink-3">{fmtInt(spec.variants.length)} variants{seconds ? ` · drafted by glm in ${Math.round(seconds)} s` : ""}</span>
        <span className="ml-auto text-xs text-accent group-open:hidden">Show</span>
        <span className="ml-auto hidden text-xs text-accent group-open:inline">Hide</span>
      </summary>
      <div className="grid gap-4 border-t border-line px-4 py-3 text-[0.8125rem] leading-relaxed text-ink-2">
        {spec.description ? <p className="max-w-[80ch] text-ink">{spec.description}</p> : null}
        <dl className="grid max-w-[90ch] gap-2">
          {spec.rewritten_query ? <Def term="Query as glm read it">{spec.rewritten_query}</Def> : null}
          {spec.core_definition ? <Def term="Core definition">{spec.core_definition}</Def> : null}
          {spec.guard ? <Def term="Guard (must hold for a score of 2 or 3)">{spec.guard}</Def> : null}
        </dl>
        {spec.interpretation_notes?.length ? (
          <div>
            <h3 className="text-xs font-medium text-ink-3">How glm interpreted the query</h3>
            <ul className="mt-1 list-disc pl-5 marker:text-ink-3">{spec.interpretation_notes.map((n, i) => <li key={i}>{n}</li>)}</ul>
          </div>
        ) : null}
        <div>
          <h3 className="text-xs font-medium text-ink-3">Variants</h3>
          <ul className="mt-1 grid gap-2">
            {spec.variants.map((v, i) => (
              <li key={v.id || i} className="grid grid-cols-[44px_minmax(0,1fr)] gap-x-2">
                <span className="chip h-[20px] justify-center"><span aria-hidden="true" className="h-2 w-2 rounded-[2px]" style={{ background: categoricalVar(i) }} />{v.id}</span>
                <span>
                  <span className="font-medium text-ink">{v.label}</span>
                  {v.inclusion ? <span className="block">Include: {v.inclusion}</span> : null}
                  {v.exclusion ? <span className="block text-ink-3">Exclude: {v.exclusion}</span> : null}
                </span>
              </li>
            ))}
          </ul>
        </div>
        <div>
          <h3 className="text-xs font-medium text-ink-3">Rubric</h3>
          <ul className="mt-1 grid gap-1.5">
            {SCORES.map((s) => (
              <li key={s} className="grid grid-cols-[110px_minmax(0,1fr)] items-baseline gap-2">
                <span className="inline-flex items-center gap-1.5 text-xs"><ScoreMeter score={Number(s)} size="sm" /><span className="font-semibold text-ink">{s}</span> {SCORE_LABEL[Number(s) as 0 | 1 | 2 | 3]}</span>
                <span>{spec.rubric?.[s] || "—"}</span>
              </li>
            ))}
          </ul>
        </div>
        {spec.near_misses?.length ? <ListDef term="Near misses (score 0)" items={spec.near_misses} /> : null}
        {spec.keywords?.length ? <ListDef term="Search phrases (only order the reading queue)" items={spec.keywords} chips /> : null}
      </div>
    </details>
  );
}

function Def({ term, children }: { term: string; children: ReactNode }) {
  return (
    <div className="grid gap-x-3 sm:grid-cols-[180px_minmax(0,1fr)]">
      <dt className="text-xs font-medium text-ink-3">{term}</dt>
      <dd>{children}</dd>
    </div>
  );
}

function ListDef({ term, items, chips }: { term: string; items: readonly string[]; chips?: boolean }) {
  return (
    <div>
      <h3 className="text-xs font-medium text-ink-3">{term}</h3>
      {chips
        ? <ul className="mt-1 flex flex-wrap gap-1">{items.map((k, i) => <li key={i} className="chip">{k}</li>)}</ul>
        : <ul className="mt-1 list-disc pl-5 marker:text-ink-3">{items.map((k, i) => <li key={i}>{k}</li>)}</ul>}
    </div>
  );
}

// ---------------------------------------------------------------- editor (review stage)

export interface SpecEditorProps {
  spec: Spec;
  /** papers in the corpus (from the plan when known) */
  totalPapers?: number | null;
  onSave: (spec: Spec) => Promise<void>;
  /** saves the edits (PATCH) when there are any, then starts the screening */
  onStart: (spec: Spec, edited: boolean) => Promise<void>;
  className?: string;
}

const lines = (xs: readonly string[] | undefined) => (xs ?? []).join("\n");
const unlines = (s: string) => s.split("\n");

export function SpecEditor({ spec, totalPapers, onSave, onStart, className }: SpecEditorProps) {
  const [draft, setDraft] = useState<Spec>(spec);
  const [busy, setBusy] = useState<"save" | "start" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  // The hub's copy changes after a save (re-read) and again when the runner normalises
  // it (collapsed spaces): take it only while there are no unsaved edits, so text typed
  // since Save is never lost. `sent` is the copy of the last Save (in flight or done):
  // a draft still equal to it has no unsaved edits, even when the first re-read already
  // brings the runner's normalised copy.
  const [base, setBase] = useState<Spec>(spec);
  const [sent, setSent] = useState<Spec | null>(null);
  if (!sameSpec(base, spec)) {
    setBase(spec);
    setDraft(specDraftOnUpdate(draft, base, spec, sent));
  }
  const clean = cleanSpec(draft);
  const edited = !sameSpec(clean, cleanSpec(spec));
  const problems = specProblems(clean);
  const set = <K extends keyof Spec>(k: K, v: Spec[K]) => { setDraft((d) => ({ ...d, [k]: v })); setSaved(false); };
  const setVariant = (i: number, patch: Partial<SpecVariant>) => set("variants", draft.variants.map((v, j) => (j === i ? { ...v, ...patch } : v)));
  const papers = totalPapers || CORPUS_PAPERS;

  const run = async (kind: "save" | "start") => {
    setBusy(kind);
    setError(null);
    try {
      if (kind === "save") { setSent(clean); await onSave(clean); setSaved(true); }
      else await onStart(clean, edited);
    } catch (e) {
      if (kind === "save") setSent(null);
      setError(e instanceof Error ? e.message : "The request failed.");
    } finally {
      setBusy(null);
    }
  };

  return (
    <section className={cx("card px-4 py-4 sm:px-5", className)} aria-labelledby="spec-edit-h">
      <header className="flex flex-wrap items-start gap-3">
        <div className="min-w-0 flex-1">
          <h2 id="spec-edit-h" className="text-[0.9375rem] font-semibold">Topic spec drafted by glm</h2>
          <p className="mt-0.5 max-w-[78ch] text-[0.8125rem] text-ink-2">
            glm scores every paper against this spec. Fix anything it misread; the search phrases only change the reading order, never which papers are read.
          </p>
        </div>
      </header>

      {spec.interpretation_notes?.length ? (
        <div className="mt-3 rounded-md bg-subtle px-3 py-2 text-[0.8125rem] text-ink-2">
          <p className="text-xs font-medium text-ink-3">How glm read your query</p>
          <ul className="mt-1 list-disc pl-5 marker:text-ink-3">{spec.interpretation_notes.map((n, i) => <li key={i}>{n}</li>)}</ul>
        </div>
      ) : null}

      <div className="mt-4 grid gap-4">
        <Field label="Label">
          {(id) => <input id={id} className="pm-input" value={draft.label} onChange={(e) => set("label", e.target.value)} />}
        </Field>
        <Field label="Description">
          {(id) => <textarea id={id} rows={2} className="pm-input" value={draft.description} onChange={(e) => set("description", e.target.value)} />}
        </Field>
        <div className="grid gap-4 md:grid-cols-2">
          <Field label="Core definition" hint="What a core (score 3) paper is about.">
            {(id) => <textarea id={id} rows={3} className="pm-input" value={draft.core_definition} onChange={(e) => set("core_definition", e.target.value)} />}
          </Field>
          <Field label="Guard" hint="Must hold for a score of 2 or 3. Adjacent work that fails it can still score 1.">
            {(id) => <textarea id={id} rows={3} className="pm-input" value={draft.guard} onChange={(e) => set("guard", e.target.value)} />}
          </Field>
        </div>

        <fieldset>
          <legend className="text-[0.8125rem] font-medium text-ink">Variants</legend>
          <p className="text-xs text-ink-3">V0 is the core topic. Ids are renumbered in this order when you save.</p>
          <ol className="mt-2 grid gap-3">
            {draft.variants.map((v, i) => (
              <li key={i} className="rounded-md border border-line p-3">
                <div className="flex items-center gap-2">
                  <span className="chip h-[22px]"><span aria-hidden="true" className="h-2 w-2 rounded-[2px]" style={{ background: categoricalVar(i) }} />V{i}</span>
                  <label className="sr-only" htmlFor={`var-${i}-label`}>Variant V{i} label</label>
                  <input id={`var-${i}-label`} className="pm-input h-8 flex-1" placeholder="Label" value={v.label} onChange={(e) => setVariant(i, { label: e.target.value })} />
                  <button
                    type="button"
                    className="btn btn-ghost btn-icon"
                    aria-label={`Remove variant V${i}`}
                    title="Remove this variant"
                    disabled={draft.variants.length <= 1}
                    onClick={() => set("variants", draft.variants.filter((_, j) => j !== i))}
                  >
                    <IconClose />
                  </button>
                </div>
                <div className="mt-2 grid gap-2 md:grid-cols-2">
                  <label className="grid gap-1 text-xs text-ink-2">Include
                    <textarea rows={2} className="pm-input" value={v.inclusion} onChange={(e) => setVariant(i, { inclusion: e.target.value })} />
                  </label>
                  <label className="grid gap-1 text-xs text-ink-2">Exclude
                    <textarea rows={2} className="pm-input" value={v.exclusion} onChange={(e) => setVariant(i, { exclusion: e.target.value })} />
                  </label>
                </div>
              </li>
            ))}
          </ol>
          <button
            type="button"
            className="btn mt-2"
            onClick={() => set("variants", [...draft.variants, { id: `V${draft.variants.length}`, label: "", inclusion: "", exclusion: "" }])}
          >
            Add variant
          </button>
        </fieldset>

        <fieldset>
          <legend className="text-[0.8125rem] font-medium text-ink">Rubric (0–3)</legend>
          <div className="mt-2 grid gap-2">
            {SCORES.map((s) => (
              <label key={s} className="grid items-start gap-x-3 gap-y-1 text-xs text-ink-2 sm:grid-cols-[120px_minmax(0,1fr)]">
                <span className="inline-flex items-center gap-1.5 pt-1.5"><ScoreMeter score={Number(s)} size="sm" /><span className="font-semibold text-ink">{s}</span> {SCORE_LABEL[Number(s) as 0 | 1 | 2 | 3]}</span>
                <textarea rows={2} className="pm-input" value={draft.rubric[s]} onChange={(e) => set("rubric", { ...draft.rubric, [s]: e.target.value })} />
              </label>
            ))}
          </div>
        </fieldset>

        <div className="grid gap-4 md:grid-cols-2">
          <Field label="Near misses" hint="One per line: look related but score 0.">
            {(id) => <textarea id={id} rows={4} className="pm-input" value={lines(draft.near_misses)} onChange={(e) => set("near_misses", unlines(e.target.value))} />}
          </Field>
          <Field label="Search phrases" hint="One per line. They only order the reading queue (keyword ranking); glm still reads every paper.">
            {(id) => <textarea id={id} rows={4} className="pm-input" value={lines(draft.keywords)} onChange={(e) => set("keywords", unlines(e.target.value))} />}
          </Field>
        </div>
      </div>

      <div className="mt-5 rounded-md border border-line bg-subtle px-3 py-2.5 text-[0.8125rem] text-ink-2">
        <p>
          <span className="font-medium text-ink">Estimate:</span> glm reads all <span className="tnum">{fmtInt(papers)}</span> papers in about{" "}
          <span className="tnum">{fmtInt(FULL_SWEEP_BATCHES)}</span> batches (60 abstracts, or 120 titles where there is no abstract). At 1 glm slot and think=max
          (~{PRIOR_BATCH_S} s per batch) that takes <span className="font-medium text-ink">{FULL_SWEEP_TEXT}</span>. The first scores arrive after about a minute,
          and you can pause, stop or close this page at any time.
        </p>
      </div>

      {problems.length ? (
        <ul className="mt-3 grid gap-1 text-[0.8125rem] text-ink" role="note">
          {problems.map((p) => <li key={p} className="flex items-center gap-2"><IconWarning size={14} className="shrink-0 text-warn" />{p}</li>)}
        </ul>
      ) : null}
      {error ? <p role="alert" className="mt-3 rounded-md border border-line bg-danger-soft px-3 py-2 text-[0.8125rem] text-ink">{error}</p> : null}

      <div className="mt-4 flex flex-wrap items-center gap-2">
        <button type="button" className="btn btn-primary" disabled={busy !== null || problems.length > 0} onClick={() => void run("start")}>
          <IconPlay size={14} /> {busy === "start" ? "Starting…" : edited ? "Save and start full screening" : "Start full screening"}
        </button>
        <button type="button" className="btn" disabled={busy !== null || !edited || problems.length > 0} onClick={() => void run("save")}>
          {busy === "save" ? "Saving…" : "Save changes"}
        </button>
        {edited ? <button type="button" className="btn btn-ghost" disabled={busy !== null} onClick={() => { setDraft(spec); setSaved(false); }}>Undo edits</button> : null}
        <span className="text-xs text-ink-3" role="status">{saved && !edited ? "Saved." : edited ? "Unsaved edits." : ""}</span>
      </div>
    </section>
  );
}

function Field({ label, hint, children }: { label: string; hint?: string; children: (id: string) => ReactNode }) {
  const id = useId();
  return (
    <div className="grid gap-1">
      <label htmlFor={id} className="text-[0.8125rem] font-medium text-ink">{label}</label>
      {hint ? <p className="text-xs text-ink-3">{hint}</p> : null}
      {children(id)}
    </div>
  );
}
