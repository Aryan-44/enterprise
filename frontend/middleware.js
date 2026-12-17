import { NextResponse } from "next/server";

function originOf(url) {
  try {
    return new URL(url).origin;
  } catch {
    return "";
  }
}

// A fresh nonce per page load lets Next.js's own scripts run while any other
// inline or injected script is blocked. Next.js reads the nonce from this header.
function withContentSecurityPolicy(request) {
  const nonce = btoa(crypto.randomUUID());
  const isDevelopment = process.env.NODE_ENV === "development";
  // Supabase for sign-in, and the backend directly for the wake-up ping.
  const connections = [
    "'self'",
    originOf(process.env.NEXT_PUBLIC_SUPABASE_URL),
    originOf(process.env.NEXT_PUBLIC_RAG_API_URL),
  ].filter(Boolean);
  const policy = [
    "default-src 'self'",
    `script-src 'self' 'nonce-${nonce}' 'strict-dynamic'${isDevelopment ? " 'unsafe-eval'" : ""}`,
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
    "font-src 'self' https://fonts.gstatic.com",
    "img-src 'self' data: blob:",
    `connect-src ${connections.join(" ")}`,
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
    ...(isDevelopment ? [] : ["upgrade-insecure-requests"]),
  ].join("; ");

  const requestHeaders = new Headers(request.headers);
  requestHeaders.set("x-nonce", nonce);
  requestHeaders.set("Content-Security-Policy", policy);
  const response = NextResponse.next({ request: { headers: requestHeaders } });
  response.headers.set("Content-Security-Policy", policy);
  return response;
}

export const middleware = withContentSecurityPolicy;

export const config = {
  // Pages only: API calls are forwarded by app/api/[...path]/route.js, and static
  // files carry no scripts of their own.
  matcher: [
    {
      source: "/((?!api/|_next/static|_next/image|favicon.ico).*)",
      missing: [
        { type: "header", key: "next-router-prefetch" },
        { type: "header", key: "purpose", value: "prefetch" },
      ],
    },
  ],
};
