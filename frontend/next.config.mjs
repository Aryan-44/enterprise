const backendUrl = (
  process.env.RAG_API_URL ||
  (process.env.NODE_ENV === "production"
    ? "https://llm-wiki-iub2.onrender.com"
    : "http://127.0.0.1:8000")
).replace(/\/+$/, "");

// On every response, including API calls. The Content-Security-Policy
// is set per page by middleware.js, because it carries a fresh nonce.
const securityHeaders = [
  { key: "Strict-Transport-Security", value: "max-age=63072000; includeSubDomains" },
  { key: "X-Frame-Options", value: "DENY" },
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
  { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
];

/** @type {import('next').NextConfig} */
const nextConfig = {
  outputFileTracingRoot: process.cwd(),
  poweredByHeader: false,
  async headers() {
    return [{ source: "/:path*", headers: securityHeaders }];
  },
  // The browser pings the backend directly to wake it on Render, because
  // proxied requests do not wake a sleeping service.
  env: {
    NEXT_PUBLIC_RAG_API_URL: backendUrl,
  },
  // /api requests are forwarded by app/api/[...path]/route.js.
};

export default nextConfig;
