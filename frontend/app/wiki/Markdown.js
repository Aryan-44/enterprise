import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

const WIKI_LINK = /\[\[([a-z0-9]+(?:-[a-z0-9]+)*)\]\]/g;
const WIKI_HREF = "#wiki/";

function escapeLinkText(text) {
  return text.replace(/[[\]\\]/g, "\\$&");
}

// Text written by the AI, from wiki pages or answers. Raw HTML is shown as text, web
// links and images are shown as plain text (a document could otherwise make the page
// load or link to anything), and [[slug]] links open the wiki page when onOpenPage is given.
export default function Markdown({ children, className, onOpenPage, titles = {} }) {
  const text = (children || "").replace(
    WIKI_LINK,
    (_, slug) => `[${escapeLinkText(titles[slug] || slug)}](${WIKI_HREF}${slug})`,
  );
  return (
    <div className={className}>
      <ReactMarkdown
        components={{
          a({ children: label, href }) {
            if (onOpenPage && href?.startsWith(WIKI_HREF)) {
              return (
                <button className="wiki-link" onClick={() => onOpenPage(href.slice(WIKI_HREF.length))} type="button">
                  {label}
                </button>
              );
            }
            return <span>{label}</span>;
          },
          img({ alt }) {
            return alt ? <span>{alt}</span> : null;
          },
        }}
        remarkPlugins={[remarkGfm]}
        skipHtml
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}
