# Frontend: the `frontend/` folder

The files at the top of the website's folder: the security-policy file, and the
configuration that tells Next.js how to build and run the site. The pages themselves
are in [frontend/app](app.md).

[Back to start](../00-start-here.md) · [Glossary](../01-glossary.md) ·
[frontend/app](app.md) · [/api forwarder](app-api.md)

---

## middleware.js (a file we wrote)

**Location:** `frontend/middleware.js` (58 lines)

**In one sentence:** before every page is sent to your browser, it attaches a
security policy saying where the page may load scripts and fonts from and which
servers it may talk to.

**Analogy:** a doorman who hands every visitor a guest list: "you may only talk to
these people, and only accept notes signed with today's code word". Any script that
isn't signed with that page's one-time code word is refused.

**Why it exists:** if someone managed to slip malicious code into the page, the
browser would refuse to run it or let it send your data elsewhere. Without this
file, pages would have no [Content Security Policy](../01-glossary.md#csp-content-security-policy).

**Receives:** each request for a page (not for `/api`, static files or images).
**Gives back:** the same request with a fresh one-time code (a "nonce") for Next.js,
and the response with a `Content-Security-Policy` header.

**Talks to:**

```mermaid
flowchart LR
    req([Page request]) --> mw[middleware.js]
    mw -->|nonce| layout[layout.js + page.js]
    mw -->|policy header| browser([Browser])
```

**Data:** none stored. It reads the public Supabase and document service addresses
to build the list of allowed connections.

### For developers

| Part | What it does |
| --- | --- |
| `originOf(url)` | The scheme + host of an address, or an empty string |
| `withContentSecurityPolicy(request)` | Makes a random nonce, builds the policy, passes both to Next.js in request headers (`x-nonce`, `Content-Security-Policy`) and sets the policy on the response |
| `middleware` | Exported as `withContentSecurityPolicy` |
| `config.matcher` | Pages only: excludes `api/`, `_next/static`, `_next/image`, `favicon.ico` and link prefetches |

The policy: `default-src 'self'`; scripts only with the nonce (`'strict-dynamic'`,
plus `'unsafe-eval'` in development for hot reload); styles from the site and Google
Fonts (inline styles allowed); fonts from Google; images from the site, `data:` and
`blob:`; connections only to the site, the Supabase project and the document service
(for the wake-up ping); no plugins, no `<base>` changes, forms only to the site, no
framing; `upgrade-insecure-requests` in production.

Surprising or fragile:

- It only works because `layout.js` forces per-request rendering
  (`dynamic = "force-dynamic"`). A statically built page would carry no nonce and its
  scripts would be blocked.
- `'unsafe-inline'` is allowed for styles; React sets some inline styles.
- If the Supabase address or the document service address changes, the site must be
  rebuilt, because both are fixed at build time.

---

## Configuration files (brief)

### next.config.mjs

Tells Next.js how to run the site:

- Works out the document service's address: `RAG_API_URL` if set, otherwise the
  live address in production or `http://127.0.0.1:8000` locally. It publishes the
  result to the page as `NEXT_PUBLIC_RAG_API_URL`.
- Adds security headers to every response: HSTS, `X-Frame-Options: DENY`,
  `nosniff`, Referrer-Policy and Permissions-Policy.
- Hides the "X-Powered-By: Next.js" header (`poweredByHeader: false`).

`/api` requests are forwarded by [route.js](app-api.md), not by a rewrite rule here.

### package.json

The list of software the website needs and the commands to run it:

- **Libraries:** `next` (the toolkit), `react` and `react-dom` (the screen),
  `@supabase/supabase-js` (sign-in), `react-markdown` and `remark-gfm` (showing wiki
  pages and answers as formatted Markdown, see [Markdown.js](wiki.md#markdownjs)), and
  `eslint` for code checks.
- **Commands:** `npm run dev` (local development), `npm run build`, `npm run start`
  (how Render runs it, on all network interfaces), `npm run lint`.
- **Pinned version:** an `overrides` entry pins a minimum version of `postcss`.
  **Not certain:** the reason isn't written down; it is most likely a security fix
  in that library.

### eslint.config.mjs

Settings for ESLint, a tool that checks the code for mistakes. It uses the
recommended rules, allows unused variables whose names start with a capital letter,
enables JSX for `app/**/*.js`, and declares which browser and Node.js built-ins each
file may use (for example `fetch`, `Headers`, `crypto`).

---

## Generated and third-party files (not explained one by one)

These are created by tools and are not edited by hand:

| Item | What it is |
| --- | --- |
| `package-lock.json` | The exact version of every library (and their libraries) that was installed, so every install is identical. Written by `npm install` |
| `node_modules/` | The installed libraries themselves. Created by `npm install`; never committed |
| `.next/` | The built website, made by `npm run build` or `npm run dev`. Never committed |
| `.env.local` | Local settings for development (the public Supabase values). Never committed; see [07 Configuration](../07-configuration-and-deployment.md) |
