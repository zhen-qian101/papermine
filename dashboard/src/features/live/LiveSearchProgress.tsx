// Progress card for one live search: headline and controls, stage stepper, figures
// (papers read, time left, relevant so far), the reading-order bar, the coverage
// estimate from the random batches, and the "Now" activity lines. Everything shown is
// measured by the runner; the only time-based values are elapsed counters and the
// ETA countdown between progress events. The 1 Hz clock lives in this card only.
import { useId, useState, type ReactNode } from "react";
import { Link } from "react-router";
import type { ControlAction, RunnerState, Search } from "../../../shared/live.ts";
import { ScoreMeter } from "../../components/ScoreBadge.tsx";
import { IconWarning } from "../../components/icons.tsx";
import { cx } from "../../lib/cx.ts";
import { fmtInt, plural } from "../../lib/format.ts";
import { SCORE_LABEL } from "../../lib/labels.ts";
import { fmtClock, fmtElapsed, fmtLeft, useSettledEta } from "./eta.ts";
import { useNow } from "./hooks.ts";
import { IconCheck, IconPause, IconPlay, IconRetry, IconStop, IconTrash } from "./icons.tsx";
import {
  controlButtons, CORPUS_PAPERS, coverageEstimate, etaHold, etaLeftMs, FULL_SWEEP_TEXT, holdSince, isFinished, isLost, isRunning, keptText, KIND_TEXT, lostErrorText, median,
  pctDone, PRIOR_BATCH_S, relevantCount, REQUESTED_TEXT, requestedNoteText, retryLine, SCREENING_TIME_LABEL, SCREENING_TIME_NOTE, screeningMs, searchAgainHref,
  stageSteps, targetBatches, type ControlIcon, type ControlRequest, type EtaHold, type SearchView, type StepState,
} from "./model.ts";
import type { ViewState } from "./store.ts";
import { PulseDot } from "./ui.tsx";

export interface LiveSearchProgressProps {
  vs: ViewState & { view: SearchView };
  runner: RunnerState | null;
  /** the hub's digest queue (GET /state): digests run before search batches */
  digests: { queued: number; running: number } | null;
  /** the hub saves requests (budget.saver): the runner polls every 15 s */
  saver: boolean;
  onControl: (action: ControlAction) => void;
  /** action in flight (button spinner) */
  busy: ControlAction | null;
  onReconnect: () => void;
  /** asks to delete the search (the page confirms first) */
  onDelete: () => void;
  className?: string;
}

export function LiveSearchProgress({ vs, runner, digests, saver, onControl, busy, onReconnect, onDelete, className }: LiveSearchProgressProps) {
  const headingId = useId();
  const { view } = vs;
  const { search } = view;
  const p = search.progress;
  const ticking = isRunning(search.status) || vs.retrying || !!view.activity.retry || !!view.activity.waitingSlot;
  const now = useNow(1000, ticking);
  const typical = median(view.activity.durations) ?? PRIOR_BATCH_S;
  const digestsBusy = !!digests && digests.queued + digests.running > 0;
  const scoring = search.status === "scoring";
  // nothing reads this search (runner offline, digests first, slot taken, no batch for long): the time left waits
  const hold = scoring
    ? etaHold({
      runnerOnline: runner?.online ?? true, waitingSlot: !!view.activity.waitingSlot, digestsBusy, reading: !!view.activity.current,
      sinceProgressMs: now - view.progressAt, typicalBatchS: typical,
    })
    : null;
  // on hold the time left stays where it had counted down to when the hold began
  const [heldAt, setHeldAt] = useState<number | null>(null);
  const heldSince = holdSince(heldAt, hold, { now, progressAt: view.progressAt, typicalBatchS: typical });
  if (heldSince !== heldAt) setHeldAt(heldSince);
  const etaMs = scoring ? etaLeftMs(search.mode, p, { typicalBatchS: typical, progressAt: view.progressAt, now, heldSince }) : null;
  const left = useSettledEta(etaMs, now, hold === null);
  const showFigures = !!p && p.total_batches > 0;

  return (
    <section aria-labelledby={headingId} className={cx("card px-4 py-4 sm:px-5", className)}>
      <header className="flex flex-wrap items-start gap-x-4 gap-y-2">
        <div className="min-w-0 flex-1">
          <h2 id={headingId} className="text-[0.9375rem] font-semibold leading-snug">{headline(view)}</h2>
          <p className="mt-0.5 max-w-[78ch] text-[0.8125rem] text-ink-2">{subline(view)}</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <ControlButtons search={search} requested={vs.requested?.action ?? null} busy={busy} onControl={onControl} />
        </div>
      </header>

      <StageStepper view={view} className="mt-4" />

      <div className={cx(vs.retrying && "opacity-60")}>
        {showFigures ? <Figures view={view} left={left} hold={hold} digests={digests} now={now} /> : null}
        {showFigures ? <ReadingOrderBar view={view} className="mt-4" /> : null}
        <CoverageLine view={view} />
        <ActivityLines view={view} runner={runner} digests={digests} now={now} typical={typical} />
      </div>

      {vs.requested ? <RequestedNote action={vs.requested.action} runnerOnline={runner?.online ?? true} saver={saver} /> : null}
      {vs.retrying ? <ConnectionNote retryAt={vs.retryAt} lastOkAt={vs.lastOkAt} now={now} onReconnect={onReconnect} /> : null}
      {isLost(search) ? <LostNote view={view} onDelete={onDelete} /> : search.status === "failed" ? <ErrorNote view={view} /> : null}

      <footer className="mt-4 flex flex-wrap items-center gap-x-4 gap-y-1 border-t border-line pt-3 text-xs text-ink-2">
        <span>
          Runs on your computer (<code className="font-mono text-[0.6875rem]">pm live serve</code>) with one glm slot shared by every papermine job; closing this tab does not stop it.
        </span>
        <span className="text-ink-3">glm-5.3-flash · thinking: max</span>
      </footer>
    </section>
  );
}

// ---------------------------------------------------------------- copy

function headline(view: SearchView): string {
  const { search } = view;
  const p = search.progress;
  const pct = pctDone(search.mode, p);
  const n = relevantCount(p);
  if (isLost(search)) return "The runner lost this search";
  switch (search.status) {
    case "queued": return "Queued";
    case "keyword": return "Finding keyword matches";
    case "drafting": return "glm is drafting the topic spec";
    case "review": return "Review the topic spec, then start";
    case "planning": return "Planning the reading order";
    case "scoring": return search.mode === "quick" ? "Quick search: glm is reading the best candidates" : "Full screening: glm is reading every paper";
    case "paused": return `Paused at ${pct}%`;
    case "stopped": return `Stopped at ${pct}%`;
    case "done": return search.mode === "quick" ? `Quick search done: ${plural(n, "relevant paper")}` : `Full screening done: ${plural(n, "relevant paper")}`;
    case "failed": return "Stopped by an error";
  }
}

function subline(view: SearchView): ReactNode {
  const { search } = view;
  const p = search.progress;
  const total = p?.total_papers || CORPUS_PAPERS;
  const unread = p ? Math.max(0, p.total_papers - p.read_papers) : null;
  const took = screeningMs(search);
  if (isLost(search)) return "Search again starts a new search with the same words and mode. This one keeps its results until you delete it.";
  switch (search.status) {
    case "queued": return "The runner on your computer picks it up at its next poll. glm takes one request at a time, so it may wait for other work first.";
    case "keyword": return "Instant keyword search (BM25) over titles and abstracts. Keyword matches only order the reading queue; glm decides relevance.";
    case "drafting": return <>glm is turning “{search.query}” into a topic spec: variants, a guard, a 0–3 rubric and search phrases. Usually about 25 s.</>;
    case "review": return `A full screening reads all ${fmtInt(total)} papers, ${FULL_SWEEP_TEXT} at 1 glm slot. Check the spec below, edit what glm got wrong, then start.`;
    case "planning": return "The corpus is ordered by the spec's search phrases. Every paper stays in the queue; the order only decides which papers glm reads first.";
    case "scoring": return search.mode === "quick"
      ? "glm reads the first batches of the queue (best keyword candidates first) and scores each paper 0–3. Results appear below as batches finish."
      : "glm reads every paper's title and abstract in queue order and scores it 0–3. Results appear below as batches finish.";
    case "paused": return "glm is not reading for this search. Results so far stay below; Resume continues where it stopped.";
    case "stopped": return unread !== null
      ? `${fmtInt(unread)} papers were not read, so they have no score yet. Unread is not irrelevant. Results so far are kept.`
      : "Results so far are kept.";
    case "done": return search.mode === "quick"
      ? <>glm read {fmtInt(p?.read_papers ?? 0)} of {fmtInt(total)} papers (the best keyword candidates). <span className="font-medium text-ink">Unread papers are not judged.</span></>
      : `glm read all ${fmtInt(p?.read_papers ?? total)} papers${took ? ` in ${fmtElapsed(took)}` : ""}.`;
    case "failed": return "Results so far are kept. Retry resumes at the first unfinished batch.";
  }
}

// ---------------------------------------------------------------- controls

const CONTROL_ICON: Record<ControlIcon, ReactNode> = {
  pause: <IconPause size={14} />, play: <IconPlay size={14} />, stop: <IconStop size={14} />, retry: <IconRetry size={14} />,
};

function ControlButtons({ search, requested, busy, onControl }: {
  search: Search; requested: ControlRequest["action"] | null; busy: ControlAction | null; onControl: (a: ControlAction) => void;
}) {
  return (
    <>
      {controlButtons(search).map((b) => (
        <button
          key={b.action}
          type="button"
          className={cx("btn", b.primary && "btn-primary")}
          onClick={() => onControl(b.action)}
          disabled={busy !== null || requested === b.action}
          title={b.title}
        >
          {CONTROL_ICON[b.icon]} {requested === b.action ? `${REQUESTED_TEXT[b.action]}…` : b.label}
        </button>
      ))}
    </>
  );
}

// ---------------------------------------------------------------- stepper

const STATE_TEXT: Record<StepState, string> = {
  todo: "not started", queued: "queued", active: "in progress", waiting: "waiting for you", done: "done", paused: "paused", error: "stopped by an error",
};

export function StageStepper({ view, className }: { view: SearchView; className?: string }) {
  const list = stageSteps(view);
  const found = list.findIndex((s) => s.state === "active" || s.state === "queued" || s.state === "waiting" || s.state === "paused" || s.state === "error");
  const current = found === -1 ? list.length - 1 : found;
  return (
    <ol className={cx("flex items-start", className)} aria-label="Search steps">
      {list.map((s, i) => {
        const isCurrent = i === current;
        return (
          <li key={s.key} className={cx("flex min-w-0 items-start", i < list.length - 1 && "flex-1")} aria-current={isCurrent && found !== -1 ? "step" : undefined}>
            <div className="flex min-w-0 items-start gap-2">
              <StepDot state={s.state} n={i + 1} />
              <div className={cx("min-w-0 leading-tight", !isCurrent && "hidden sm:block")}>
                <p className={cx("truncate text-[0.8125rem]", s.state === "todo" ? "text-ink-3" : "font-medium text-ink")}>
                  {s.label}<span className="sr-only">, {STATE_TEXT[s.state]}</span>
                </p>
                {s.note ? <p className="tnum mt-0.5 truncate text-xs text-ink-2">{s.note}</p> : null}
              </div>
            </div>
            {i < list.length - 1 ? <span aria-hidden="true" className={cx("mx-3 mt-2.5 h-px min-w-4 flex-1", s.state === "done" ? "bg-accent" : "bg-line-2")} /> : null}
          </li>
        );
      })}
    </ol>
  );
}

function StepDot({ state, n }: { state: StepState; n: number }) {
  const base = "flex h-5 w-5 shrink-0 items-center justify-center rounded-full text-2xs font-semibold";
  if (state === "done") return <span aria-hidden="true" className={cx(base, "bg-accent text-accent-ink")}><IconCheck size={12} strokeWidth={2} /></span>;
  if (state === "active") return <span aria-hidden="true" className={cx(base, "border-2 border-accent")}><span className="pm-pulse h-2 w-2 rounded-full bg-accent" /></span>;
  if (state === "waiting") return <span aria-hidden="true" className={cx(base, "border-2 border-accent text-accent")}>{n}</span>;
  if (state === "queued") return <span aria-hidden="true" className={cx(base, "border-2 border-dashed border-accent text-accent")}>{n}</span>;
  if (state === "paused") return <span aria-hidden="true" className={cx(base, "border-2 border-warn text-warn")}><IconPause size={10} strokeWidth={2.2} /></span>;
  if (state === "error") return <span aria-hidden="true" className={cx(base, "border-2 border-danger text-danger")}>!</span>;
  return <span aria-hidden="true" className={cx(base, "border border-line-2 text-ink-3")}>{n}</span>;
}

// ---------------------------------------------------------------- figures

/** Why the time left does not count down (shown under it). */
function holdText(hold: EtaHold, digests: { queued: number; running: number } | null, sinceMs: number): string {
  switch (hold) {
    case "offline": return "on hold: the runner on your computer is offline";
    case "slot": return "on hold: another papermine process is using glm";
    case "digests": return `on hold: glm writes ${plural((digests?.queued ?? 0) + (digests?.running ?? 0), "digest")} first`;
    case "stalled": return `no batch finished for ${fmtElapsed(sinceMs)}; the estimate waits for the next one`;
  }
}

function Figures({ view, left, hold, digests, now }: {
  view: SearchView; left: number | null; hold: EtaHold | null; digests: { queued: number; running: number } | null; now: number;
}) {
  const { search } = view;
  const p = search.progress;
  if (!p) return null;
  const target = targetBatches(search.mode, p);
  const quickPass = search.mode === "quick" && p.quick_batches !== null;
  const n = relevantCount(p);
  const running = search.status === "scoring";
  const tookMs = screeningMs(search);
  return (
    <dl className="mt-4 grid gap-x-6 gap-y-3 sm:grid-cols-3">
      <Figure label={quickPass ? "Quick pass read" : "Papers read"} value={`${pctDone(search.mode, p)}%`}>
        <span className="tnum">{fmtInt(p.done_batches)} of {fmtInt(target)}</span> batches ·{" "}
        <span className="tnum">{fmtInt(p.read_papers)}</span> of <span className="tnum">{fmtInt(p.total_papers)}</span> papers
        {p.failed_batches ? <span className="text-danger"> · {plural(p.failed_batches, "batch", "batches")} failed</span> : null}
      </Figure>
      <Figure
        label={search.status === "done" ? SCREENING_TIME_LABEL : "Time left"}
        value={running ? (left === null ? "Estimating…" : fmtLeft(left).replace(/^about /, "~")) : search.status === "done" && tookMs ? fmtElapsed(tookMs) : "—"}
      >
        {running && left !== null && hold ? (
          <span>{holdText(hold, digests, now - view.progressAt)}</span>
        ) : running && left !== null ? (
          <span>
            done around <span className="tnum">{fmtClock(now + left)}</span> ·{" "}
            {p.eta_s !== null ? <>measured{p.rate_batches_per_min ? <> ({p.rate_batches_per_min.toFixed(1)} batches/min)</> : null}</> : <>estimate: ~{PRIOR_BATCH_S} s per batch at 1 glm slot</>}
          </span>
        ) : search.status === "done" ? SCREENING_TIME_NOTE : search.status === "paused" ? "paused" : null}
      </Figure>
      <Figure label={search.status === "done" ? "Relevant papers found" : "Relevant so far"} value={fmtInt(n)}>
        <ScoreSplit relevant={p.relevant} />
      </Figure>
    </dl>
  );
}

function Figure({ label, value, children }: { label: string; value: ReactNode; children?: ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-xs text-ink-2">{label}</dt>
      {/* tabular digits on purpose: the value changes while you read it and must not wobble */}
      <dd className="tnum mt-1 text-[1.375rem] font-semibold leading-none tracking-[-0.02em] text-ink">{value}</dd>
      {children ? <dd className="mt-1.5 text-xs text-ink-2">{children}</dd> : null}
    </div>
  );
}

/** Thin segmented bar of relevant papers by score (3, 2, 1), with a text legend. */
export function ScoreSplit({ relevant }: { relevant: { "1": number; "2": number; "3": number } }) {
  const parts = ([3, 2, 1] as const).map((s) => ({ s, n: relevant[String(s) as "1" | "2" | "3"] ?? 0 }));
  const total = parts.reduce((a, p) => a + p.n, 0);
  return (
    <span className="block">
      <span className="flex h-2 gap-[2px]" aria-hidden="true">
        {total ? parts.filter((p) => p.n > 0).map((p) => (
          <span key={p.s} className="h-full rounded-full" style={{ flexGrow: p.n, flexBasis: 0, minWidth: 4, background: `var(--score-${p.s})` }} />
        )) : <span className="h-full flex-1 rounded-full bg-[var(--seq-1)]" />}
      </span>
      <span className="mt-1.5 flex flex-wrap gap-x-3 gap-y-0.5">
        {parts.map((p) => (
          <span key={p.s} className="inline-flex items-center gap-1">
            <ScoreMeter score={p.s} size="sm" />
            <span className="tnum font-medium text-ink">{fmtInt(p.n)}</span>
            <span>{SCORE_LABEL[p.s].toLowerCase()}</span>
          </span>
        ))}
      </span>
    </span>
  );
}

// ---------------------------------------------------------------- reading-order bar

/**
 * Batches in the order glm reads them. The order comes from keyword ranking of the
 * spec's search phrases, so the bar shows reading progress, not relevance: the first
 * segment is the quick pass (best keyword candidates first), the second the rest of
 * the corpus. Batches finish in order, so the done count is the reading frontier.
 */
export function ReadingOrderBar({ view, className }: { view: SearchView; className?: string }) {
  const { search, plan } = view;
  const p = search.progress;
  if (!p) return null;
  const total = p.total_batches;
  const done = p.done_batches + p.failed_batches;
  const q = Math.min(total, p.quick_batches ?? plan?.quick_batches ?? 0);
  const quickOnly = search.mode === "quick";
  const segs = q > 0 && q < total
    ? [
      // short labels: the quick pass is a narrow segment, and the line above explains the order
      { label: quickOnly ? "Quick pass" : "Best keyword candidates", from: 1, to: q, muted: false },
      { label: quickOnly ? "Rest of the corpus: not read in a quick search" : "Rest of the corpus", from: q + 1, to: total, muted: quickOnly },
    ]
    : [{ label: "All batches", from: 1, to: total, muted: false }];
  const pct = pctDone(search.mode, p);
  return (
    <div className={className}>
      <p className="mb-1.5 flex flex-wrap items-baseline gap-x-2 text-xs">
        <span className="font-medium text-ink">Reading order</span>
        <span className="text-ink-3">The order comes from keyword ranking and only decides what glm reads first. It is not a relevance score.</span>
      </p>
      <div
        role="progressbar"
        aria-label="Batches read, in reading order"
        aria-valuemin={0}
        aria-valuemax={targetBatches(search.mode, p)}
        aria-valuenow={Math.min(done, targetBatches(search.mode, p))}
        aria-valuetext={`${fmtInt(p.done_batches)} of ${fmtInt(targetBatches(search.mode, p))} batches, ${pct} percent. ${fmtInt(p.read_papers)} of ${fmtInt(p.total_papers)} papers read.`}
        className="flex gap-[2px]"
      >
        {segs.map((w) => {
          const size = w.to - w.from + 1;
          const doneIn = Math.max(0, Math.min(size, done - (w.from - 1)));
          return (
            // quick pass is a small share of all batches: give it a readable minimum width
            <div key={w.label} className="min-w-0" style={{ flexGrow: size, flexBasis: 0, minWidth: segs.length > 1 && w.from === 1 ? "22%" : undefined }}>
              <div className={cx("h-2 overflow-hidden rounded-full", w.muted ? "border border-dashed border-line-2 bg-transparent" : "bg-[var(--seq-1)]")}>
                <div className="h-full rounded-full bg-accent" style={{ width: `${(100 * doneIn) / size}%`, minWidth: doneIn ? 4 : 0 }} />
              </div>
              <p className="mt-1 truncate text-2xs text-ink-2" title={`${w.label}: batches ${w.from}–${w.to}, ${fmtInt(doneIn)} of ${fmtInt(size)} read`}>
                {w.label} <span className="tnum text-ink-3">{fmtInt(doneIn)}/{fmtInt(size)}</span>
              </p>
            </div>
          );
        })}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- coverage

/**
 * How many relevant papers the unread papers probably still hold, from the fully random
 * batches only (a sample of the papers not read before them), with the papers found as
 * the floor. Never ~100% while many papers are unread: unread is not irrelevant.
 */
function CoverageLine({ view }: { view: SearchView }) {
  const p = view.search.progress;
  const c = coverageEstimate(p);
  if (!p || !c) {
    if (p && p.total_batches > 0 && view.search.mode === "full" && p.done_batches > 0) {
      return <p className="mt-3 text-xs text-ink-3">Coverage estimate: appears after the first fully random batch (1 batch in 10 is drawn at random from the papers not read yet).</p>;
    }
    return null;
  }
  // glm read every paper: the papers found are all there is, nothing left to estimate
  if (c.unread === 0) return null;
  const sample = <>In the fully random batches (drawn from the papers not read yet) glm found </>;
  const small = c.n < 300 ? <span className="text-ink-3"> Small sample: a rough figure.</span> : null;
  if (c.k === 0) {
    // no hit in the sample: only an upper bound is meaningful
    return (
      <p className="mt-3 max-w-[90ch] text-xs text-ink-2">
        <span className="font-medium text-ink">Coverage estimate.</span>{" "}
        {sample}no relevant paper among <span className="tnum">{fmtInt(c.n)}</span> read, so the{" "}
        <span className="tnum">{fmtInt(c.unread)}</span> unread papers probably hold fewer than{" "}
        <span className="tnum font-medium text-ink">{fmtInt(c.tail.high)}</span> more relevant papers (95% bound).
        {c.found > 0 ? <> The <span className="tnum">{fmtInt(c.found)}</span> found so far are at least <span className="tnum">{c.share.low}%</span> of the relevant papers.</> : null}
        {small}
      </p>
    );
  }
  return (
    <p className="mt-3 max-w-[90ch] text-xs text-ink-2">
      <span className="font-medium text-ink">Coverage estimate.</span>{" "}
      {sample}<span className="tnum font-medium text-ink">{fmtInt(c.k)}</span> relevant papers among <span className="tnum">{fmtInt(c.n)}</span> read. At that rate the{" "}
      <span className="tnum">{fmtInt(c.unread)}</span> unread papers hold about <span className="tnum font-medium text-ink">{fmtInt(c.tail.est)}</span> more
      {" "}(95% range <span className="tnum">{fmtInt(c.tail.low)}–{fmtInt(c.tail.high)}</span>), so the corpus holds about{" "}
      <span className="tnum">{fmtInt(c.total.est)}</span> relevant papers (<span className="tnum">{fmtInt(c.total.low)}–{fmtInt(c.total.high)}</span>).
      {c.found > 0 ? <> The <span className="tnum">{fmtInt(c.found)}</span> found so far are about <span className="tnum font-medium text-ink">{c.share.est}%</span> of them (<span className="tnum">{c.share.low}–{c.share.high}%</span>).</> : null}
      {small}
    </p>
  );
}

// ---------------------------------------------------------------- activity

function ActivityLines({ view, runner, digests, now, typical }: {
  view: SearchView; runner: RunnerState | null; digests: { queued: number; running: number } | null; now: number; typical: number;
}) {
  const { search, activity: a } = view;
  const digestCount = (digests?.queued ?? 0) + (digests?.running ?? 0);
  const s = search.status;
  const lines: ReactNode[] = [];
  const offline = runner !== null && !runner.online;

  if (offline && (isRunning(s) || s === "review")) {
    lines.push(
      <Line key="offline" icon={<IconWarning size={14} className="shrink-0 text-warn" />}>
        The runner on your computer is offline, so nothing moves until it starts again (<code className="font-mono text-[0.6875rem]">./pm live serve</code>).
      </Line>,
    );
  }
  if (a.waitingSlot && isRunning(s)) {
    const waited = now - a.waitingSlot.at + a.waitingSlot.seconds * 1000;
    lines.push(
      <Line key="slot" icon={<IconPause size={14} className="shrink-0 text-warn" />}>
        Waiting for the shared glm slot: another papermine process is using glm (one request at a time).{" "}
        <span className="tnum text-ink-2">Waited {fmtElapsed(waited)}.</span>
      </Line>,
    );
  }
  if (s === "queued" && !offline) {
    lines.push(
      <Line key="queued" icon={<PulseDot />}>
        {runner?.busy ? "Waiting for the shared glm slot: the runner is busy with another search or a digest." : "Waiting for the runner to pick it up."}
      </Line>,
    );
  }
  if (s === "keyword") lines.push(<Line key="kw" icon={<PulseDot />}>Searching titles and abstracts for the words you typed · usually 2–5 s</Line>);
  if (s === "drafting" && !a.waitingSlot) lines.push(<Line key="dr" icon={<PulseDot />}>glm is thinking (think=max) · usually about 25 s</Line>);
  if (s === "planning") lines.push(<Line key="pl" icon={<PulseDot />}>Ordering all papers by the spec's search phrases (no glm call) · a few seconds</Line>);

  if (s === "scoring") {
    const target = targetBatches(search.mode, search.progress);
    if (a.retry) {
      const r = retryLine(a.retry, now);
      lines.push(
        <Line key="retry" icon={<IconWarning size={14} className="shrink-0 text-warn" />}>
          Batch <span className="tnum">{fmtInt(a.retry.batch_no)}</span>: {r.reason},{" "}
          <span className="font-medium text-warn">{r.waitS > 0 ? <>retrying in <span className="tnum">{r.waitS} s</span></> : "retrying now"}</span>
          <span className="text-ink-2"> · try {r.tryNo}</span>
        </Line>,
      );
    } else if (a.current && !a.waitingSlot && !offline) {
      const t = now - a.current.at;
      lines.push(
        <li key="cur" className="flex min-w-0 items-center gap-2 text-[0.8125rem] text-ink">
          <PulseDot />
          <span className="min-w-0 flex-1 truncate">
            <span className="text-ink-2">glm is reading </span>batch <span className="tnum">{fmtInt(a.current.batch_no)}</span> of <span className="tnum">{fmtInt(target)}</span>
            <span className="text-ink-2"> · {fmtInt(a.current.n)} {KIND_TEXT[a.current.kind] ?? "papers"}</span>
          </span>
          <SlotMeter elapsed={t} expected={typical * 1000} />
        </li>,
      );
    } else if (!a.waitingSlot && !offline && search.progress) {
      // no batch_started seen: glm may be busy elsewhere, so say what comes next, not that it reads
      const next = <>batch <span className="tnum">{fmtInt(Math.min(target, search.progress.done_batches + 1))}</span> of <span className="tnum">{fmtInt(target)}</span></>;
      lines.push(digestCount > 0
        ? <Line key="next" icon={<IconPause size={14} className="shrink-0 text-warn" />}>Waiting for glm: {plural(digestCount, "digest")} first (digests come before search batches). Then {next}.</Line>
        : <Line key="next" icon={<PulseDot />}>Next: {next}</Line>);
    }
  }
  if (a.lastDone && (s === "scoring" || s === "paused")) {
    lines.push(
      <Line key="last" icon={<IconCheck size={14} className="shrink-0 text-ok" />} muted>
        Last: batch <span className="tnum">{fmtInt(a.lastDone.batch_no)}</span> ·{" "}
        <span className="tnum font-medium text-ink">{plural(a.lastDone.hits, "relevant paper")}</span>
        {a.lastDone.core ? <> ({fmtInt(a.lastDone.core)} core)</> : null} of <span className="tnum">{fmtInt(a.lastDone.n)}</span> · <span className="tnum">{fmtElapsed(a.lastDone.seconds * 1000)}</span>
      </Line>,
    );
  }
  if (a.failed.length && !isFinished(s)) {
    lines.push(
      <Line key="failed" icon={<IconWarning size={14} className="shrink-0 text-danger" />}>
        {plural(a.failed.length, "batch", "batches")} failed ({a.failed.map((f) => fmtInt(f.batch_no)).join(", ")}); their papers have no score yet and are retried at the end.
      </Line>,
    );
  }
  if (a.message && !isFinished(s)) lines.push(<Line key="msg" icon={<span aria-hidden="true" className="h-2 w-2 shrink-0" />} muted>{a.message}</Line>);

  if (!lines.length) return null;
  return (
    <div className="mt-4">
      <p className="text-2xs font-medium text-ink-3">Now</p>
      <ul className="mt-1 grid gap-1">{lines}</ul>
    </div>
  );
}

function Line({ icon, children, muted }: { icon: ReactNode; children: ReactNode; muted?: boolean }) {
  return (
    <li className={cx("flex min-w-0 items-start gap-2 text-[0.8125rem]", muted ? "text-ink-2" : "text-ink")}>
      <span className="mt-[3px] flex shrink-0 items-center">{icon}</span>
      <span className="min-w-0">{children}</span>
    </li>
  );
}

/** Elapsed time against the typical batch time. Past 1.5x it says so instead of pretending. */
function SlotMeter({ elapsed, expected }: { elapsed: number; expected: number }) {
  const frac = Math.min(1, elapsed / expected);
  const slow = elapsed > 1.5 * expected;
  return (
    <span className="flex shrink-0 items-center gap-2" title={`Typical batch: ${fmtElapsed(expected)} (1 glm slot, think=max)`}>
      <span aria-hidden="true" className="hidden h-1.5 w-12 overflow-hidden rounded-full bg-[var(--seq-1)] sm:block">
        <span className="block h-full rounded-full bg-accent" style={{ width: `${frac * 100}%` }} />
      </span>
      <span className={cx("tnum w-16 text-right text-xs", slow ? "text-warn" : "text-ink-3")}>{slow ? `slow ${fmtElapsed(elapsed)}` : fmtElapsed(elapsed)}</span>
    </span>
  );
}

// ---------------------------------------------------------------- notes

function RequestedNote({ action, runnerOnline, saver }: { action: ControlRequest["action"]; runnerOnline: boolean; saver: boolean }) {
  return (
    <p role="note" className="mt-3 flex items-center gap-2 rounded-md border border-line bg-subtle px-3 py-2 text-[0.8125rem] text-ink-2">
      <PulseDot />
      <span>{requestedNoteText(action, runnerOnline, saver)}</span>
    </p>
  );
}

function ConnectionNote({ retryAt, lastOkAt, now, onReconnect }: { retryAt: number | null; lastOkAt: number | null; now: number; onReconnect: () => void }) {
  return (
    <div role="note" className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-1 rounded-md border border-warn-line bg-warn-soft px-3 py-2 text-[0.8125rem] text-ink">
      <IconWarning className="shrink-0 text-warn" />
      <p className="min-w-0 flex-1">
        <span className="font-semibold">Connection lost, retrying{retryAt ? <> in <span className="tnum">{Math.max(0, Math.ceil((retryAt - now) / 1000))} s</span></> : null}.</span>{" "}
        The search keeps running on your computer.{lastOkAt ? <> Last update <span className="tnum">{fmtElapsed(now - lastOkAt)}</span> ago; the figures above are from then.</> : null}
      </p>
      <button type="button" className="btn h-7" onClick={onReconnect}>Retry now</button>
    </div>
  );
}

function ErrorNote({ view }: { view: SearchView }) {
  return (
    <div role="note" className="mt-3 flex items-start gap-x-3 rounded-md border border-line bg-danger-soft px-3 py-2 text-[0.8125rem] text-ink">
      <IconWarning className="mt-0.5 shrink-0 text-danger" />
      <div className="min-w-0 flex-1">
        <p><span className="font-semibold">The runner stopped this search:</span> {view.search.error || view.activity.message || "no reason was given."}</p>
        <p className="mt-0.5 text-ink-2">{keptText(view.search.progress)}</p>
      </div>
    </div>
  );
}

/** The runner has no record of this search (docs/live-search.md, lost searches): no Retry; a new search with the same words, or Delete. */
function LostNote({ view, onDelete }: { view: SearchView; onDelete: () => void }) {
  const { search } = view;
  // Icon and text stay side by side; on a narrow screen the buttons wrap below them
  // (the text keeps at least 16rem instead of being squeezed beside the buttons).
  return (
    <div role="note" className="mt-3 flex flex-wrap items-start gap-x-3 gap-y-2 rounded-md border border-line bg-danger-soft px-3 py-2 text-[0.8125rem] text-ink">
      <div className="flex min-w-0 flex-1 basis-64 items-start gap-x-3">
        <IconWarning className="mt-0.5 shrink-0 text-danger" />
        <div className="min-w-0">
          <p>{lostErrorText(search)}</p>
          <p className="mt-0.5 text-ink-2">{keptText(search.progress)}</p>
        </div>
      </div>
      <div className="flex shrink-0 flex-wrap items-center gap-2">
        <Link to={searchAgainHref(search)} className="btn btn-primary h-7" title="A new search with the same words and mode">
          <IconRetry size={14} /> Search again
        </Link>
        <button type="button" className="btn h-7" onClick={onDelete} title="Delete this search and its results (digests are kept)">
          <IconTrash size={14} /> Delete
        </button>
      </div>
    </div>
  );
}
