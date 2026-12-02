// Global keyboard shortcuts.
//   Mod+K       command palette (works in inputs too)
//   ?           shortcut help
//   /           focus the page's search box ([data-page-search]) or open the palette
//   g <key>     go to a page (see NAV keys)
// Single-key shortcuts are ignored while typing or while a dialog is open.
import { useEffect, useRef } from "react";
import { useNavigate } from "react-router";
import { NAV_ITEMS } from "./nav.ts";

const isTyping = (t: EventTarget | null) => {
  const el = t as HTMLElement | null;
  if (!el) return false;
  const tag = el.tagName;
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || el.isContentEditable;
};
const modalOpen = () => document.querySelector('[aria-modal="true"]') !== null;

export function useShortcuts({ togglePalette, openPalette, openHelp }: { togglePalette: () => void; openPalette: () => void; openHelp: () => void }) {
  const navigate = useNavigate();
  const pendingG = useRef<number | null>(null);
  const handlers = useRef({ togglePalette, openPalette, openHelp, navigate });
  useEffect(() => {
    handlers.current = { togglePalette, openPalette, openHelp, navigate };
  });

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const h = handlers.current;
      if ((e.metaKey || e.ctrlKey) && !e.altKey && e.key.toLowerCase() === "k") {
        e.preventDefault();
        h.togglePalette();
        return;
      }
      if (e.metaKey || e.ctrlKey || e.altKey || e.defaultPrevented) return;
      if (isTyping(e.target) || modalOpen()) return;
      if (pendingG.current !== null) {
        window.clearTimeout(pendingG.current);
        pendingG.current = null;
        const item = NAV_ITEMS.find((n) => n.key === e.key.toLowerCase());
        if (item) { e.preventDefault(); h.navigate(item.to); }
        return;
      }
      if (e.key === "?") { e.preventDefault(); h.openHelp(); return; }
      if (e.key === "/") {
        e.preventDefault();
        const box = document.querySelector<HTMLElement>("[data-page-search]");
        if (box) box.focus();
        else h.openPalette();
        return;
      }
      if (e.key === "g") {
        pendingG.current = window.setTimeout(() => { pendingG.current = null; }, 1200);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
}
