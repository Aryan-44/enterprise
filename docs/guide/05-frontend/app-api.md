# Frontend: the `frontend/app/api/[...path]/` folder

One file: the forwarder that carries every `/api` request from the website to the
document service. The square brackets in the folder name are Next.js's way of saying
"any address under `/api/`".

[Back to start](../00-start-here.md) · [Glossary](../01-glossary.md) ·
[frontend/app](app.md) · [Frontend folder](frontend-root.md)

---

## route.js

**Location:** `frontend/app/api/[...path]/route.js` (81 lines)

**In one sentence:** passes every `/api/...` request from your browser on to the
document service and passes the answer back, translating "the service is still
waking up" into a message the website understands.

**Analogy:** a post room. It takes every letter addressed to the back office, adds a
stamp saying which customer sent it, forwards it, and brings the reply back. If the
back office is still closed, it sends a clear note saying "opening shortly" instead
of an unreadable error slip.

**Why it exists:**

- The browser only ever talks to the website's own address, which keeps the
  security policy simple.
- Uploads and streamed answers need to flow through without delay.
- While the document service sleeps, Render returns a raw HTML "502 Bad Gateway"
  page; this file turns that into JSON the app can wait on.
- It tells the document service your real internet address, so rate limits count you
  and not the website server.

**Receives:** any request to `/api/...` from the browser (any method).
**Gives back:** the document service's response, streamed through unchanged; or a
JSON error when the service is starting or unreachable.

**Talks to:**

```mermaid
flowchart LR
    page[page.js] -->|/api requests| route[route.js]
    route -->|forwards with address + secret| be[Document service<br/>Basic_Rag/api.py]
    be --> ci[client_ip.py<br/>trusts the address]
```

**Data:** none stored. It reads two settings: the document service address and the
shared secret.

### For developers

| Part | What it does |
| --- | --- |
| `export const dynamic = "force-dynamic"` | Never cache or pre-build this route |
| `FORWARDED_REQUEST_HEADERS` | Only `accept`, `authorization`, `content-type`, `x-health-token`, `x-request-id` are sent on; Cloudflare's and Render's own headers stay behind (Cloudflare refuses requests carrying `CF-Connecting-IP`) |
| `DROPPED_RESPONSE_HEADERS` | Drops `connection`, `content-encoding`, `content-length`, `keep-alive`, `transfer-encoding` from the reply, which the server recomputes |
| `browserAddress(request)` | The browser's address from `cf-connecting-ip`, then `true-client-ip`, then the right-most non-private `x-forwarded-for` entry (local development) |
| `jsonError(status, code, detail)` | A JSON error in the backend's format |
| `forward(request)` | Builds the outgoing request, adds `x-client-ip` and `x-frontend-proxy-secret` when `FRONTEND_PROXY_SECRET` is set, streams the body (`duplex: "half"`), and maps failures |
| Exports | `forward` handles DELETE, GET, HEAD, PATCH, POST and PUT |

Failure mapping:

- Backend answers 502/503/504 **without** JSON (Render's own page): returns 503
  `{"error_code": "backend_starting"}` with `Retry-After: 5`. The request never
  reached the backend, so the website may safely retry it.
- `fetch` throws (cannot connect): returns 502 `backend_unreachable`, or 499 if the
  browser itself disconnected.
- Anything else, including the backend's own JSON errors, passes through unchanged.

Surprising or fragile:

- Incoming `x-client-ip` / `x-frontend-proxy-secret` headers from a browser are never
  forwarded, because only the allowlisted headers are copied; the route sets its own.
- No timeout is set on the outgoing request. **Not certain:** how long Node's
  built-in `fetch` waits for a slow non-streamed reply; long jobs use streaming, which
  sends a keep-alive every 5 seconds.
- `NEXT_PUBLIC_RAG_API_URL` comes from `next.config.mjs` and is fixed at build time.
