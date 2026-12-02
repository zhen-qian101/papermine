// ⌘K / Ctrl+K palette: pages, papers, foundations, datasets and a few actions.
// cmdk handles the listbox + keyboard; MiniSearch does the ranking (shouldFilter=false).
import { Command } from "cmdk";
import { useMemo, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router";
import { Dialog } from "../components/Overlay.tsx";
import { ScoreMeter } from "../components/ScoreBadge.tsx";
import { IconDatasets, IconFoundations, IconKeyboard, IconMoon, IconSearch, IconStar, IconSun, IconSystem, IconCopy } from "../components/icons.tsx";
import { searchKB, useData, type SearchHit } from "../data/index.ts";
import { copyText } from "../lib/export.ts";
import { fmtAuthors, truncate } from "../lib/format.ts";
import { usePins } from "../lib/storage.ts";
import { datasetHref, SEL_PARAM, workHref } from "../lib/urlState.ts";
import { NAV_ITEMS } from "./nav.ts";
import { setThemePref } from "./theme.ts";

export function CommandPalette({ open, onClose, onOpenHelp }: { open: boolean; onClose: () => void; onOpenHelp: () => void }) {
  const inputRef = useRef<HTMLInputElement>(null);
  return (
    <Dialog open={open} onClose={onClose} label="Search papers, works, datasets and pages" position="top" width={640} initialFocus={inputRef}>
      {open ? <PaletteBody inputRef={inputRef} onClose={onClose} onOpenHelp={onOpenHelp} /> : null}
    </Dialog>
  );
}

function PaletteBody({ inputRef, onClose, onOpenHelp }: { inputRef: React.RefObject<HTMLInputElement | null>; onClose: () => void; onOpenHelp: () => void }) {
  const kb = useData();
  const navigate = useNavigate();
  const location = useLocation();
  const { pins } = usePins();
  const [q, setQ] = useState("");
  const query = q.trim().toLowerCase();

  const hits = useMemo(() => (query ? searchKB(kb, q, 40) : []), [kb, q, query]);
  const papers = hits.filter((h) => h.kind === "paper").slice(0, 8);
  const works = hits.filter((h) => h.kind === "work").slice(0, 5);
  const datasets = hits.filter((h) => h.kind === "dataset").slice(0, 5);
  const pages = NAV_ITEMS.filter((n) => !query || n.label.toLowerCase().includes(query) || n.hint.toLowerCase().includes(query));
  const pinned = !query ? pins.map((id) => kb.paperById.get(id)).filter((p) => p !== undefined).slice(0, 6) : [];

  const go = (to: string) => { onClose(); navigate(to); };
  const openPaper = (id: string) => {
    const sp = new URLSearchParams(location.search);
    sp.set(SEL_PARAM, id);
    onClose();
    navigate(`${location.pathname}?${sp.toString()}`);
  };
  const actions = [
    { id: "theme-light", label: "Use light theme", icon: IconSun, run: () => { setThemePref("light"); onClose(); } },
    { id: "theme-dark", label: "Use dark theme", icon: IconMoon, run: () => { setThemePref("dark"); onClose(); } },
    { id: "theme-system", label: "Match system theme", icon: IconSystem, run: () => { setThemePref("system"); onClose(); } },
    { id: "help", label: "Show keyboard shortcuts", icon: IconKeyboard, run: () => { onClose(); onOpenHelp(); } },
    { id: "copy-link", label: "Copy link to this view", icon: IconCopy, run: () => { void copyText(window.location.href); onClose(); } },
  ].filter((a) => !query || a.label.toLowerCase().includes(query));

  const nothing = query && !papers.length && !works.length && !datasets.length && !pages.length && !actions.length;

  return (
    <Command shouldFilter={false} loop label="Command palette">
      <div className="flex items-center gap-2 border-b border-line pl-4">
        <IconSearch className="shrink-0 text-ink-3" />
        <Command.Input
          ref={inputRef}
          value={q}
          onValueChange={setQ}
          placeholder="Search papers, foundations, datasets, pages…"
        />
        <span className="kbd mr-3 shrink-0">Esc</span>
      </div>
      <Command.List>
        {nothing ? <div className="px-3 py-8 text-center text-sm text-ink-2">No matches for “{truncate(q, 60)}”. Try a dataset name, an author or a method.</div> : null}
        {pinned.length ? (
          <Command.Group heading="Pinned papers">
            {pinned.map((p) => (
              <Command.Item key={p.id} value={`pin:${p.id}`} onSelect={() => openPaper(p.id)}>
                <IconStar filled className="shrink-0 text-accent" size={14} />
                <ItemText title={p.title} sub={`${p.venue} · ${fmtAuthors(p.authors, 2)}`} />
              </Command.Item>
            ))}
          </Command.Group>
        ) : null}
        {papers.length ? (
          <Command.Group heading="Papers">
            {papers.map((h) => (
              <Command.Item key={h.id} value={h.id} onSelect={() => openPaper(h.ref)}>
                <ScoreMeter score={h.rel} size="sm" />
                <ItemText title={h.title} sub={h.sub} />
              </Command.Item>
            ))}
          </Command.Group>
        ) : null}
        {works.length ? <HitGroup heading="Foundations" hits={works} icon={<IconFoundations size={14} className="shrink-0 text-ink-3" />} onSelect={(h) => go(workHref(h.ref))} /> : null}
        {datasets.length ? <HitGroup heading="Datasets" hits={datasets} icon={<IconDatasets size={14} className="shrink-0 text-ink-3" />} onSelect={(h) => go(datasetHref(h.ref))} /> : null}
        {pages.length ? (
          <Command.Group heading="Pages">
            {pages.map((n) => (
              <Command.Item key={n.to} value={`page:${n.to}`} onSelect={() => go(n.to)}>
                <n.icon size={14} className="shrink-0 text-ink-3" />
                <ItemText title={n.label} sub={n.hint} />
                <span className="ml-auto hidden shrink-0 gap-1 sm:flex"><span className="kbd">g</span><span className="kbd">{n.key}</span></span>
              </Command.Item>
            ))}
          </Command.Group>
        ) : null}
        {actions.length ? (
          <Command.Group heading="Actions">
            {actions.map((a) => (
              <Command.Item key={a.id} value={`action:${a.id}`} onSelect={a.run}>
                <a.icon size={14} className="shrink-0 text-ink-3" />
                <span>{a.label}</span>
              </Command.Item>
            ))}
          </Command.Group>
        ) : null}
      </Command.List>
    </Command>
  );
}

function HitGroup({ heading, hits, icon, onSelect }: { heading: string; hits: SearchHit[]; icon: React.ReactNode; onSelect: (h: SearchHit) => void }) {
  return (
    <Command.Group heading={heading}>
      {hits.map((h) => (
        <Command.Item key={h.id} value={h.id} onSelect={() => onSelect(h)}>
          {icon}
          <ItemText title={h.title} sub={h.sub} />
        </Command.Item>
      ))}
    </Command.Group>
  );
}

function ItemText({ title, sub }: { title: string; sub?: string }) {
  return (
    <span className="min-w-0 flex-1">
      <span className="block truncate text-[0.8125rem] text-ink">{title}</span>
      {sub ? <span className="block truncate text-xs text-ink-3">{sub}</span> : null}
    </span>
  );
}
