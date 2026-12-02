// /paper/:id — the full-page, shareable view of one paper (ids are URL-encoded,
// see paperHref()). The body is the same PaperDetail used in the drawer.
import { lazy, Suspense } from "react";
import { Link, useParams } from "react-router";
import { EmptyState } from "../components/index.ts";
import { useData } from "../data/index.ts";
import { libraryHref } from "../lib/urlState.ts";

const PaperDetail = lazy(() => import("../features/paper/PaperDetail.tsx"));

export default function Paper() {
  const { id = "" } = useParams();
  const kb = useData();
  const paper = kb.paperById.get(id);
  if (!paper) {
    const screened = kb.screeningById.get(id);
    return (
      <div className="page">
        <title>Paper not found · papermine</title>
        <h1 className="page-title">Paper not found</h1>
        <EmptyState className="mt-6" title="This paper is not in the snapshot" action={<Link className="btn" to="/library">Browse the library</Link>}>
          No paper with id <span className="id">{id}</span> is in this snapshot.
          {screened ? (
            <> It was screened ({screened.title}) but its final relevance score is {screened.score ?? "not set"}, so it is listed only in the screening audit on the <Link className="link" to="/coverage">Coverage</Link> page.</>
          ) : null}
        </EmptyState>
      </div>
    );
  }
  return (
    // same outer frame as every other page (left edges line up); the reading column is capped inside it
    <div className="page"><div className="max-w-[900px]">
      <title>{`${paper.title} · papermine`}</title>
      <nav aria-label="Breadcrumb" className="mb-4 flex min-w-0 items-center gap-1.5 text-xs text-ink-3">
        <Link to="/library" className="hover:text-ink">Library</Link>
        <span aria-hidden="true">/</span>
        <Link to={libraryHref({ venue: [paper.venue_key] })} className="hover:text-ink">{kb.venueByKey.get(paper.venue_key)?.label ?? paper.venue}</Link>
        <span aria-hidden="true">/</span>
        <span className="id truncate">{paper.id}</span>
      </nav>
      <Suspense fallback={<p className="text-sm text-ink-2" role="status">Loading paper…</p>}>
        <PaperDetail paper={paper} mode="page" />
      </Suspense>
    </div></div>
  );
}
