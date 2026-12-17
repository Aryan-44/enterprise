// Forwards every /api request to the backend, streaming both ways (uploads in,
// answers out). While the backend is asleep or starting, Render answers with its
// own HTML 502 page; that becomes a JSON error the app knows how to wait for.

export const dynamic = "force-dynamic";

const BACKEND_URL = process.env.NEXT_PUBLIC_RAG_API_URL;
const STARTING = "Starting the document service. This can take a minute or two; please try again shortly.";

// Only these reach the backend: Cloudflare's and Render's own headers stay here
// (Cloudflare refuses requests that carry its CF-Connecting-IP header).
const FORWARDED_REQUEST_HEADERS = ["accept", "authorization", "content-type", "x-health-token", "x-request-id"];
// The server recomputes these for the body it sends; copying them would be wrong.
const DROPPED_RESPONSE_HEADERS = ["connection", "content-encoding", "content-length", "keep-alive", "transfer-encoding"];

const PRIVATE_ADDRESS = /^(10\.|127\.|169\.254\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|::1$|f[cd][0-9a-f]{2}:|fe80:)/i;
const ADDRESS = /^[0-9a-f.:]+$/i;

// Render serves through Cloudflare, which sets CF-Connecting-IP to the browser's
// address and refuses requests that try to set it themselves. X-Forwarded-For keeps
// whatever the browser sent, so it is only a fallback (local development).
function browserAddress(request) {
  for (const name of ["cf-connecting-ip", "true-client-ip"]) {
    const value = (request.headers.get(name) || "").trim();
    if (ADDRESS.test(value)) return value;
  }
  const entries = (request.headers.get("x-forwarded-for") || "").split(",").map((entry) => entry.trim());
  return entries.reverse().find((entry) => ADDRESS.test(entry) && !PRIVATE_ADDRESS.test(entry)) || "";
}

function jsonError(status, errorCode, detail, headers = {}) {
  return Response.json({ detail, error_code: errorCode }, { status, headers });
}

async function forward(request) {
  const url = new URL(request.url);
  const headers = new Headers();
  for (const name of FORWARDED_REQUEST_HEADERS) {
    const value = request.headers.get(name);
    if (value) headers.set(name, value);
  }
  // Every request reaches the backend from this server's address, so the browser's
  // own address goes with it for the backend's per-address rate limit, vouched for
  // by the secret the two services share.
  const secret = process.env.FRONTEND_PROXY_SECRET;
  const address = browserAddress(request);
  if (secret && address) {
    headers.set("x-client-ip", address);
    headers.set("x-frontend-proxy-secret", secret);
  }

  const hasBody = !["GET", "HEAD"].includes(request.method);
  let upstream;
  try {
    upstream = await fetch(`${BACKEND_URL}${url.pathname}${url.search}`, {
      method: request.method,
      headers,
      body: hasBody ? request.body : undefined,
      duplex: hasBody ? "half" : undefined,
      redirect: "manual",
      cache: "no-store",
      signal: request.signal,
    });
  } catch {
    if (request.signal.aborted) return new Response(null, { status: 499 });
    return jsonError(502, "backend_unreachable", "The document service could not be reached. Please try again.");
  }

  const contentType = upstream.headers.get("content-type") || "";
  if ([502, 503, 504].includes(upstream.status) && !contentType.includes("application/json")) {
    // Render's own page: the request never reached the backend.
    await upstream.body?.cancel();
    return jsonError(503, "backend_starting", STARTING, { "Retry-After": "5", "Cache-Control": "no-store" });
  }

  const responseHeaders = new Headers(upstream.headers);
  for (const name of DROPPED_RESPONSE_HEADERS) responseHeaders.delete(name);
  return new Response(upstream.body, { status: upstream.status, headers: responseHeaders });
}

export { forward as DELETE, forward as GET, forward as HEAD, forward as PATCH, forward as POST, forward as PUT };
