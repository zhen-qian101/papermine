// Accessible modal surfaces: Drawer (side sheet) and Dialog (centered/top).
// Both render in a portal, trap focus, close on Esc and backdrop click, lock page
// scroll, and return focus to whatever was focused before opening.
import { useEffect, useId, useLayoutEffect, useRef, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { cx } from "../lib/cx.ts";
import { IconClose } from "./icons.tsx";

const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"]), [contenteditable="true"]';

let openCount = 0;
const stack: HTMLElement[] = [];

function useModalBehaviour(open: boolean, panel: React.RefObject<HTMLElement | null>, onClose: () => void, initialFocus?: React.RefObject<HTMLElement | null>) {
  const closeRef = useRef(onClose);
  useLayoutEffect(() => {
    closeRef.current = onClose;
  });
  useEffect(() => {
    if (!open) return;
    const el = panel.current;
    if (!el) return;
    const previous = document.activeElement as HTMLElement | null;
    stack.push(el);
    openCount += 1;
    const root = document.documentElement;
    const prevOverflow = root.style.overflow;
    root.style.overflow = "hidden";
    const target = initialFocus?.current ?? el.querySelector<HTMLElement>("[data-autofocus]") ?? el;
    target.focus({ preventScroll: true });

    const onKey = (e: KeyboardEvent) => {
      if (stack[stack.length - 1] !== el) return; // only the top-most overlay reacts
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        closeRef.current();
        return;
      }
      if (e.key !== "Tab") return;
      const items = [...el.querySelectorAll<HTMLElement>(FOCUSABLE)].filter((n) => n.offsetParent !== null || n === document.activeElement);
      if (!items.length) { e.preventDefault(); el.focus(); return; }
      const first = items[0], last = items[items.length - 1];
      if (e.shiftKey && (document.activeElement === first || document.activeElement === el)) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    };
    document.addEventListener("keydown", onKey, true);
    return () => {
      document.removeEventListener("keydown", onKey, true);
      stack.splice(stack.indexOf(el), 1);
      openCount -= 1;
      if (openCount === 0) root.style.overflow = prevOverflow;
      if (previous && document.contains(previous)) previous.focus({ preventScroll: true });
    };
  }, [open, panel, initialFocus]);
}

export interface DrawerProps {
  open: boolean;
  onClose: () => void;
  /** accessible name of the dialog */
  label: string;
  /** small header content left of the close button (e.g. "Open full page") */
  actions?: ReactNode;
  /** header title shown on the left; defaults to nothing (content brings its own heading) */
  title?: ReactNode;
  children: ReactNode;
  /** max width in px (full screen below 768px) */
  width?: number;
}

export function Drawer({ open, onClose, label, actions, title, children, width = 720 }: DrawerProps) {
  const panel = useRef<HTMLDivElement>(null);
  useModalBehaviour(open, panel, onClose);
  if (!open) return null;
  return createPortal(
    <div className="fixed inset-0 z-50 flex justify-end">
      <div className="absolute inset-0 bg-black/30 dark:bg-black/55 pm-fade-in" onClick={onClose} aria-hidden="true" />
      <div
        ref={panel}
        role="dialog"
        aria-modal="true"
        aria-label={label}
        tabIndex={-1}
        className="pm-slide-in relative flex h-full w-full flex-col border-l border-line bg-surface outline-none md:max-w-[var(--drawer-w)]"
        style={{ ["--drawer-w" as string]: `${width}px`, boxShadow: "var(--shadow-pop)" }}
      >
        <div className="flex h-12 shrink-0 items-center gap-2 border-b border-line px-3">
          <div className="min-w-0 flex-1 truncate text-sm text-ink-2">{title}</div>
          {actions}
          <button type="button" className="btn btn-ghost btn-icon" onClick={onClose} aria-label="Close panel" title="Close (Esc)">
            <IconClose />
          </button>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain">{children}</div>
      </div>
    </div>,
    document.body,
  );
}

export interface DialogProps {
  open: boolean;
  onClose: () => void;
  label: string;
  children: ReactNode;
  /** "top" suits command palettes; "center" suits help and confirmations */
  position?: "top" | "center";
  width?: number;
  className?: string;
  initialFocus?: React.RefObject<HTMLElement | null>;
  /** visible heading; when set it labels the dialog */
  heading?: ReactNode;
}

export function Dialog({ open, onClose, label, children, position = "center", width = 560, className, initialFocus, heading }: DialogProps) {
  const panel = useRef<HTMLDivElement>(null);
  const headingId = useId();
  useModalBehaviour(open, panel, onClose, initialFocus);
  if (!open) return null;
  return createPortal(
    <div className={cx("fixed inset-0 z-50 flex justify-center px-4", position === "top" ? "items-start pt-[12vh]" : "items-center")}>
      <div className="absolute inset-0 bg-black/30 dark:bg-black/55 pm-fade-in" onClick={onClose} aria-hidden="true" />
      <div
        ref={panel}
        role="dialog"
        aria-modal="true"
        aria-label={heading ? undefined : label}
        aria-labelledby={heading ? headingId : undefined}
        tabIndex={-1}
        className={cx("pm-pop-in relative flex max-h-[80vh] w-full flex-col overflow-hidden rounded-xl border border-line bg-surface outline-none", className)}
        style={{ maxWidth: width, boxShadow: "var(--shadow-pop)" }}
      >
        {heading ? (
          <div className="flex items-center gap-2 border-b border-line px-5 py-3">
            <h2 id={headingId} className="flex-1 text-[0.9375rem] font-semibold">{heading}</h2>
            <button type="button" className="btn btn-ghost btn-icon" onClick={onClose} aria-label="Close dialog" title="Close (Esc)"><IconClose /></button>
          </div>
        ) : null}
        {children}
      </div>
    </div>,
    document.body,
  );
}
