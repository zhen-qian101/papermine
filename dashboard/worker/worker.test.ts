// Worker tests: `npm test` (node --test; Node strips the TypeScript types).
import assert from "node:assert/strict";
import { test } from "node:test";
import { SignJWT, createLocalJWKSet, exportJWK, generateKeyPair } from "jose";
import { normalizeTeamDomain, verifyAccess } from "./access.ts";
import { handle } from "./router.ts";
import { pdfKeyFromPath, rangeBounds } from "./pdf.ts";
import { safeReturnPath } from "./session.ts";

const TEAM = "https://team.cloudflareaccess.com";
const AUD = "aud-tag-123";
const PDF = new TextEncoder().encode("%PDF-1.7 test body %%EOF");

const signer = await generateKeyPair("RS256");
const stranger = await generateKeyPair("RS256");
const jwk = { ...(await exportJWK(signer.publicKey)), kid: "k1", alg: "RS256" };
const keys = createLocalJWKSet({ keys: [jwk] });

async function token(
  opts: { key?: CryptoKey; aud?: string; iss?: string; exp?: number | string } = {},
): Promise<string> {
  return new SignJWT({ email: "owner@example.com" })
    .setProtectedHeader({ alg: "RS256", kid: "k1" })
    .setIssuer(opts.iss ?? TEAM)
    .setAudience(opts.aud ?? AUD)
    .setIssuedAt()
    .setExpirationTime(opts.exp ?? "1h")
    .sign(opts.key ?? signer.privateKey);
}

// Minimal R2 stand-in: single "bytes=a-b" / "bytes=-n" ranges and If-None-Match.
function fakeBucket(objects: Record<string, Uint8Array>) {
  const meta = (key: string, body: Uint8Array) => ({
    key,
    size: body.length,
    httpEtag: `"etag-${key}"`,
    uploaded: new Date("2026-12-03T00:00:00Z"),
    writeHttpMetadata() {},
  });
  return {
    async head(key: string) {
      const b = objects[key];
      return b ? meta(key, b) : null;
    },
    async get(key: string, opts: { range?: Headers; onlyIf?: Headers } = {}) {
      const b = objects[key];
      if (!b) return null;
      const m = meta(key, b);
      if (opts.onlyIf?.get("If-None-Match") === m.httpEtag) return m; // no body
      const r = opts.range?.get("Range");
      if (!r) return { ...m, body: new Blob([b]).stream() };
      const suffix = /^bytes=-(\d+)$/.exec(r);
      const span = /^bytes=(\d+)-(\d*)$/.exec(r);
      if (suffix) {
        const n = Number(suffix[1]);
        return { ...m, range: { suffix: n }, body: new Blob([b.slice(b.length - n)]).stream() };
      }
      if (!span || Number(span[1]) >= b.length) throw new Error("bad range");
      const start = Number(span[1]);
      const end = span[2] ? Math.min(Number(span[2]), b.length - 1) : b.length - 1;
      return {
        ...m,
        range: { offset: start, length: end - start + 1 },
        body: new Blob([b.slice(start, end + 1)]).stream(),
      };
    },
  };
}

function env(over: Partial<Record<string, unknown>> = {}) {
  const assetCalls: string[] = [];
  const e = {
    ASSETS: {
      fetch: async (req: Request) => {
        assetCalls.push(new URL(req.url).pathname);
        return new Response("asset");
      },
    },
    PDFS: fakeBucket({ "acl_2026.acl-long.1.pdf": PDF }),
    ACCESS_TEAM_DOMAIN: TEAM,
    ACCESS_AUD: AUD,
    ...over,
  };
  return { e: e as unknown as Env, assetCalls };
}

const URL_PDF = "https://dash.example.workers.dev/pdf/acl_2026.acl-long.1.pdf";

async function get(url: string, headers: Record<string, string> = {}, e = env().e, method = "GET") {
  return handle(new Request(url, { method, headers }), e, keys);
}

test("non-PDF paths go to the static assets", async () => {
  const { e, assetCalls } = env();
  const r = await handle(new Request("https://dash.example.workers.dev/library"), e, keys);
  assert.equal(await r.text(), "asset");
  assert.deepEqual(assetCalls, ["/library"]);
  // a look-alike prefix is not the PDF route
  await handle(new Request("https://dash.example.workers.dev/pdfx"), e, keys);
  assert.deepEqual(assetCalls, ["/library", "/pdfx"]);
});

test("fails closed when Access is not configured", async () => {
  for (const over of [{ ACCESS_AUD: "" }, { ACCESS_TEAM_DOMAIN: "" }, { ACCESS_TEAM_DOMAIN: "https://evil.example.com" }]) {
    const r = await get(URL_PDF, { "Cf-Access-Jwt-Assertion": await token() }, env(over).e);
    assert.equal(r.status, 503);
  }
});

test("rejects missing, forged, wrong-audience, wrong-issuer and expired tokens", async () => {
  assert.equal((await get(URL_PDF)).status, 403);
  const bad = [
    await token({ key: stranger.privateKey }),
    await token({ aud: "other-app" }),
    await token({ iss: "https://other.cloudflareaccess.com" }),
    await token({ exp: Math.floor(Date.now() / 1000) - 60 }),
    "not-a-jwt",
  ];
  for (const t of bad) {
    const r = await get(URL_PDF, { "Cf-Access-Jwt-Assertion": t });
    assert.equal(r.status, 403, t.slice(0, 20));
    assert.equal(r.headers.get("Cache-Control"), "no-store");
  }
});

test("serves the PDF inline with private caching", async () => {
  const r = await get(URL_PDF, { "Cf-Access-Jwt-Assertion": await token() });
  assert.equal(r.status, 200);
  assert.equal(r.headers.get("Content-Type"), "application/pdf");
  assert.equal(r.headers.get("Content-Disposition"), 'inline; filename="acl_2026.acl-long.1.pdf"');
  assert.equal(r.headers.get("Cache-Control"), "private, max-age=3600");
  assert.equal(r.headers.get("Content-Length"), String(PDF.length));
  assert.equal(r.headers.get("ETag"), '"etag-acl_2026.acl-long.1.pdf"');
  assert.deepEqual(new Uint8Array(await r.arrayBuffer()), PDF);
});

test("byte ranges, revalidation, HEAD and errors", async () => {
  const auth = { "Cf-Access-Jwt-Assertion": await token() };
  let r = await get(URL_PDF, { ...auth, Range: "bytes=0-3" });
  assert.equal(r.status, 206);
  assert.equal(r.headers.get("Content-Range"), `bytes 0-3/${PDF.length}`);
  assert.equal(await r.text(), "%PDF");

  r = await get(URL_PDF, { ...auth, Range: "bytes=-5" });
  assert.equal(r.status, 206);
  assert.equal(r.headers.get("Content-Range"), `bytes ${PDF.length - 5}-${PDF.length - 1}/${PDF.length}`);
  assert.equal(await r.text(), "%%EOF");

  r = await get(URL_PDF, { ...auth, Range: "bytes=9999-" });
  assert.equal(r.status, 416);
  assert.equal(r.headers.get("Content-Range"), `bytes */${PDF.length}`);

  r = await get(URL_PDF, { ...auth, "If-None-Match": '"etag-acl_2026.acl-long.1.pdf"' });
  assert.equal(r.status, 304);
  assert.equal(r.body, null);

  r = await get(URL_PDF, auth, env().e, "HEAD");
  assert.equal(r.status, 200);
  assert.equal(r.headers.get("Content-Length"), String(PDF.length));
  assert.equal(r.body, null);

  r = await get(URL_PDF, auth, env().e, "POST");
  assert.equal(r.status, 405);
  assert.equal(r.headers.get("Allow"), "GET, HEAD");

  for (const p of ["/pdf/missing.pdf", "/pdf/a/b.pdf", "/pdf/notes.txt", "/pdf/..%2Fsecret.pdf", "/pdf"]) {
    r = await get(`https://dash.example.workers.dev${p}`, auth);
    assert.equal(r.status, 404, p);
  }
});

test("helpers", () => {
  assert.equal(normalizeTeamDomain(" https://Team.cloudflareaccess.com/ "), TEAM);
  assert.equal(normalizeTeamDomain("http://team.cloudflareaccess.com"), null);
  assert.equal(normalizeTeamDomain("https://team.cloudflareaccess.com.evil.io"), null);
  assert.equal(pdfKeyFromPath("/pdf/openreview_S58vxHCoNU.pdf"), "openreview_S58vxHCoNU.pdf");
  assert.equal(pdfKeyFromPath("/pdf/%E2%80%A6.pdf"), null);
  assert.equal(pdfKeyFromPath("/pdf/%ZZ.pdf"), null);
  assert.deepEqual(rangeBounds({ offset: 10, length: 5 }, 100), [10, 14]);
  assert.deepEqual(rangeBounds({ offset: 90 }, 100), [90, 99]);
  assert.deepEqual(rangeBounds({ suffix: 200 }, 100), [0, 99]);
});

test("verifyAccess returns the signed-in email", async () => {
  const req = new Request(URL_PDF, { headers: { "Cf-Access-Jwt-Assertion": await token() } });
  assert.deepEqual(await verifyAccess(req, { teamDomain: TEAM, aud: AUD }, keys), {
    ok: true,
    email: "owner@example.com",
  });
});

test("/pdf/login sends a signed-in visitor back to a same-origin path", async () => {
  const auth = { "Cf-Access-Jwt-Assertion": await token() };
  const base = "https://dash.example.workers.dev/pdf/login";
  let r = await get(`${base}?return=${encodeURIComponent("/library?score=3#top")}`, auth);
  assert.equal(r.status, 302);
  assert.equal(r.headers.get("Location"), "/library?score=3#top");
  assert.equal(r.headers.get("Cache-Control"), "no-store");
  for (const ret of ["https://evil.example.com/", "//evil.example.com/x", "/\\evil.example.com", "javascript:alert(1)", "/pdf/login?return=/x", ""]) {
    r = await get(`${base}?return=${encodeURIComponent(ret)}`, auth);
    assert.equal(r.headers.get("Location"), "/", ret);
  }
  r = await get(base, auth);
  assert.equal(r.headers.get("Location"), "/");
  // still behind the JWT check
  assert.equal((await get(base)).status, 403);
});

test("/pdf/whoami reports the signed-in email and is never cached", async () => {
  const r = await get("https://dash.example.workers.dev/pdf/whoami", { "Cf-Access-Jwt-Assertion": await token() });
  assert.equal(r.status, 200);
  assert.equal(r.headers.get("Content-Type"), "application/json; charset=utf-8");
  assert.equal(r.headers.get("Cache-Control"), "no-store");
  assert.deepEqual(await r.json(), { email: "owner@example.com" });
  assert.equal((await get("https://dash.example.workers.dev/pdf/whoami")).status, 403);
  assert.equal((await get("https://dash.example.workers.dev/pdf/whoami", { "Cf-Access-Jwt-Assertion": await token() }, env({ ACCESS_AUD: "" }).e)).status, 503);
});

test("safeReturnPath", () => {
  const o = "https://dash.example.workers.dev";
  assert.equal(safeReturnPath("/paper/acl%3A1?sel=x", o), "/paper/acl%3A1?sel=x");
  assert.equal(safeReturnPath("/pdf/a.pdf", o), "/pdf/a.pdf");
  for (const bad of [null, "", "library", "//x.io", "/\\x.io", "/a\nb", "https://dash.example.workers.dev/", "/pdf/login"]) {
    assert.equal(safeReturnPath(bad, o), "/", String(bad));
  }
});
