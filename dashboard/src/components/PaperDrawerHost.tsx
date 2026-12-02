// Renders the paper drawer whenever the URL has ?sel=<paper id>, on any page.
// The drawer body is E1's PaperDetail (lazy-loaded so it stays out of the entry chunk).
import { lazy, Suspense } from "react";
import { Link } from "react-router";
import { useData } from "../data/index.ts";
import { paperHref, usePaperSelection, workHref } from "../lib/urlState.ts";
import { Drawer } from "./Overlay.tsx";
import { EmptyState, PinButton } from "./Layout.tsx";
import { IconExpand } from "./icons.tsx";

const PaperDetail = lazy(() => import("../features/paper/PaperDetail.tsx"));

export function PaperDrawerHost() {
  const kb = useData();
  const { selected, close } = usePaperSelection();
  if (!selected) return null;
  const paper = kb.paperById.get(selected);
  // a hand-made or stale link may carry a foundation key or a screened-out paper id
  const work = paper ? undefined : kb.workByKey.get(selected);
  const screened = paper || work ? undefined : kb.screeningById.get(selected);
  return (
    <Drawer
      open
      onClose={close}
      label={paper ? `Paper: ${paper.title}` : "Paper not found"}
      title={paper ? <span className="id">{paper.id}</span> : null}
      actions={paper ? (
        <>
          <PinButton id={paper.id} />
          <Link to={paperHref(paper.id)} className="btn btn-ghost" title="Open as a full page (shareable link)">
            <IconExpand />
            <span className="hidden sm:inline">Full page</span>
          </Link>
        </>
      ) : null}
    >
      {paper ? (
        <Suspense fallback={<p className="p-6 text-sm text-ink-2">Loading paper…</p>}>
          <PaperDetail paper={paper} mode="drawer" />
        </Suspense>
      ) : (
        <div className="p-6">
          {work ? (
            <EmptyState title="This is a foundation work, not a knowledge-base paper"
              action={<Link className="btn" to={workHref(work.key)}>Open it in Foundations</Link>}>
              {work.title}
            </EmptyState>
          ) : (
            <EmptyState title="This paper is not in the current snapshot"
              action={screened ? <Link className="btn" to={`/coverage?q=${encodeURIComponent(screened.title)}`}>Find it in the screening audit</Link> : undefined}>
              No paper with id <span className="id">{selected}</span> was exported.{" "}
              {screened ? `It was screened, but its final relevance score is ${screened.score ?? "not set"}.` : "It may have been re-scored below 1 or removed."} Close this panel to continue.
            </EmptyState>
          )}
        </div>
      )}
    </Drawer>
  );
}
