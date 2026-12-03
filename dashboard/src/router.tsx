// Routing table. Each page is a lazily loaded module with a default-exported component.
// Segment owners replace their own route files; this table stays as is.
import type { ComponentType } from "react";
import { createBrowserRouter, type RouteObject } from "react-router";
import { LoadingScreen, RootError, RouteError } from "./app/Errors.tsx";
import Shell from "./app/Shell.tsx";
import { loadKB } from "./data/index.ts";

type PageModule = { default: ComponentType };

/** Lazy page route with an in-shell error boundary. */
const page = (path: string | undefined, load: () => Promise<PageModule>): RouteObject => ({
  ...(path === undefined ? { index: true } : { path }),
  lazy: async () => ({ Component: (await load()).default }),
  ErrorBoundary: RouteError,
});

export const routes: RouteObject[] = [
  {
    id: "root",
    path: "/",
    Component: Shell,
    loader: () => loadKB(),
    // data is a static snapshot: never re-fetch on navigation or search-param changes
    shouldRevalidate: () => false,
    HydrateFallback: LoadingScreen,
    ErrorBoundary: RootError,
    children: [
      page(undefined, () => import("./routes/Overview.tsx")),
      page("library", () => import("./routes/Library.tsx")),
      page("paper/:id", () => import("./routes/Paper.tsx")),
      page("compare", () => import("./routes/Compare.tsx")),
      page("relevance", () => import("./routes/Relevance.tsx")),
      page("graph", () => import("./routes/Graph.tsx")),
      page("foundations", () => import("./routes/Foundations.tsx")),
      page("timeline", () => import("./routes/Timeline.tsx")),
      page("datasets", () => import("./routes/Datasets.tsx")),
      page("methods", () => import("./routes/Methods.tsx")),
      page("trends", () => import("./routes/Trends.tsx")),
      page("live", () => import("./routes/Live.tsx")),
      page("new", () => import("./routes/WhatsNew.tsx")),
      page("coverage", () => import("./routes/Coverage.tsx")),
      page("about", () => import("./routes/About.tsx")),
      page("*", () => import("./routes/NotFound.tsx")),
    ],
  },
];

export const router = createBrowserRouter(routes);
