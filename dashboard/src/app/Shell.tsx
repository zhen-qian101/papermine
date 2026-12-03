// App shell: sidebar (desktop) / top menu (mobile), top bar with search, theme and
// help, demo-data banner, footer with data-as-of, and the global overlays.
import { lazy, Suspense, useEffect, useState } from "react";
import { Link, NavLink, Outlet, ScrollRestoration, useLoaderData, useLocation, useNavigation } from "react-router";
import { PaperDrawerHost } from "../components/PaperDrawerHost.tsx";
import { PdfAccountPanel, PdfSignInButton } from "../components/PrivatePdf.tsx";
import { IconClose, IconKeyboard, IconMenu, IconMoon, IconSearch, IconSun, IconSystem, IconWarning } from "../components/icons.tsx";
import { DataProvider, useData, type KB } from "../data/index.ts";
import { cx } from "../lib/cx.ts";
import { fmtDateTime, fmtInt } from "../lib/format.ts";
import { initVisitTracking, isNewSince, usePreviousVisit } from "../lib/storage.ts";
import { NAV } from "./nav.ts";
import { ShortcutHelp } from "./ShortcutHelp.tsx";
import { useThemePref, type ThemePref } from "./theme.ts";
import { useShortcuts } from "./useShortcuts.ts";

initVisitTracking();

// The palette (cmdk + MiniSearch) stays out of the entry chunk: it is fetched when the
// browser is idle after the first render, or on the first Ctrl+K, whichever comes first.
const loadPalette = () => import("./CommandPalette.tsx");
const CommandPalette = lazy(() => loadPalette().then((m) => ({ default: m.CommandPalette })));
// The live-search indicator (and its store) is a separate chunk too: it renders nothing
// until a search is active, so the first paint never waits for it.
const HeaderJobIndicator = lazy(() => import("../features/live/HeaderJobIndicator.tsx").then((m) => ({ default: m.HeaderJobIndicator })));

export default function Shell() {
  const kb = useLoaderData() as KB;
  return (
    <DataProvider kb={kb}>
      <ShellFrame />
    </DataProvider>
  );
}

function ShellFrame() {
  const kb = useData();
  const [paletteOpen, setPaletteOpenRaw] = useState(false);
  const [paletteMounted, setPaletteMounted] = useState(false);
  const setPaletteOpen = (next: boolean | ((open: boolean) => boolean)) => { setPaletteMounted(true); setPaletteOpenRaw(next); };
  useEffect(() => {
    const prefetch = () => { void loadPalette().catch(() => undefined); };
    if (typeof window.requestIdleCallback === "function") {
      const handle = window.requestIdleCallback(prefetch, { timeout: 4000 });
      return () => window.cancelIdleCallback(handle);
    }
    const t = window.setTimeout(prefetch, 1500);
    return () => window.clearTimeout(t);
  }, []);
  const [helpOpen, setHelpOpen] = useState(false);
  // the mobile menu belongs to the page it was opened on: navigating closes it
  const location = useLocation();
  const [menuFor, setMenuFor] = useState<string | null>(null);
  const menuOpen = menuFor === location.pathname;
  useShortcuts({
    togglePalette: () => setPaletteOpen((o) => !o),
    openPalette: () => setPaletteOpen(true),
    openHelp: () => setHelpOpen(true),
  });

  return (
    <>
      <a href="#main" className="sr-only-focusable fixed left-3 top-3 z-[60] rounded bg-surface px-3 py-2 text-sm shadow">Skip to content</a>
      <RouteProgress />
      <Sidebar />
      <div className="min-w-0 lg:pl-[var(--sidebar-w)]">
        <TopBar onSearch={() => setPaletteOpen(true)} onHelp={() => setHelpOpen(true)} menuOpen={menuOpen} onMenu={() => setMenuFor(menuOpen ? null : location.pathname)} />
        {menuOpen ? <MobileMenu /> : null}
        <div className="flex min-h-[calc(100dvh-var(--topbar-h))] flex-col bg-surface">
          {kb.meta.fixture ? <DemoBanner /> : null}
          {kb.issues.length ? <IssuesBanner count={kb.issues.length} /> : null}
          <main id="main" tabIndex={-1} className="min-w-0 flex-1 outline-none">
            <Suspense fallback={<PageLoading />}>
              <Outlet />
            </Suspense>
          </main>
          <Footer />
        </div>
      </div>
      <PaperDrawerHost />
      {paletteMounted ? (
        <Suspense fallback={null}>
          <CommandPalette open={paletteOpen} onClose={() => setPaletteOpen(false)} onOpenHelp={() => setHelpOpen(true)} />
        </Suspense>
      ) : null}
      <ShortcutHelp open={helpOpen} onClose={() => setHelpOpen(false)} />
      <ScrollRestoration getKey={(loc) => loc.pathname} />
    </>
  );
}

// ---------------------------------------------------------------- sidebar + mobile menu
function Wordmark() {
  const kb = useData();
  return (
    <Link to="/" className="flex items-center gap-2.5 rounded-md" aria-label="papermine home">
      <svg width="26" height="26" viewBox="0 0 32 32" aria-hidden="true" className="shrink-0">
        <rect width="32" height="32" rx="7" fill="var(--accent)" />
        <rect x="7" y="18" width="4.5" height="7" rx="1.2" fill="var(--accent-ink)" opacity="0.45" />
        <rect x="13.75" y="13" width="4.5" height="12" rx="1.2" fill="var(--accent-ink)" opacity="0.72" />
        <rect x="20.5" y="7" width="4.5" height="18" rx="1.2" fill="var(--accent-ink)" />
      </svg>
      <span className="min-w-0 leading-tight">
        <span className="block text-[0.9375rem] font-semibold tracking-[-0.01em] text-ink">papermine</span>
        <span className="block truncate text-xs text-ink-3">{kb.meta.topic.label}</span>
      </span>
    </Link>
  );
}

function NavList({ dense = false }: { dense?: boolean }) {
  const kb = useData();
  const { previousVisit } = usePreviousVisit();
  const fresh = previousVisit ? kb.papers.filter((p) => isNewSince(p.added_at, previousVisit)).length : 0;
  return (
    <nav aria-label="Sections">
      {NAV.map((g) => (
        <div key={g.label} className={dense ? "mb-3" : "mb-5"}>
          <p className="mb-1 px-2.5 text-2xs font-medium text-ink-3">{g.label}</p>
          <ul>
            {g.items.map((n) => (
              <li key={n.to}>
                <NavLink
                  to={n.to}
                  end={n.to === "/"}
                  className={({ isActive }) => cx(
                    "group flex h-8 items-center gap-2.5 rounded-md px-2.5 text-[0.8125rem]",
                    isActive ? "bg-surface font-medium text-ink shadow-[0_0_0_1px_var(--line)]" : "text-ink-2 hover:bg-sunken/60 hover:text-ink",
                  )}
                >
                  {({ isActive }) => (
                    <>
                      <n.icon className={cx("shrink-0", isActive ? "text-accent" : "text-ink-3 group-hover:text-ink-2")} />
                      <span className="flex-1 truncate">{n.label}</span>
                      {n.to === "/new" && fresh > 0 ? (
                        <span className="tnum rounded-full bg-accent px-1.5 text-2xs font-semibold leading-4 text-accent-ink" title={`${fresh} added since your last visit`}>
                          {fresh}
                        </span>
                      ) : null}
                    </>
                  )}
                </NavLink>
              </li>
            ))}
          </ul>
        </div>
      ))}
    </nav>
  );
}

function Sidebar() {
  const kb = useData();
  return (
    <aside className="fixed inset-y-0 left-0 z-30 hidden w-[var(--sidebar-w)] flex-col border-r border-line bg-canvas lg:flex">
      <div className="flex h-[var(--topbar-h)] shrink-0 items-center px-4">
        <Wordmark />
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto px-2 pb-4 pt-3">
        <NavList />
      </div>
      <PdfAccountPanel className="shrink-0 border-t border-line px-4 py-3" />
      <div className="shrink-0 border-t border-line px-4 py-3 text-xs text-ink-3">
        <p>Data as of</p>
        <p className="tnum font-medium text-ink-2">{fmtDateTime(kb.meta.generated_at)}</p>
      </div>
    </aside>
  );
}

function MobileMenu() {
  return (
    <div id="mobile-menu" className="border-b border-line bg-canvas px-2 pb-2 pt-3 lg:hidden">
      <NavList dense />
      <PdfAccountPanel className="mx-2.5 mb-2 border-t border-line pt-3" />
    </div>
  );
}

// ---------------------------------------------------------------- top bar
function TopBar({ onSearch, onHelp, menuOpen, onMenu }: { onSearch: () => void; onHelp: () => void; menuOpen: boolean; onMenu: () => void }) {
  const isMac = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);
  return (
    <header className="sticky top-0 z-20 flex h-[var(--topbar-h)] items-center gap-2 border-b border-line bg-surface/90 px-3 backdrop-blur supports-[backdrop-filter]:bg-surface/80 sm:px-4">
      <button type="button" className="btn btn-ghost btn-icon lg:hidden" onClick={onMenu} aria-expanded={menuOpen} aria-controls="mobile-menu" aria-label={menuOpen ? "Close menu" : "Open menu"}>
        {menuOpen ? <IconClose /> : <IconMenu />}
      </button>
      <div className="min-w-0 lg:hidden"><Wordmark /></div>
      <button
        type="button"
        onClick={onSearch}
        className="ml-auto flex h-8 min-w-0 items-center gap-2 rounded-md border border-line bg-canvas px-2.5 text-left text-[0.8125rem] text-ink-3 hover:border-line-2 sm:w-full sm:max-w-[420px] lg:ml-0"
        aria-label="Search (Ctrl+K)"
      >
        <IconSearch className="shrink-0" />
        <span className="hidden flex-1 truncate sm:block">Search papers, foundations, datasets…</span>
        <span className="hidden shrink-0 gap-0.5 sm:flex"><span className="kbd">{isMac ? "⌘" : "Ctrl"}</span><span className="kbd">K</span></span>
      </button>
      <div className="flex items-center gap-1 lg:ml-auto">
        <Suspense fallback={null}><HeaderJobIndicator /></Suspense>
        <PdfSignInButton />
        <ThemeToggle />
        <button type="button" className="btn btn-ghost btn-icon hidden sm:inline-flex" onClick={onHelp} aria-label="Keyboard shortcuts" title="Keyboard shortcuts (?)">
          <IconKeyboard />
        </button>
      </div>
    </header>
  );
}

const THEME_OPTIONS: { value: ThemePref; label: string; icon: typeof IconSun }[] = [
  { value: "light", label: "Light", icon: IconSun },
  { value: "dark", label: "Dark", icon: IconMoon },
  { value: "system", label: "System", icon: IconSystem },
];

function ThemeToggle() {
  const [pref, setPref] = useThemePref();
  return (
    <div role="radiogroup" aria-label="Color theme" className="flex h-8 items-center rounded-md border border-line bg-canvas p-0.5">
      {THEME_OPTIONS.map((o) => (
        <button
          key={o.value}
          type="button"
          role="radio"
          aria-checked={pref === o.value}
          title={`${o.label} theme`}
          aria-label={`${o.label} theme`}
          onClick={() => setPref(o.value)}
          className={cx("flex h-6 w-7 items-center justify-center rounded", pref === o.value ? "bg-surface text-ink shadow-[0_0_0_1px_var(--line)]" : "text-ink-3 hover:text-ink")}
        >
          <o.icon size={14} />
        </button>
      ))}
    </div>
  );
}

// ---------------------------------------------------------------- banners, footer, progress
function DemoBanner() {
  return (
    <div role="note" className="flex items-start gap-2.5 border-b border-warn-line bg-warn-soft px-4 py-2 text-[0.8125rem] text-ink sm:px-8">
      <IconWarning className="mt-0.5 shrink-0 text-warn" />
      <p>
        <span className="font-semibold">Demo data.</span>{" "}
        The papers, authors, links and counts on this site are generated for testing. They will be replaced by the real export of the knowledge base.
      </p>
    </div>
  );
}

function IssuesBanner({ count }: { count: number }) {
  return (
    <div role="note" className="flex items-start gap-2.5 border-b border-line bg-danger-soft px-4 py-2 text-[0.8125rem] text-ink sm:px-8">
      <IconWarning className="mt-0.5 shrink-0 text-danger" />
      <p>{fmtInt(count)} malformed row{count === 1 ? " was" : "s were"} skipped while loading the data. The browser console lists them; re-running the export usually fixes this.</p>
    </div>
  );
}

function Footer() {
  const kb = useData();
  const m = kb.meta;
  return (
    <footer className="border-t border-line px-4 py-6 text-xs text-ink-3 sm:px-8">
      <div className="mx-auto flex max-w-[1240px] flex-wrap gap-x-6 gap-y-1">
        <span>Data as of <span className="tnum text-ink-2">{fmtDateTime(m.generated_at)}</span></span>
        <span>Summaries by <span className="text-ink-2">{m.models.summarizer}</span>, final relevance by <span className="text-ink-2">{m.models.judge}</span></span>
        <span>AI-written text can be wrong; follow the links to the sources.</span>
        <Link to="/about" className="link">How this works</Link>
      </div>
    </footer>
  );
}

function RouteProgress() {
  const nav = useNavigation();
  const busy = nav.state !== "idle";
  return (
    <div aria-hidden="true" className={cx("fixed inset-x-0 top-0 z-[70] h-0.5 origin-left bg-accent transition-transform duration-300", busy ? "scale-x-75" : "scale-x-0")} />
  );
}

function PageLoading() {
  return <div className="page text-sm text-ink-3" role="status">Loading page…</div>;
}
