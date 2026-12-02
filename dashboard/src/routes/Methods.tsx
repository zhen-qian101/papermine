// /methods: how the papers attack the problem. A method family x pipeline stage grid
// (from the AI summaries), totals per family and per stage, and a usage leaderboard of
// frameworks/models and of named methods. Every count links into the filtered Library.
//   ?scope=all|relevant|core  &list=frameworks|methods  &fq=<leaderboard filter>
import { useMemo } from "react";
import { Link } from "react-router";
import { EmptyState, PageHeader, Section, StatTile } from "../components/index.ts";
import { useData } from "../data/index.ts";
import { fmtInt, fmtPct, plural } from "../lib/format.ts";
import { label, METHOD_FAMILY_LABEL, PIPELINE_STAGE_LABEL } from "../lib/labels.ts";
import { libraryHref, useParam } from "../lib/urlState.ts";
import { ControlBar, SearchField, Segmented, TextValue, useSetParams } from "../features/coverage/ui.tsx";
import { familyStageMatrix, parseScope, scopeMin, SCOPE_SCORES, usageLeaderboard, type Scope } from "../features/methods/model.ts";
import { FamilyStageHeatmap, Leaderboard, Marginal } from "../features/methods/parts.tsx";

const SCOPES: { value: Scope; label: string; title: string }[] = [
  { value: "all", label: "All (1–3)", title: "Every paper in the knowledge base" },
  { value: "relevant", label: "Relevant (2–3)", title: "Core and variant papers" },
  { value: "core", label: "Core (3)", title: "Core papers only" },
];

export default function Methods() {
  const kb = useData();
  const [scopeRaw, setScope] = useParam("scope");
  const [list] = useParam("list");
  const setParams = useSetParams();
  const [fq, setFq] = useParam("fq");
  const scope = parseScope(scopeRaw);
  const score = SCOPE_SCORES[scope];
  const papers = useMemo(() => kb.papers.filter((p) => p.judgment.score >= scopeMin(scope)), [kb, scope]);
  const matrix = useMemo(() => familyStageMatrix(papers), [papers]);
  const frameworks = useMemo(() => usageLeaderboard(papers, (p) => p.frameworks), [papers]);
  const methods = useMemo(() => usageLeaderboard(papers, (p) => p.methods), [papers]);
  const years = kb.years.slice(-2);
  const listKind = list === "methods" ? "method" : "framework";

  const topFamily = [...matrix.families].sort((a, b) => b.count - a.count)[0];
  const topStage = [...matrix.stages].filter((s) => s.key !== "__none").sort((a, b) => b.count - a.count)[0];

  return (
    <div className="page">
      <PageHeader
        title="Methods"
        lede="How the papers approach verification: the family of method each one uses, which pipeline stages it covers, and which models and frameworks show up most. Families and stages come from the AI-written full-paper summaries."
      />

      <ControlBar label="Scope">
        <Segmented label="Papers" value={scope} onChange={(v) => setScope(v === "all" ? null : v)} options={SCOPES} />
      </ControlBar>

      {papers.length === 0 ? (
        <EmptyState title="No papers in this scope">Choose a wider scope, or import more judgments.</EmptyState>
      ) : (
        <>
          <div className="mb-8 grid grid-cols-2 gap-3 md:grid-cols-4">
            <StatTile label="Papers in scope" value={fmtInt(papers.length)} hint={`${fmtInt(matrix.summarized)} with a summary (${fmtPct(matrix.summarized, papers.length)})`} to={libraryHref({ score })} />
            <StatTile label="Most common family" value={<TextValue>{topFamily ? label(METHOD_FAMILY_LABEL, topFamily.key) : "—"}</TextValue>} hint={topFamily ? plural(topFamily.count, "paper") : "No summaries yet"}
              to={topFamily ? libraryHref({ family: [topFamily.key], score }) : undefined} />
            <StatTile label="Most covered stage" value={<TextValue>{topStage ? label(PIPELINE_STAGE_LABEL, topStage.key) : "—"}</TextValue>} hint={topStage ? plural(topStage.count, "paper") : "No summaries yet"}
              to={topStage ? libraryHref({ stage: [topStage.key], score }) : undefined} />
            <StatTile label="Frameworks and models" value={fmtInt(frameworks.length)} hint={frameworks[0] ? `Top: ${frameworks[0].name}` : "None recorded"} />
          </div>

          <Section id="matrix" title="Method family × pipeline stage"
            description="Each summarized paper has one method family and one or more pipeline stages, so it appears once per stage it covers. Columns run along the verification pipeline, from claim detection to evaluation (hover a column for its full name); row labels show how many papers are in each family. Click a cell to list those papers.">
            {matrix.summarized === 0 ? (
              <EmptyState title="No summaries in this scope yet">
                Method families and pipeline stages are read from the full-paper summaries. Run <code className="font-mono">pm summarize</code> and re-export.
              </EmptyState>
            ) : (
              <>
                <FamilyStageHeatmap m={matrix} score={score} />
                <UnsummarizedNote n={matrix.unsummarized} total={matrix.inScope} score={score} />
                <div className="mt-6 grid gap-8 md:grid-cols-2">
                  <Marginal title="Papers per method family" items={matrix.families} kind="family" score={score} />
                  <Marginal title="Papers per pipeline stage" items={matrix.stages} kind="stage" score={score} />
                </div>
              </>
            )}
          </Section>

          <Section id="leaderboard" title={listKind === "framework" ? "Frameworks and models" : "Named methods"}
            description={listKind === "framework"
              ? "Models, toolkits and training frameworks named in the summaries or the judgments, ranked by how many papers use them. Spelling variants are merged."
              : "Prior systems the papers name as their method or baseline (for example ProgramFC or MultiVerS), ranked by how many papers mention them."}>
            <ControlBar label="Leaderboard options">
              <Segmented label="List" value={listKind === "framework" ? "frameworks" : "methods"} onChange={(v) => setParams({ list: v === "frameworks" ? null : v, fq: null })}
                options={[{ value: "frameworks", label: `Frameworks and models (${fmtInt(frameworks.length)})` }, { value: "methods", label: `Named methods (${fmtInt(methods.length)})` }]} />
              <SearchField className="w-full sm:w-60" label="Filter the list" placeholder="e.g. GPT-4o, Llama…" value={fq ?? ""} onChange={(v) => setFq(v || null)} pageSearch />
            </ControlBar>
            <Leaderboard key={listKind} rows={listKind === "framework" ? frameworks : methods} kind={listKind} years={years} score={score} query={fq ?? ""} />
          </Section>
        </>
      )}
    </div>
  );
}

function UnsummarizedNote({ n, total, score }: { n: number; total: number; score: number[] }) {
  if (n <= 0) return <p className="mt-3 text-xs text-ink-3">Every paper in this scope has a summary.</p>;
  return (
    <p className="mt-3 rounded-md border border-line bg-subtle px-3 py-2 text-xs text-ink-2">
      <span className="font-medium text-ink">{fmtInt(n)} of {plural(total, "paper")} in this scope {n === 1 ? "has" : "have"} no summary yet</span>{" "}
      and {n === 1 ? "is" : "are"} not counted in the grid (summaries are written for papers scored 2 or 3 once their PDF is fetched).{" "}
      <Link to={libraryHref({ summary: "no", score })} className="link">List the unsummarized papers</Link>
    </p>
  );
}
