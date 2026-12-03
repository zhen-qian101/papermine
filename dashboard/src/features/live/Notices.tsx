// Banners of the live page: sign-in and Access problems, the runner being offline,
// lost connections, and the hub saving requests. Each says what happened and what
// fixes it.
import type { ReactNode } from "react";
import type { BudgetState, RunnerState } from "../../../shared/live.ts";
import { IconAbout, IconLock, IconWarning } from "../../components/icons.tsx";
import { cx } from "../../lib/cx.ts";
import { pdfLoginHref, type PdfAccess } from "../../lib/pdfAccess.ts";
import type { LiveApiError } from "./api.ts";
import { fmtAgo } from "./eta.ts";
import { useNow } from "./hooks.ts";

function Note({ tone, icon, children, action, className }: { tone: "warn" | "danger" | "info"; icon?: ReactNode; children: ReactNode; action?: ReactNode; className?: string }) {
  return (
    <div
      role="note"
      className={cx(
        "flex flex-wrap items-start gap-x-3 gap-y-2 rounded-lg border px-4 py-3 text-[0.8125rem] text-ink",
        tone === "warn" ? "border-warn-line bg-warn-soft" : tone === "danger" ? "border-line bg-danger-soft" : "border-line bg-subtle",
        className,
      )}
    >
      {icon ?? <IconWarning className={cx("mt-0.5 shrink-0", tone === "danger" ? "text-danger" : "text-warn")} />}
      <div className="min-w-0 flex-1">{children}</div>
      {action ? <div className="flex shrink-0 items-center gap-2">{action}</div> : null}
    </div>
  );
}

const ACCESS_PATHS = <><code className="font-mono text-xs">/api/live</code> and <code className="font-mono text-xs">/api/live/*</code></>;

/** Why the live API refused (or could not be reached), with the fix. Null when there is nothing to say. */
export function AccessNotice({ error, access, here, className }: { error: LiveApiError | null; access: PdfAccess; here: string; className?: string }) {
  const signIn = <a href={pdfLoginHref(here)} className="btn btn-primary"><IconLock size={14} /> Sign in</a>;
  if (error?.kind === "signed-out" || (!error && access.state === "signed-out")) {
    return (
      <Note tone="info" icon={<IconLock className="mt-0.5 shrink-0 text-ink-2" />} action={signIn} className={className}>
        <p className="font-semibold">Sign in to use live search</p>
        <p className="mt-0.5 text-ink-2">Live search runs glm on the owner's computer, so it sits behind the same Cloudflare Access sign-in as the private PDFs.</p>
      </Note>
    );
  }
  if (!error) return null;
  if (error.kind === "forbidden") {
    return (
      <Note tone="warn" action={access.state === "signed-in" ? undefined : signIn} className={className}>
        <p className="font-semibold">The live-search API refused the request (HTTP {error.status}).</p>
        <p className="mt-0.5 text-ink-2">
          {access.state === "signed-in"
            ? <>You are signed in for the PDFs, so the Cloudflare Access application most likely does not cover the live API yet. In Zero Trust, add {ACCESS_PATHS} to the paths of the papermine Access application, then reload this page.</>
            : <>Sign in first. If you are signed in and still see this, the Cloudflare Access application needs the paths {ACCESS_PATHS} as well (Zero Trust → Access → Applications).</>}
        </p>
      </Note>
    );
  }
  if (error.kind === "unavailable") {
    return (
      <Note tone="warn" className={className}>
        <p className="font-semibold">Live search is not configured on the server (HTTP 503).</p>
        <p className="mt-0.5 text-ink-2">
          The Worker could not check the Cloudflare Access sign-in or reach the live hub. Check that the Access application covers {ACCESS_PATHS} and that the Worker was deployed with the live hub.
          {error.message && error.message !== "HTTP 503" ? <> Server says: “{error.message.slice(0, 160)}”.</> : null}
        </p>
      </Note>
    );
  }
  if (error.kind === "not-deployed") {
    return (
      <Note tone="info" className={className}>
        <p className="font-semibold">Live search is not available on this site yet.</p>
        <p className="mt-0.5 text-ink-2">
          No live-search API answered at <code className="font-mono text-xs">/api/live</code>. It comes with the Worker update that adds the live hub. For local work, run{" "}
          <code className="font-mono text-xs">npm run cf:dev</code>, or <code className="font-mono text-xs">VITE_LIVE_MOCK=1 npm run dev</code> for a simulated search.
        </p>
      </Note>
    );
  }
  return null;
}

/** The runner (`pm live serve`) is the only thing that runs glm; without it searches just wait. */
export function RunnerNotice({ runner, className }: { runner: RunnerState | null; className?: string }) {
  const now = useNow(30_000, !!runner && !runner.online);
  if (!runner || runner.online) return null;
  return (
    <Note tone="warn" className={className}>
      <p className="font-semibold">The live-search runner on your computer is offline.</p>
      <p className="mt-0.5 text-ink-2">
        Start it with <code className="rounded bg-surface px-1 font-mono text-xs">./pm live serve</code>. You can still queue searches and digests; they start when it connects.
        {runner.last_seen ? <> Last seen {fmtAgo(runner.last_seen, now)}.</> : " It has never connected."}
      </p>
    </Note>
  );
}

/** Transient trouble reaching the hub: keep what is on screen and say when the next try is. */
export function ConnectionNotice({ error, retryAt, onRetry, className }: { error: LiveApiError | null; retryAt: number | null; onRetry: () => void; className?: string }) {
  const transient = !!error && (error.kind === "network" || error.kind === "server" || error.kind === "bad-request");
  const now = useNow(1000, transient);
  if (!transient) return null;
  const wait = retryAt ? Math.max(0, Math.ceil((retryAt - now) / 1000)) : null;
  return (
    <Note tone="warn" className={className} action={<button type="button" className="btn h-7" onClick={onRetry}>Retry now</button>}>
      <p>
        <span className="font-semibold">Connection lost, retrying{wait !== null ? <> in <span className="tnum">{wait} s</span></> : null}.</span>{" "}
        <span className="text-ink-2">Searches keep running on your computer; this page catches up when the connection is back.</span>
      </p>
    </Note>
  );
}

/** The hub passed its soft daily request limit: the runner and this page poll less until 00:00 UTC. */
export function BudgetNotice({ budget, className }: { budget: BudgetState | null | undefined; className?: string }) {
  if (!budget?.saver) return null;
  return (
    <Note tone="info" icon={<IconAbout className="mt-0.5 shrink-0 text-ink-2" />} className={className}>
      <p>Saving Cloudflare requests: updates slow down for the rest of the day (UTC).</p>
    </Note>
  );
}
