// GET/HEAD /pdf/<key> -> the PDF from the private R2 bucket, inline, with byte
// ranges (browser PDF viewers fetch large files in ranges) and ETag revalidation.
// Callers must have passed the Access check first (see index.ts).

/** Object keys are the pipeline's filesystem-safe ids + ".pdf" (papermine/pipeline/r2.py). */
export const PDF_KEY = /^[A-Za-z0-9._-]{1,200}\.pdf$/;

const BASE_HEADERS: Record<string, string> = {
  "Content-Type": "application/pdf",
  "Cache-Control": "private, max-age=3600",
  "Accept-Ranges": "bytes",
  "X-Content-Type-Options": "nosniff",
  "Referrer-Policy": "no-referrer",
  "Cross-Origin-Resource-Policy": "same-origin",
  "X-Robots-Tag": "noindex, nofollow",
};

export function text(status: number, body: string, extra: Record<string, string> = {}): Response {
  return new Response(body + "\n", {
    status,
    headers: {
      "Content-Type": "text/plain; charset=utf-8",
      "Cache-Control": "no-store",
      "X-Content-Type-Options": "nosniff",
      ...extra,
    },
  });
}

/** The key in /pdf/<key>, or null for anything else (bad characters, nested paths, ...). */
export function pdfKeyFromPath(pathname: string): string | null {
  const m = /^\/pdf\/([^/]+)$/.exec(pathname);
  if (!m) return null;
  let key: string;
  try {
    key = decodeURIComponent(m[1]);
  } catch {
    return null;
  }
  return PDF_KEY.test(key) ? key : null;
}

/** Content-Range for an R2 range on an object of `size` bytes: [start, end] inclusive. */
export function rangeBounds(range: R2Range, size: number): [number, number] {
  if ("suffix" in range && range.suffix !== undefined) {
    return [Math.max(0, size - range.suffix), size - 1];
  }
  const start = "offset" in range && range.offset !== undefined ? range.offset : 0;
  const len = "length" in range && range.length !== undefined ? range.length : size - start;
  return [start, Math.min(size, start + len) - 1];
}

function headersFor(obj: R2Object, key: string): Headers {
  const h = new Headers(BASE_HEADERS);
  h.set("ETag", obj.httpEtag);
  h.set("Last-Modified", obj.uploaded.toUTCString());
  h.set("Content-Disposition", `inline; filename="${key}"`);
  return h;
}

export async function servePdf(request: Request, bucket: R2Bucket, key: string): Promise<Response> {
  if (request.method === "HEAD") {
    const head = await bucket.head(key);
    if (!head) return text(404, "No such PDF.");
    const h = headersFor(head, key);
    h.set("Content-Length", String(head.size));
    return new Response(null, { status: 200, headers: h });
  }
  let obj: R2Object | R2ObjectBody | null;
  try {
    obj = await bucket.get(key, { range: request.headers, onlyIf: request.headers });
  } catch {
    // R2 rejects unsatisfiable / malformed ranges
    const head = await bucket.head(key);
    if (!head) return text(404, "No such PDF.");
    return text(416, "Range not satisfiable.", { "Content-Range": `bytes */${head.size}` });
  }
  if (!obj) return text(404, "No such PDF.");
  const h = headersFor(obj, key);
  if (!("body" in obj)) {
    // a conditional header did not match: unchanged (If-None-Match / If-Modified-Since) or 412
    const revalidating = request.headers.has("If-None-Match") || request.headers.has("If-Modified-Since");
    h.delete("Content-Type");
    return new Response(null, { status: revalidating ? 304 : 412, headers: h });
  }
  if (request.headers.has("Range") && obj.range) {
    const [start, end] = rangeBounds(obj.range, obj.size);
    h.set("Content-Range", `bytes ${start}-${end}/${obj.size}`);
    h.set("Content-Length", String(end - start + 1));
    return new Response(obj.body, { status: 206, headers: h });
  }
  h.set("Content-Length", String(obj.size));
  return new Response(obj.body, { status: 200, headers: h });
}
