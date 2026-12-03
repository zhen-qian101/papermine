// papermine dashboard Worker entry point: the fetch handler (routing in
// router.ts: /pdf/*, /api/*, /live-runner/*) and the LiveHub Durable Object class
// the LIVE_HUB binding in wrangler.jsonc points at (live/hub.ts).
import { handle } from "./router.ts";

export { LiveHub } from "./live/hub.ts";
export { handle };

export default {
  fetch: (request, env) => handle(request, env),
} satisfies ExportedHandler<Env>;
