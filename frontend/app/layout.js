import "./globals.css";

// Rendered per request, so each page gets the Content-Security-Policy nonce
// from middleware.js; a page built ahead of time could not carry it.
export const dynamic = "force-dynamic";

export const metadata = {
  title: "LLM WIKI",
  description: "Ask questions about your PDF, DOCX and web page documents, with answers that cite their sources.",
};

export default function RootLayout({ children }) {
  return (
    <html lang="en" suppressHydrationWarning>
      <body>{children}</body>
    </html>
  );
}
