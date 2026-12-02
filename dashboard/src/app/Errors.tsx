// Root error screen (data failed to load) and per-route error panel (a page crashed).
import { isRouteErrorResponse, Link, useRouteError } from "react-router";
import { IconWarning } from "../components/icons.tsx";
import { DataError } from "../data/index.ts";

function describe(error: unknown): { title: string; message: string; hint?: string; file?: string } {
  if (error instanceof DataError) {
    return { title: "The dashboard data could not be loaded", message: error.message, hint: error.hint || undefined, file: error.file };
  }
  if (isRouteErrorResponse(error)) {
    return { title: error.status === 404 ? "Page not found" : `Request failed (${error.status})`, message: String(error.statusText || error.data || "") };
  }
  if (error instanceof Error) return { title: "Something went wrong", message: error.message };
  return { title: "Something went wrong", message: String(error) };
}

/** Full-screen error for the root route: no data, so no shell. */
export function RootError() {
  const error = useRouteError();
  const d = describe(error);
  return (
    <div className="flex min-h-dvh items-center justify-center bg-canvas px-4 py-10">
      <div className="w-full max-w-xl rounded-xl border border-line bg-surface p-6 sm:p-8">
        <div className="flex items-center gap-2 text-danger"><IconWarning /><span className="text-sm font-medium">papermine</span></div>
        <h1 className="mt-3 text-xl font-semibold tracking-[-0.01em]">{d.title}</h1>
        <p className="mt-2 text-sm text-ink-2">{d.message}</p>
        {d.hint ? <p className="mt-3 rounded-md bg-subtle px-3 py-2 text-[0.8125rem] text-ink">{d.hint}</p> : null}
        <div className="mt-5 flex gap-2">
          <button type="button" className="btn btn-primary" onClick={() => window.location.reload()}>Reload</button>
          {d.file ? <a className="btn" href={`${import.meta.env.BASE_URL}data/${d.file}`} target="_blank" rel="noopener noreferrer">Open {d.file}</a> : null}
        </div>
      </div>
    </div>
  );
}

/** Error panel inside the shell when one page throws; the rest of the app keeps working. */
export function RouteError() {
  const error = useRouteError();
  const d = describe(error);
  if (error instanceof Error) console.error(error);
  return (
    <div className="page">
      <div className="max-w-2xl rounded-lg border border-line bg-surface p-6">
        <div className="flex items-center gap-2 text-danger"><IconWarning /><h1 className="text-base font-semibold text-ink">This page failed to render</h1></div>
        <p className="mt-2 text-sm text-ink-2">{d.message || d.title}</p>
        <div className="mt-4 flex gap-2">
          <button type="button" className="btn" onClick={() => window.location.reload()}>Reload</button>
          <Link to="/" className="btn btn-ghost">Go to overview</Link>
        </div>
      </div>
    </div>
  );
}

export function LoadingScreen() {
  return (
    <div className="flex min-h-dvh items-center justify-center bg-canvas" role="status" aria-live="polite">
      <div className="flex items-center gap-3 text-sm text-ink-2">
        <svg width="22" height="22" viewBox="0 0 32 32" aria-hidden="true">
          <rect width="32" height="32" rx="7" fill="var(--accent)" />
          <rect x="7" y="18" width="4.5" height="7" rx="1.2" fill="var(--accent-ink)" opacity="0.45" />
          <rect x="13.75" y="13" width="4.5" height="12" rx="1.2" fill="var(--accent-ink)" opacity="0.72" />
          <rect x="20.5" y="7" width="4.5" height="18" rx="1.2" fill="var(--accent-ink)" />
        </svg>
        Loading the knowledge base…
      </div>
    </div>
  );
}
