// Navigation model shared by the sidebar, mobile menu, command palette and shortcuts.
import type { ComponentType, SVGProps } from "react";
import {
  IconAbout, IconCoverage, IconDatasets, IconFoundations, IconGraph, IconLibrary, IconMethods, IconNew, IconOverview, IconRelevance, IconTimeline, IconTrends,
} from "../components/icons.tsx";
import { IconLiveSearch } from "../features/live/icons.tsx";

export interface NavItem {
  to: string;
  label: string;
  /** second key of the "g <key>" shortcut */
  key: string;
  /** what the page is for, shown in the palette */
  hint: string;
  icon: ComponentType<SVGProps<SVGSVGElement> & { size?: number }>;
}

export interface NavGroup { label: string; items: NavItem[] }

export const NAV: NavGroup[] = [
  {
    label: "Read",
    items: [
      { to: "/", label: "Overview", key: "o", hint: "Headline numbers, most relevant recent papers", icon: IconOverview },
      { to: "/library", label: "Library", key: "l", hint: "Every relevant paper, filterable", icon: IconLibrary },
      { to: "/live", label: "Live search", key: "q", hint: "Any topic: glm reads the whole corpus and scores each paper", icon: IconLiveSearch },
    ],
  },
  {
    label: "Relevance and citations",
    items: [
      { to: "/relevance", label: "Relevance", key: "r", hint: "Variants, scores and the judging rubric", icon: IconRelevance },
      { to: "/graph", label: "Citation map", key: "m", hint: "Who cites whom inside the knowledge base", icon: IconGraph },
      { to: "/foundations", label: "Foundations", key: "f", hint: "Older works the field builds on", icon: IconFoundations },
      { to: "/timeline", label: "Timeline", key: "t", hint: "Papers over time with citation links", icon: IconTimeline },
    ],
  },
  {
    label: "Content",
    items: [
      { to: "/datasets", label: "Datasets", key: "d", hint: "Benchmarks: introduced, reused, curated", icon: IconDatasets },
      { to: "/methods", label: "Methods", key: "e", hint: "Method families, pipeline stages, models", icon: IconMethods },
      { to: "/trends", label: "Trends", key: "s", hint: "What grew between 2025 and 2026", icon: IconTrends },
    ],
  },
  {
    label: "Pipeline",
    items: [
      { to: "/new", label: "What's new", key: "n", hint: "Recently added papers", icon: IconNew },
      { to: "/coverage", label: "Coverage", key: "c", hint: "Venues, screening funnel, audit trail", icon: IconCoverage },
      { to: "/about", label: "About", key: "a", hint: "How the data is made, models, caveats", icon: IconAbout },
    ],
  },
];

export const NAV_ITEMS: NavItem[] = NAV.flatMap((g) => g.items);
