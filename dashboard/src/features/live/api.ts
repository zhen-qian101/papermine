// The API the live page talks to: the Worker (client.ts), or with VITE_LIVE_MOCK=1 in
// `npm run dev` a simulated hub (mockApi.ts). The check includes import.meta.env.DEV,
// which is the literal `false` in production builds, so the mock and its dynamic
// import are dropped from dist/.
import { httpApi, type LiveApi } from "./client.ts";

export * from "./client.ts";

// ---------------------------------------------------------------- mock switch (dev only)

/** True only in `npm run dev` with VITE_LIVE_MOCK=1. Always false in a production build. */
export const LIVE_MOCK: boolean = import.meta.env.DEV && import.meta.env.VITE_LIVE_MOCK === "1";

let apiPromise: Promise<LiveApi> | null = null;

/** The API the page talks to: the Worker, or the simulated hub in mock mode. */
export function liveApi(): Promise<LiveApi> {
  apiPromise ??= import.meta.env.DEV && import.meta.env.VITE_LIVE_MOCK === "1"
    ? import("./mockApi.ts").then((m) => m.createMockApi())
    : Promise.resolve(httpApi);
  return apiPromise;
}
