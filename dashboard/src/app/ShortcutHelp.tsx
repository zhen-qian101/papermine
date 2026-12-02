import { Dialog } from "../components/Overlay.tsx";
import { NAV_ITEMS } from "./nav.ts";

const isMac = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);

const GENERAL: [string[], string][] = [
  [[isMac ? "⌘" : "Ctrl", "K"], "Search papers, foundations, datasets and pages"],
  [["/"], "Focus the search box on this page"],
  [["?"], "Show this list"],
  [["Esc"], "Close the open panel or dialog"],
];

export function ShortcutHelp({ open, onClose }: { open: boolean; onClose: () => void }) {
  return (
    <Dialog open={open} onClose={onClose} label="Keyboard shortcuts" heading="Keyboard shortcuts" width={520}>
      <div className="overflow-y-auto px-5 py-4">
        <dl className="grid grid-cols-[auto_1fr] items-center gap-x-4 gap-y-2 text-[0.8125rem]">
          {GENERAL.map(([keys, what]) => <Row key={what} keys={keys} what={what} />)}
        </dl>
        <h3 className="mb-2 mt-5 text-xs font-medium text-ink-3">Go to a page: press g, then</h3>
        <dl className="grid grid-cols-[auto_1fr] items-center gap-x-4 gap-y-2 text-[0.8125rem] sm:grid-cols-[auto_1fr_auto_1fr]">
          {NAV_ITEMS.map((n) => <Row key={n.to} keys={[n.key]} what={n.label} />)}
        </dl>
      </div>
    </Dialog>
  );
}

function Row({ keys, what }: { keys: string[]; what: string }) {
  return (
    <>
      <dt className="flex gap-1">{keys.map((k) => <kbd key={k} className="kbd">{k}</kbd>)}</dt>
      <dd className="text-ink-2">{what}</dd>
    </>
  );
}
