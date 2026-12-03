// Live-search Worker routes: auth, transport rules and the browser <-> runner flow
// over HTTP. `npm test` (node --test). The LIVE_HUB binding is a stand-in that runs
// LiveHubCore on node:sqlite, with requests and responses copied like RPC does.
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { test } from "node:test";
import { SignJWT, createLocalJWKSet, exportJWK, generateKeyPair } from "jose";
import { handle } from "../router.ts";
import { sameSecret } from "./auth.ts";
import { LiveHubCore, type HubRequest } from "./core.ts";
import { syncDatabaseSql } from "./sql.ts";

const TEAM = "https://team.cloudflareaccess.com";
const AUD = "aud-tag-123";
const TOKEN = "runner-secret-0123456789abcdef";
const PROD = "https://dash.example.workers.dev";

const signer = await generateKeyPair("RS256");
const jwk = { ...(await exportJWK(signer.publicKey)), kid: "k1", alg: "RS256" };
const keys = createLocalJWKSet({ keys: [jwk] });
const jwt = await new SignJWT({ email: "owner@example.com" })
  .setProtectedHeader({ alg: "RS256", kid: "k1" })
  .setIssuer(TEAM)
  .setAudience(AUD)
  .setIssuedAt()
  .setExpirationTime("1h")
  .sign(signer.privateKey);

function liveEnv(over: Record<string, unknown> = {}) {
  const core = new LiveHubCore(syncDatabaseSql(new DatabaseSync(":memory:")));
  const names: string[] = [];
  const LIVE_HUB = {
    idFromName: (name: string) => {
      names.push(name);
      return name;
    },
    get: () => ({
      browser: async (r: HubRequest) => structuredClone(core.handle("browser", structuredClone(r))),
      runner: async (r: HubRequest) => structuredClone(core.handle("runner", structuredClone(r))),
    }),
  };
  const env = {
    ASSETS: { fetch: async () => new Response("asset") },
    PDFS: {},
    ACCESS_TEAM_DOMAIN: TEAM,
    ACCESS_AUD: AUD,
    RUNNER_TOKEN: TOKEN,
    LIVE_HUB,
    ...over,
  };
  return { env: env as unknown as Env, names };
}

interface Opts {
  method?: string;
  headers?: Record<string, string>;
  body?: unknown;
}

async function call(url: string, env: Env, opts: Opts = {}) {
  const body = opts.body === undefined ? undefined : typeof opts.body === "string" || opts.body instanceof Uint8Array ? opts.body : JSON.stringify(opts.body);
  const res = await handle(new Request(url, { method: opts.method ?? "GET", headers: opts.headers ?? {}, body }), env, keys);
  const text = await res.text();
  let json: unknown = null;
  try {
    json = JSON.parse(text);
  } catch {
    json = text;
  }
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  return { status: res.status, headers: res.headers, json: json as any };
}

const signedIn = { "Cf-Access-Jwt-Assertion": jwt };
const sameOrigin = (origin = PROD) => ({ ...signedIn, "Content-Type": "application/json", Origin: origin });
const runner = (token = TOKEN) => ({ Authorization: `Bearer ${token}`, "Content-Type": "application/json" });

function assertApiHeaders(h: Headers, what: string) {
  assert.equal(h.get("Content-Type"), "application/json; charset=utf-8", what);
  assert.equal(h.get("Cache-Control"), "no-store", what);
  assert.equal(h.get("X-Content-Type-Options"), "nosniff", what);
}

test("browser API requires a valid Access JWT and fails closed", async () => {
  const { env, names } = liveEnv();
  let r = await call(`${PROD}/api/live/state`, env);
  assert.equal(r.status, 403);
  assert.match(r.json.error, /Cloudflare Access/);
  assertApiHeaders(r.headers, "403");
  r = await call(`${PROD}/api/live/state`, env, { headers: { "Cf-Access-Jwt-Assertion": "not-a-jwt" } });
  assert.equal(r.status, 403);
  for (const over of [{ ACCESS_AUD: "" }, { ACCESS_TEAM_DOMAIN: "" }, { ACCESS_TEAM_DOMAIN: "https://evil.example.com" }]) {
    r = await call(`${PROD}/api/live/state`, liveEnv(over).env, { headers: signedIn });
    assert.equal(r.status, 503);
    assertApiHeaders(r.headers, "503");
  }
  assert.deepEqual(names, [], "the hub is never reached without auth");
  r = await call(`${PROD}/api/live/state`, env, { headers: signedIn });
  assert.equal(r.status, 200);
  assertApiHeaders(r.headers, "200");
  assert.deepEqual(r.json.searches, []);
  assert.deepEqual(names, ["hub"]);
});

test("LIVE_DEV_EMAIL bypasses Access only on localhost / 127.0.0.1", async () => {
  const dev = liveEnv({ LIVE_DEV_EMAIL: "dev@localhost" }).env;
  for (const origin of ["http://localhost:8787", "http://127.0.0.1:8787", "http://LOCALHOST:5173"]) {
    assert.equal((await call(`${origin}/api/live/state`, dev)).status, 200, origin);
  }
  for (const origin of [PROD, "http://localhost.evil.example:8787", "http://127.0.0.2:8787", "http://[::1]:8787", "http://0.0.0.0:8787", "http://192.168.1.5:8787"]) {
    assert.equal((await call(`${origin}/api/live/state`, dev)).status, 403, origin);
  }
  for (const value of [undefined, "", "   "]) {
    const e = liveEnv({ LIVE_DEV_EMAIL: value }).env;
    assert.equal((await call("http://localhost:8787/api/live/state", e)).status, 403, String(value));
    const noAccess = liveEnv({ LIVE_DEV_EMAIL: value, ACCESS_AUD: "" }).env;
    assert.equal((await call("http://127.0.0.1:8787/api/live/state", noAccess)).status, 503, String(value));
  }
  // it never applies to the runner routes
  const r = await call("http://localhost:8787/live-runner/poll", liveEnv({ LIVE_DEV_EMAIL: "dev@localhost" }).env, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: { runner_id: "r", version: "1", busy: false, after_cmd: 0 },
  });
  assert.equal(r.status, 401);
});

test("mutating browser requests need JSON and a same-origin request", async () => {
  const { env } = liveEnv();
  const body = { query: "claim verification", mode: "quick" };
  const post = (headers: Record<string, string>) => call(`${PROD}/api/live/searches`, env, { method: "POST", headers, body });
  const refused: Record<string, string>[] = [
    { ...signedIn, Origin: PROD },
    { ...signedIn, "Content-Type": "text/plain", Origin: PROD },
    { ...signedIn, "Content-Type": "application/x-www-form-urlencoded", Origin: PROD },
    sameOrigin("https://evil.example.com"),
    sameOrigin("null"),
    sameOrigin("http://dash.example.workers.dev"),
    { ...signedIn, "Content-Type": "application/json" },
    { ...signedIn, "Content-Type": "application/json", "Sec-Fetch-Site": "cross-site" },
    { ...signedIn, "Content-Type": "application/json", "Sec-Fetch-Site": "same-site" },
    { ...signedIn, "Content-Type": "application/json", Origin: "https://evil.example.com", "Sec-Fetch-Site": "same-origin" },
  ];
  for (const h of refused) {
    const r = await post(h);
    assert.equal(r.status, 403, JSON.stringify(h));
    assertApiHeaders(r.headers, "403 mutation");
  }
  assert.equal((await post({ ...sameOrigin(), "Content-Type": "application/json; charset=utf-8" })).status, 201);
  const r = await post({ ...signedIn, "Content-Type": "application/json", "Sec-Fetch-Site": "same-origin" });
  assert.equal(r.status, 201);
  const id = r.json.id;
  // DELETE has no body but follows the same rules
  assert.equal((await call(`${PROD}/api/live/searches/${id}`, env, { method: "DELETE", headers: signedIn })).status, 403);
  assert.equal((await call(`${PROD}/api/live/searches/${id}`, env, { method: "DELETE", headers: sameOrigin() })).status, 200);
  // and a mutation still needs Access first
  assert.equal((await post({ "Content-Type": "application/json", Origin: PROD })).status, 403);
  assert.equal((await call(`${PROD}/api/live/state`, env, { method: "OPTIONS", headers: signedIn })).status, 405);
});

test("body size limits and UTF-8", async () => {
  const { env } = liveEnv();
  let r = await call(`${PROD}/api/live/searches`, env, {
    method: "POST",
    headers: sameOrigin(),
    body: { query: "x".repeat(70 * 1024), mode: "quick" },
  });
  assert.equal(r.status, 413);
  r = await call(`${PROD}/api/live/searches`, env, {
    method: "POST",
    headers: sameOrigin(),
    body: new Uint8Array([0x7b, 0xff, 0xfe, 0x7d]),
  });
  assert.equal(r.status, 400);
  r = await call(`${PROD}/live-runner/events`, env, {
    method: "POST",
    headers: runner(),
    body: { events: [{ type: "waiting_slot", data: { pad: "x".repeat(1024 * 1024) } }] },
  });
  assert.equal(r.status, 413);
  assertApiHeaders(r.headers, "413");
});

test("runner routes: 503 without the secret, 401 on a wrong token, 200 with the right one", async () => {
  const pollBody = { runner_id: "r1", version: "0.4.0", busy: false, after_cmd: 0 };
  const poll = (env: Env, headers: Record<string, string>, method = "POST") =>
    call(`${PROD}/live-runner/poll`, env, { method, headers, body: method === "GET" ? undefined : pollBody });
  for (const value of [undefined, "", "  "]) {
    const r = await poll(liveEnv({ RUNNER_TOKEN: value }).env, runner());
    assert.equal(r.status, 503, String(value));
    assertApiHeaders(r.headers, "503 runner");
  }
  const { env, names } = liveEnv();
  for (const h of [
    { "Content-Type": "application/json" },
    runner("wrong-token"),
    runner(TOKEN + "x"),
    runner(TOKEN.slice(0, -1)),
    { Authorization: `Basic ${TOKEN}`, "Content-Type": "application/json" },
    { Authorization: `Bearer`, "Content-Type": "application/json" },
    { ...signedIn, "Content-Type": "application/json" },
  ]) {
    const r = await poll(env, h);
    assert.equal(r.status, 401, JSON.stringify(h));
    assert.equal(r.headers.get("WWW-Authenticate"), 'Bearer realm="live-runner"');
  }
  assert.deepEqual(names, []);
  let r = await poll(env, runner());
  assert.equal(r.status, 200);
  assertApiHeaders(r.headers, "runner 200");
  assert.match(r.json.hub_id, /^[0-9a-f-]{36}$/);
  assert.deepEqual(r.json, { commands: [], poll_ms: 15000, max_cmd_id: 0, hub_id: r.json.hub_id, open_ids: [] });
  r = await poll(env, { ...runner(), "Content-Type": "text/plain" });
  assert.equal(r.status, 415);
  r = await poll(env, runner(), "GET");
  assert.deepEqual([r.status, r.headers.get("Allow")], [405, "POST, PUT"]);
  // the runner token does not open the browser API
  r = await call(`${PROD}/api/live/state`, env, { headers: runner() });
  assert.equal(r.status, 403);
});

test("other /api paths are JSON 404s; non-API paths still go to the assets", async () => {
  const { env, names } = liveEnv();
  for (const p of ["/api", "/api/", "/api/other", "/api/lively", "/api/pdf/x.pdf"]) {
    const r = await call(`${PROD}${p}`, env);
    assert.equal(r.status, 404, p);
    assertApiHeaders(r.headers, p);
  }
  assert.deepEqual(names, []);
  let r = await call(`${PROD}/api/live/nope`, env, { headers: signedIn });
  assert.equal(r.status, 404);
  assertApiHeaders(r.headers, "/api/live/nope");
  r = await call(`${PROD}/live-runner/nope`, env, { method: "POST", headers: runner(), body: {} });
  assert.equal(r.status, 404);
  for (const p of ["/live", "/live/abc", "/live-runnerx", "/apix"]) {
    r = await call(`${PROD}${p}`, env);
    assert.equal(r.json, "asset", p);
  }
});

test("the hub being unreachable is a 503, not a crash", async () => {
  const { env } = liveEnv({
    LIVE_HUB: {
      idFromName: () => "hub",
      get: () => {
        throw new Error("Durable Object reset");
      },
    },
  });
  const r = await call(`${PROD}/api/live/state`, env, { headers: signedIn });
  assert.equal(r.status, 503);
  assertApiHeaders(r.headers, "hub down");
});

test("end to end over HTTP: create, poll, events, results, control, digest", async () => {
  // the local-dev shape: wrangler dev on 127.0.0.1 with LIVE_DEV_EMAIL and a dev token
  const LOCAL = "http://127.0.0.1:8787";
  const { env } = liveEnv({ LIVE_DEV_EMAIL: "dev@localhost" });
  const browserJson = { "Content-Type": "application/json", Origin: LOCAL };

  let r = await call(`${LOCAL}/api/live/searches`, env, {
    method: "POST",
    headers: browserJson,
    body: { query: "scientific claim verification with tables", mode: "quick" },
  });
  assert.equal(r.status, 201);
  const id: string = r.json.id;

  r = await call(`${LOCAL}/live-runner/poll`, env, {
    method: "POST",
    headers: runner(),
    body: { runner_id: "test-runner", version: "0.4.0", busy: false, after_cmd: 0 },
  });
  assert.equal(r.json.poll_ms, 1500);
  assert.deepEqual(r.json.commands[0], {
    cmd_id: 1,
    kind: "search.create",
    search_id: id,
    payload: { query: "scientific claim verification with tables", mode: "quick" },
  });

  const P = "colm:2026/0073cc73e1873b35345209b50a3dab66";
  const meta = { id: P, title: "Tables", authors: [], venue: "COLM 2026", year: 2026, url: null, abstract: null, title_only: true };
  r = await call(`${LOCAL}/live-runner/events`, env, {
    method: "POST",
    headers: runner(),
    body: {
      events: [
        { search_id: id, type: "status", data: { status: "scoring" } },
        { search_id: id, type: "keyword_results", data: { papers: [meta], total_matches: 1 } },
        {
          search_id: id,
          type: "batch_done",
          data: { batch_no: 0, kind: "title", n: 120, seconds: 9, zeros: 119, results: [{ paper: meta, score: 3, variants: ["V0"], why: "tables", batch_no: 0, input: "title" }] },
        },
      ],
    },
  });
  assert.deepEqual(r.json, { ok: true, last_seq: 3, ignored_ids: [] });

  r = await call(`${LOCAL}/api/live/searches/${id}`, env);
  assert.equal(r.status, 200);
  assert.equal(r.json.search.status, "scoring");
  assert.deepEqual(r.json.results.map((x: { paper: { id: string } }) => x.paper.id), [P]);
  assert.deepEqual(r.json.keyword.map((x: { id: string }) => x.id), [P]);
  assert.deepEqual([r.json.results_total, r.json.results_next], [1, null]);
  // the next-page route, with a keyset cursor holding ":" and "/" in the query string
  r = await call(`${LOCAL}/api/live/searches/${id}/results?after=${encodeURIComponent(`3:${P}`)}&limit=10`, env);
  assert.deepEqual([r.status, r.json], [200, { results: [], results_total: 1, results_next: null }]);
  r = await call(`${LOCAL}/api/live/searches/${id}/results?after=nope`, env);
  assert.equal(r.status, 400);
  r = await call(`${LOCAL}/api/live/searches/${id}/events?after=1`, env);
  assert.deepEqual(r.json.events.map((e: { type: string }) => e.type), ["keyword_results", "batch_done"]);

  r = await call(`${LOCAL}/api/live/searches/${id}/control`, env, { method: "POST", headers: browserJson, body: { action: "pause" } });
  assert.deepEqual([r.status, r.json], [200, { ok: true }]);
  r = await call(`${LOCAL}/api/live/digests`, env, { method: "POST", headers: browserJson, body: { paper_ids: [P], search_id: id } });
  assert.deepEqual(r.json, { queued: 1 });
  r = await call(`${LOCAL}/live-runner/poll`, env, {
    method: "POST",
    headers: runner(),
    body: { runner_id: "test-runner", version: "0.4.0", busy: true, after_cmd: 1 },
  });
  assert.deepEqual(r.json.commands.map((c: { kind: string }) => c.kind), ["search.control", "digest.request"]);

  r = await call(`${LOCAL}/live-runner/digests/${encodeURIComponent(P)}`, env, {
    method: "PUT",
    headers: runner(),
    body: { digest: { task: { text: "t", evidence: "e" } }, meta: { level: "abstract" } },
  });
  assert.deepEqual([r.status, r.json], [200, { ok: true }]);
  r = await call(`${LOCAL}/api/live/digests?ids=${encodeURIComponent(P)}`, env);
  assert.deepEqual([r.json.items[0].status, r.json.items[0].level], ["done", "abstract"]);
  r = await call(`${LOCAL}/api/live/digests/${encodeURIComponent(P)}`, env);
  assert.deepEqual(r.json.digest, { task: { text: "t", evidence: "e" } });

  r = await call(`${LOCAL}/api/live/state`, env);
  assert.equal(r.json.runner.online, true);
  assert.equal(r.json.runner.busy, true);
  assert.equal(r.json.searches[0].status, "paused");

  // a stopped search can be resumed from the page
  r = await call(`${LOCAL}/api/live/searches/${id}/control`, env, { method: "POST", headers: browserJson, body: { action: "stop" } });
  assert.equal(r.status, 200);
  r = await call(`${LOCAL}/api/live/searches/${id}/control`, env, { method: "POST", headers: browserJson, body: { action: "resume" } });
  assert.deepEqual([r.status, r.json], [200, { ok: true }]);
  r = await call(`${LOCAL}/api/live/searches/${id}`, env);
  assert.deepEqual([r.json.search.status, r.json.search.finished], ["queued", null]);
});

test("X-Live-Visible: a hidden tab's polling reaches the hub but does not keep the runner hot", async () => {
  const { env } = liveEnv();
  const poll = async () =>
    (await call(`${PROD}/live-runner/poll`, env, { method: "POST", headers: runner(), body: { runner_id: "r1", version: "1", busy: false, after_cmd: 0 } })).json;
  let r = await call(`${PROD}/api/live/state`, env, { headers: { ...signedIn, "X-Live-Visible": "0" } });
  assert.equal(r.status, 200);
  assert.equal((await poll()).poll_ms, 15000);
  r = await call(`${PROD}/api/live/state`, env, { headers: { ...signedIn, "X-Live-Visible": "1" } });
  assert.equal(r.status, 200);
  assert.equal((await poll()).poll_ms, 1500);

  // without the header (an older page) a read counts as visible
  const other = liveEnv().env;
  await call(`${PROD}/api/live/state`, other, { headers: signedIn });
  const p = await call(`${PROD}/live-runner/poll`, other, { method: "POST", headers: runner(), body: { runner_id: "r1", version: "1", busy: false, after_cmd: 0 } });
  assert.equal(p.json.poll_ms, 1500);

  // the day's request count is in /state: every call the hub handled, browser and runner
  r = await call(`${PROD}/api/live/state`, env, { headers: { ...signedIn, "X-Live-Visible": "0" } });
  const b = r.json.budget;
  assert.deepEqual(Object.keys(b).sort(), ["day", "requests", "saver", "soft_limit"]);
  assert.match(b.day, /^\d{4}-\d{2}-\d{2}$/);
  assert.deepEqual([b.requests, b.soft_limit, b.saver], [5, 60000, false]);
});

test("runner events over HTTP: a chunk resent after a lost answer is stored once", async () => {
  const LOCAL = "http://127.0.0.1:8787";
  const devEnv = liveEnv({ LIVE_DEV_EMAIL: "dev@localhost" }).env;
  let r = await call(`${LOCAL}/api/live/searches`, devEnv, {
    method: "POST",
    headers: { "Content-Type": "application/json", Origin: LOCAL },
    body: { query: "claim verification", mode: "quick" },
  });
  const id: string = r.json.id;
  const chunk = {
    runner_id: "runner-abc",
    events: [
      { rseq: 41, search_id: id, type: "status", data: { status: "keyword" } },
      { rseq: 42, search_id: id, type: "status", data: { status: "drafting" } },
    ],
  };
  const send = (body: unknown) => call(`${LOCAL}/live-runner/events`, devEnv, { method: "POST", headers: runner(), body });
  r = await send(chunk);
  assert.deepEqual([r.status, r.json], [200, { ok: true, last_seq: 2, ignored_ids: [] }]);
  r = await send(chunk);
  assert.deepEqual([r.status, r.json], [200, { ok: true, last_seq: 2, duplicates: 2, ignored_ids: [] }]);
  r = await call(`${LOCAL}/api/live/searches/${id}/events`, devEnv);
  assert.equal(r.json.events.length, 2);
  r = await call(`${LOCAL}/live-runner/poll`, devEnv, { method: "POST", headers: runner(), body: { runner_id: "runner-abc", version: "1", busy: false, after_cmd: 0 } });
  assert.deepEqual([r.json.commands.length, r.json.max_cmd_id], [1, 1]);
});

test("sameSecret compares whole values", async () => {
  assert.equal(await sameSecret("abc", "abc"), true);
  assert.equal(await sameSecret("abc", "abd"), false);
  assert.equal(await sameSecret("abc", "abcd"), false);
  assert.equal(await sameSecret("", "a"), false);
});
