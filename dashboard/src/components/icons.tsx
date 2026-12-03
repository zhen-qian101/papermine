// Inline 16px stroke icons (no icon dependency, no network). Decorative by default.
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

export const IconOverview = (p: P) => <Svg {...p}><rect x="2" y="2" width="5" height="5" rx="1" /><rect x="9" y="2" width="5" height="3" rx="1" /><rect x="9" y="7" width="5" height="7" rx="1" /><rect x="2" y="9" width="5" height="5" rx="1" /></Svg>;
export const IconLibrary = (p: P) => <Svg {...p}><path d="M2.5 3.5h11M2.5 6.5h11M2.5 9.5h11M2.5 12.5h7" /></Svg>;
export const IconRelevance = (p: P) => <Svg {...p}><rect x="2.5" y="9" width="2.5" height="4.5" rx=".6" /><rect x="6.75" y="6" width="2.5" height="7.5" rx=".6" /><rect x="11" y="2.5" width="2.5" height="11" rx=".6" /></Svg>;
export const IconGraph = (p: P) => <Svg {...p}><circle cx="4" cy="4.5" r="1.8" /><circle cx="12" cy="3.5" r="1.4" /><circle cx="11" cy="12" r="2" /><circle cx="3.5" cy="12" r="1.3" /><path d="M5.6 5.4 9.6 10.6M5.7 4.2l4.9-.5M4.8 10.8l.4-4.5M5 12.1h4" /></Svg>;
export const IconFoundations = (p: P) => <Svg {...p}><path d="M2 13.5h12M3.5 13.5v-6M6.5 13.5v-6M9.5 13.5v-6M12.5 13.5v-6M2 7.5 8 2.5l6 5" /></Svg>;
export const IconTimeline = (p: P) => <Svg {...p}><path d="M2 8h12" /><circle cx="4.5" cy="8" r="1.5" /><circle cx="9" cy="8" r="1.5" /><path d="M4.5 6.5V3.5M9 9.5v3M13 8V5" /></Svg>;
export const IconDatasets = (p: P) => <Svg {...p}><ellipse cx="8" cy="4" rx="5" ry="1.8" /><path d="M3 4v8c0 1 2.2 1.8 5 1.8s5-.8 5-1.8V4M3 8c0 1 2.2 1.8 5 1.8S13 9 13 8" /></Svg>;
export const IconMethods = (p: P) => <Svg {...p}><rect x="2.5" y="2.5" width="11" height="11" rx="1" /><path d="M2.5 6.2h11M2.5 9.8h11M6.2 2.5v11M9.8 2.5v11" /></Svg>;
export const IconTrends = (p: P) => <Svg {...p}><path d="M2 13.5h12M3 10.5l3-3 2.5 2L13 4.5" /><path d="M10 4.5h3v3" /></Svg>;
export const IconNew = (p: P) => <Svg {...p}><path d="M2.5 9.5 4 3.5h8l1.5 6v3a1 1 0 0 1-1 1h-9a1 1 0 0 1-1-1z" /><path d="M2.5 9.5h3.2l.8 1.5h3l.8-1.5h3.2" /></Svg>;
export const IconCoverage = (p: P) => <Svg {...p}><path d="M2 3h12l-4.5 5.5V13l-3-1.5v-3z" /></Svg>;
export const IconAbout = (p: P) => <Svg {...p}><circle cx="8" cy="8" r="6" /><path d="M8 7.2V11M8 5v.01" /></Svg>;
export const IconSearch = (p: P) => <Svg {...p}><circle cx="7" cy="7" r="4.5" /><path d="m10.5 10.5 3 3" /></Svg>;
export const IconSun = (p: P) => <Svg {...p}><circle cx="8" cy="8" r="2.8" /><path d="M8 1.5v1.5M8 13v1.5M1.5 8H3M13 8h1.5M3.4 3.4l1 1M11.6 11.6l1 1M3.4 12.6l1-1M11.6 4.4l1-1" /></Svg>;
export const IconMoon = (p: P) => <Svg {...p}><path d="M13 9.6A5.5 5.5 0 0 1 6.4 3a5.5 5.5 0 1 0 6.6 6.6z" /></Svg>;
export const IconSystem = (p: P) => <Svg {...p}><rect x="2" y="2.5" width="12" height="8.5" rx="1" /><path d="M5.5 14h5M8 11v3" /></Svg>;
export const IconKeyboard = (p: P) => <Svg {...p}><rect x="1.5" y="4" width="13" height="8" rx="1.2" /><path d="M4 6.5h.01M6.5 6.5h.01M9 6.5h.01M11.5 6.5h.01M5 9.5h6" /></Svg>;
export const IconClose = (p: P) => <Svg {...p}><path d="m4 4 8 8M12 4l-8 8" /></Svg>;
export const IconMenu = (p: P) => <Svg {...p}><path d="M2.5 4.5h11M2.5 8h11M2.5 11.5h11" /></Svg>;
export const IconExternal = (p: P) => <Svg {...p}><path d="M9.5 2.5h4v4M13.5 2.5 8 8M11.5 9.5v3a1 1 0 0 1-1 1h-7a1 1 0 0 1-1-1v-7a1 1 0 0 1 1-1h3" /></Svg>;
export const IconStar = (p: P & { filled?: boolean }) => {
  const { filled, ...rest } = p;
  return <Svg {...rest}><path d="m8 2 1.8 3.8 4.1.5-3 2.9.8 4.1L8 11.3l-3.7 2 .8-4.1-3-2.9 4.1-.5z" fill={filled ? "currentColor" : "none"} /></Svg>;
};
export const IconCopy = (p: P) => <Svg {...p}><rect x="5" y="5" width="8.5" height="8.5" rx="1" /><path d="M11 5V3.5a1 1 0 0 0-1-1H3.5a1 1 0 0 0-1 1V10a1 1 0 0 0 1 1H5" /></Svg>;
export const IconDownload = (p: P) => <Svg {...p}><path d="M8 2.5v8M4.5 7 8 10.5 11.5 7M2.5 13.5h11" /></Svg>;
export const IconChevronRight = (p: P) => <Svg {...p}><path d="m6 3.5 4.5 4.5L6 12.5" /></Svg>;
export const IconExpand = (p: P) => <Svg {...p}><path d="M9.5 2.5h4v4M6.5 13.5h-4v-4M13.5 2.5 9 7M2.5 13.5 7 9" /></Svg>;
export const IconWarning = (p: P) => <Svg {...p}><path d="M8 2.2 14.5 13.5h-13z" /><path d="M8 6.5v3.2M8 11.6v.01" /></Svg>;
export const IconChip = (p: P) => <Svg {...p}><rect x="4" y="4" width="8" height="8" rx="1.2" /><path d="M6 1.8V4M10 1.8V4M6 12v2.2M10 12v2.2M1.8 6H4M1.8 10H4M12 6h2.2M12 10h2.2" /></Svg>;
export const IconFile = (p: P) => <Svg {...p}><path d="M9.5 1.8H4.5a1 1 0 0 0-1 1v10.4a1 1 0 0 0 1 1h7a1 1 0 0 0 1-1V4.8z" /><path d="M9.5 1.8v3h3M5.8 8.2h4.4M5.8 10.8h3" /></Svg>;
export const IconLock = (p: P) => <Svg {...p}><rect x="3" y="7" width="10" height="7" rx="1.2" /><path d="M5.2 7V5a2.8 2.8 0 0 1 5.6 0v2" /></Svg>;
export const IconUnlock = (p: P) => <Svg {...p}><rect x="3" y="7" width="10" height="7" rx="1.2" /><path d="M5.2 7V5a2.8 2.8 0 0 1 5.4-1" /></Svg>;
