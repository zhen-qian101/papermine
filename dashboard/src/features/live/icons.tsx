// Extra 16px stroke icons for live search, drawn like src/components/icons.tsx
// (same viewBox, 1.5 stroke, decorative).
import type { SVGProps } from "react";

type P = SVGProps<SVGSVGElement> & { size?: number };
function Svg({ size = 16, children, ...rest }: P) {
  return (
    <svg width={size} height={size} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.5}
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false" {...rest}>
      {children}
    </svg>
  );
}

export const IconPause = (p: P) => <Svg {...p}><path d="M5.5 3.5v9M10.5 3.5v9" /></Svg>;
export const IconPlay = (p: P) => <Svg {...p}><path d="M5 3.2v9.6L12.5 8z" /></Svg>;
export const IconStop = (p: P) => <Svg {...p}><rect x="3.5" y="3.5" width="9" height="9" rx="1.2" /></Svg>;
export const IconCheck = (p: P) => <Svg {...p}><path d="m3.2 8.4 3 3 6.6-6.8" /></Svg>;
export const IconArrowUp = (p: P) => <Svg {...p}><path d="M8 13V3.5M4 7.5l4-4 4 4" /></Svg>;
export const IconRetry = (p: P) => <Svg {...p}><path d="M13 8a5 5 0 1 1-1.5-3.6" /><path d="M11.8 1.8v2.8H9" /></Svg>;
export const IconTrash = (p: P) => <Svg {...p}><path d="M2.5 4.5h11M6.5 4.5V3a1 1 0 0 1 1-1h1a1 1 0 0 1 1 1v1.5M4 4.5l.7 8.6a1 1 0 0 0 1 .9h4.6a1 1 0 0 0 1-.9l.7-8.6" /></Svg>;
export const IconBack = (p: P) => <Svg {...p}><path d="M13 8H3.5M7.5 4 3.5 8l4 4" /></Svg>;
/** Nav icon: a magnifier with a pulse line (search that keeps running). */
export const IconLiveSearch = (p: P) => <Svg {...p}><circle cx="6.8" cy="6.8" r="4.3" /><path d="m10 10 3.5 3.5" /><path d="M4.4 7h1.2l.8-1.6 1 3 .8-1.4h1.3" /></Svg>;
export const IconDigest = (p: P) => <Svg {...p}><path d="M3.5 2.5h6l3 3v8h-9z" /><path d="M9.5 2.5v3h3M5.5 8h5M5.5 10.5h5M5.5 5.5h2" /></Svg>;
export const IconQuote = (p: P) => <Svg {...p}><path d="M3 7.5h3v4H3zM3 7.5c0-2 1-3.5 3-4M9.5 7.5h3v4h-3zM9.5 7.5c0-2 1-3.5 3-4" /></Svg>;
