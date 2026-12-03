// Durable Object "LiveHub": one SQLite-backed instance (idFromName("hub")) holds
// the live-search mailbox and store. All logic is in LiveHubCore (core.ts); this
// class only binds it to ctx.storage and exposes it over RPC to the Worker, which
// has already authenticated the caller (api.ts).
import { DurableObject } from "cloudflare:workers";
import { LiveHubCore, type HubRequest, type HubResponse } from "./core.ts";
import { durableObjectSql } from "./sql.ts";

export class LiveHub extends DurableObject<Env> {
  private readonly core: LiveHubCore;

  constructor(ctx: DurableObjectState, env: Env) {
    super(ctx, env);
    // Synchronous SQLite: the schema exists before the first call is delivered.
    this.core = new LiveHubCore(durableObjectSql(ctx.storage));
  }

  /** A browser call to /api/live/*, after the Access check. */
  async browser(req: HubRequest): Promise<HubResponse> {
    return this.core.handle("browser", req);
  }

  /** A runner call to /live-runner/*, after the bearer-token check. */
  async runner(req: HubRequest): Promise<HubResponse> {
    return this.core.handle("runner", req);
  }
}
