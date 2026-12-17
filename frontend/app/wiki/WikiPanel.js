"use client";

import { useEffect, useState } from "react";

import Markdown from "./Markdown";
import { ACTIVE_STATUSES, formatDate, ingestJobsByDocument } from "./status";

const GROUPS = [
  ["source_summary", "Sources"],
  ["concept", "Concepts"],
  ["entity", "Entities"],
];
const EVENT_LABELS = {
  document_added: "Document added",
  document_removed: "Document removed",
  lint_fix: "Maintenance",
  conflict_resolved: "Conflict settled",
};

async function readJson(response, fallback) {
  const data = (response.headers.get("content-type") || "").includes("application/json")
    ? await response.json()
    : null;
  if (!response.ok) throw new Error(typeof data?.detail === "string" ? data.detail : fallback);
  return data;
}

// The page's Markdown without its title and summary lines, which are shown above it.
function pageBody(content) {
  return (content || "").replace(/^# .*\n+(> .*\n+)?/, "");
}

// The chat's wiki: its index, pages with their history, the changelog and conflicts.
// `view` is {kind: "index"} or {kind: "page" | "history", slug} or {kind: "changelog" | "conflicts"}.
export default function WikiPanel({ api, chatId, documents, onChanged, onViewChange, overview, view, wikiEnabled }) {
  const titles = Object.fromEntries((overview?.pages || []).map((page) => [page.slug, page.title]));
  const openPage = (slug) => onViewChange({ kind: "page", slug });

  if (!wikiEnabled) {
    return (
      <div className="wiki-panel">
        <p className="wiki-empty">
          The wiki is turned off on this server. When it is on, each document you add is
          written up as linked pages here.
        </p>
      </div>
    );
  }
  if (!overview) {
    return <div className="wiki-panel"><p className="wiki-empty">Loading the wiki...</p></div>;
  }

  let content;
  if (view.kind === "page") {
    content = <WikiPage api={api} chatId={chatId} onOpenPage={openPage} onViewChange={onViewChange} slug={view.slug} titles={titles} />;
  } else if (view.kind === "history") {
    content = <WikiHistory api={api} chatId={chatId} onOpenPage={openPage} slug={view.slug} title={titles[view.slug]} />;
  } else if (view.kind === "changelog") {
    content = <WikiChangelog api={api} chatId={chatId} onOpenPage={openPage} titles={titles} />;
  } else if (view.kind === "conflicts") {
    content = <WikiConflicts api={api} chatId={chatId} onChanged={onChanged} onOpenPage={openPage} overview={overview} />;
  } else if (view.kind === "lint") {
    content = <WikiCheck api={api} chatId={chatId} onOpenPage={openPage} onViewChange={onViewChange} />;
  } else {
    content = (
      <WikiIndex
        api={api}
        chatId={chatId}
        documents={documents}
        onChanged={onChanged}
        onOpenPage={openPage}
        onViewChange={onViewChange}
        overview={overview}
      />
    );
  }
  return (
    <div className="wiki-panel">
      {view.kind !== "index" && (
        <button className="wiki-back" onClick={() => onViewChange({ kind: "index" })} type="button">
          ← Wiki index
        </button>
      )}
      {content}
    </div>
  );
}

function WikiIndex({ api, chatId, documents, onChanged, onOpenPage, onViewChange, overview }) {
  const [building, setBuilding] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [error, setError] = useState("");
  const jobs = ingestJobsByDocument(overview.jobs);
  const missing = documents.filter((document) => !jobs[document.documentId]);
  const active = overview.jobs.filter((job) => job.kind === "ingest" && ACTIVE_STATUSES.includes(job.status)).length;
  const resolving = overview.jobs.filter((job) => job.kind === "resolve" && ACTIVE_STATUSES.includes(job.status)).length;
  // Only the latest choice matters: an older failure is settled by choosing again.
  const failedChoice = [...overview.jobs].reverse().find((job) => job.kind === "resolve");
  const paused = overview.jobs.filter((job) => job.status === "waiting_for_allowance").length;
  const failed = Object.values(jobs).filter((job) => job.status === "failed").length;
  // Removals have no document left in the chat to show their state on, so they show here.
  const removals = overview.jobs.filter((job) => job.kind === "remove");
  const failedRemovals = removals.filter((job) => job.status === "failed");
  const runningRemovals = removals.filter((job) => ACTIVE_STATUSES.includes(job.status));

  async function retryRemoval(job) {
    setError("");
    try {
      await readJson(
        await api(`/api/documents/${job.document_id}/wiki/retry`, { method: "POST" }),
        "Could not retry the removal.",
      );
      onChanged();
    } catch (retryError) {
      setError(retryError.message);
    }
  }
  const conflicts = overview.pages.reduce((total, page) => total + page.conflicts, 0);
  const listed = overview.pages.filter((page) => !["index", "changelog"].includes(page.page_type));

  async function exportWiki() {
    setExporting(true);
    setError("");
    try {
      const response = await api(`/api/chats/${chatId}/wiki/export`);
      if (!response.ok) await readJson(response, "Could not export the wiki.");
      const disposition = response.headers.get("content-disposition") || "";
      const filename = /filename="([^"]+)"/.exec(disposition)?.[1] || "wiki.md";
      const url = URL.createObjectURL(await response.blob());
      const link = window.document.createElement("a");
      link.href = url;
      link.download = filename;
      link.click();
      URL.revokeObjectURL(url);
    } catch (exportError) {
      setError(exportError.message);
    } finally {
      setExporting(false);
    }
  }

  async function build() {
    setBuilding(true);
    setError("");
    try {
      await readJson(await api(`/api/chats/${chatId}/wiki/build`, { method: "POST" }), "Could not start the wiki.");
      onChanged();
    } catch (buildError) {
      setError(buildError.message);
    } finally {
      setBuilding(false);
    }
  }

  return (
    <>
      <div className="wiki-toolbar">
        <button className="wiki-tool" onClick={() => onViewChange({ kind: "lint" })} type="button">
          Check the wiki
        </button>
        <button className="wiki-tool" onClick={() => onViewChange({ kind: "changelog" })} type="button">
          Changelog
        </button>
        {listed.length > 0 && (
          <button className="wiki-tool" disabled={exporting} onClick={exportWiki} type="button">
            {exporting ? "Exporting..." : "Export .md"}
          </button>
        )}
        {conflicts > 0 && (
          <button className="wiki-tool warning" onClick={() => onViewChange({ kind: "conflicts" })} type="button">
            {conflicts} conflict{conflicts === 1 ? "" : "s"}
          </button>
        )}
      </div>
      {active > 0 && (
        <p className="wiki-note" role="status">
          <span className="upload-spinner small" aria-hidden="true" /> Updating the wiki: {active} document
          {active === 1 ? "" : "s"} in progress. New pages appear here when each is done.
        </p>
      )}
      {paused > 0 && (
        <p className="wiki-note paused" role="status">
          Paused: the AI service&apos;s daily limit is used up, so {paused === 1 ? "1 document waits" : `${paused} documents wait`}{" "}
          to be added to the wiki. This continues automatically when the limit resets, usually within a day.
          Questions still work and are answered from the documents.
        </p>
      )}
      {resolving > 0 && (
        <p className="wiki-note" role="status">
          <span className="upload-spinner small" aria-hidden="true" /> Applying your choice in a conflict…
        </p>
      )}
      {failedChoice?.status === "failed" && conflicts > 0 && (
        <p className="wiki-note failed" role="status">
          Your last choice in a conflict could not be applied. {failedChoice.error} Choose again in Conflicts.
        </p>
      )}
      {runningRemovals.map((job) => (
        <p className="wiki-note" key={job.document_id} role="status">
          <span className="upload-spinner small" aria-hidden="true" /> Taking {job.progress?.filename || "a deleted document"}{" "}
          out of the wiki…
        </p>
      ))}
      {failedRemovals.map((job) => (
        <div className="wiki-note failed" key={job.document_id} role="status">
          <span>
            {job.progress?.filename || "A deleted document"} could not be taken out of the wiki, so its pages are
            still shown. {job.error}
          </span>
          <button className="retry-button" onClick={() => retryRemoval(job)} type="button">Retry</button>
        </div>
      ))}
      {failed > 0 && (
        <p className="wiki-note failed" role="status">
          {failed === 1 ? "1 document" : `${failed} documents`} could not be added to the wiki. Use Retry next to
          {failed === 1 ? " it" : " them"} in the Chat tab.
        </p>
      )}
      {missing.length > 0 && (
        <div className="wiki-note">
          <span>
            {missing.length} document{missing.length === 1 ? " is" : "s are"} not in the wiki yet.
          </span>
          <button className="retry-button" disabled={building} onClick={build} type="button">
            {building ? "Starting..." : "Add to the wiki"}
          </button>
        </div>
      )}
      {error && <p className="error-message" role="alert">{error}</p>}
      {listed.length === 0 ? (
        <p className="wiki-empty">
          {active > 0 || paused > 0
            ? "No wiki pages yet. They appear here when the update above finishes."
            : "No wiki pages yet. They appear a few minutes after a document is added."}
        </p>
      ) : (
        GROUPS.map(([type, heading]) => {
          const pages = listed.filter((page) => page.page_type === type);
          return pages.length === 0 ? null : (
            <section className="wiki-group" key={type}>
              <h2>{heading}</h2>
              <ul>
                {pages.map((page) => (
                  <li key={page.slug}>
                    <button className="wiki-link" onClick={() => onOpenPage(page.slug)} type="button">
                      {page.title}
                    </button>
                    {page.conflicts > 0 && <span className="wiki-badge">conflict</span>}
                    <span className="wiki-summary">{page.summary}</span>
                  </li>
                ))}
              </ul>
            </section>
          );
        })
      )}
    </>
  );
}

function useWikiData(api, url, fallback) {
  const [state, setState] = useState({ data: null, error: "" });
  useEffect(() => {
    let current = true;
    setState({ data: null, error: "" });
    api(url)
      .then((response) => readJson(response, fallback))
      .then((data) => current && setState({ data, error: "" }))
      .catch((error) => current && setState({ data: null, error: error.message || fallback }));
    return () => {
      current = false;
    };
  }, [url]);
  return state;
}

function WikiPage({ api, chatId, onOpenPage, onViewChange, slug, titles }) {
  const { data: page, error } = useWikiData(api, `/api/chats/${chatId}/wiki/pages/${slug}`, "Could not load the page.");
  if (error) return <p className="error-message" role="alert">{error}</p>;
  if (!page) return <p className="wiki-empty">Loading...</p>;
  return (
    <article className="wiki-page">
      {page.removed && <p className="wiki-note">This page was removed. Its history is still available.</p>}
      <h2>{page.title}</h2>
      {page.summary && <p className="wiki-page-summary">{page.summary}</p>}
      <div className="wiki-page-meta">
        <span>Version {page.version} · updated {formatDate(page.updated_at)}</span>
        <button className="wiki-tool" onClick={() => onViewChange({ kind: "history", slug })} type="button">
          History ({page.versions.length})
        </button>
      </div>
      <Markdown className="wiki-content" onOpenPage={onOpenPage} titles={titles}>
        {pageBody(page.content)}
      </Markdown>
      {page.backlinks.length > 0 && (
        <p className="wiki-backlinks">
          Linked from:{" "}
          {page.backlinks.map((link, index) => (
            <span key={link.slug}>
              {index > 0 && ", "}
              <button className="wiki-link" onClick={() => onOpenPage(link.slug)} type="button">{link.title}</button>
            </span>
          ))}
        </p>
      )}
    </article>
  );
}

function DiffLine({ line }) {
  const kind = line.startsWith("+++") || line.startsWith("---")
    ? "meta"
    : line.startsWith("+")
      ? "added"
      : line.startsWith("-")
        ? "removed"
        : line.startsWith("@@")
          ? "meta"
          : "same";
  return <span className={`wiki-diff-line ${kind}`}>{line || " "}</span>;
}

function WikiHistory({ api, chatId, onOpenPage, slug, title }) {
  const { data: page, error } = useWikiData(api, `/api/chats/${chatId}/wiki/pages/${slug}`, "Could not load the history.");
  const [selected, setSelected] = useState(null);
  const [diff, setDiff] = useState({ lines: null, error: "" });

  useEffect(() => {
    if (!selected) return undefined;
    let current = true;
    setDiff({ lines: null, error: "" });
    const url = `/api/chats/${chatId}/wiki/pages/${slug}/versions/${selected}`
      + (selected > 1 ? `?diff_from=${selected - 1}` : "");
    api(url)
      .then((response) => readJson(response, "Could not load this version."))
      .then((version) => current && setDiff({ lines: version.diff || version.content.split("\n"), error: "" }))
      .catch((loadError) => current && setDiff({ lines: null, error: loadError.message }));
    return () => {
      current = false;
    };
  }, [selected]);

  if (error) return <p className="error-message" role="alert">{error}</p>;
  if (!page) return <p className="wiki-empty">Loading...</p>;
  return (
    <section className="wiki-page">
      <h2>
        History of{" "}
        <button className="wiki-link" onClick={() => onOpenPage(slug)} type="button">{title || page.title}</button>
      </h2>
      <ol className="wiki-versions">
        {page.versions.map((version) => (
          <li key={version.version}>
            <button
              aria-pressed={selected === version.version}
              className={`wiki-version${selected === version.version ? " active" : ""}`}
              onClick={() => setSelected(version.version)}
              type="button"
            >
              <strong>Version {version.version}</strong> · {formatDate(version.changed_at)}
              <span>{version.reason}</span>
            </button>
          </li>
        ))}
      </ol>
      {selected && (
        <div className="wiki-diff" aria-label={`Changes in version ${selected}`}>
          <p className="wiki-diff-title">
            {selected > 1 ? `Changes from version ${selected - 1} to ${selected}` : "The first version"}
          </p>
          {diff.error && <p className="error-message" role="alert">{diff.error}</p>}
          {diff.lines ? (
            <pre>{diff.lines.map((line, index) => <DiffLine key={index} line={line} />)}</pre>
          ) : (
            !diff.error && <p className="wiki-empty">Loading...</p>
          )}
        </div>
      )}
    </section>
  );
}

function WikiChangelog({ api, chatId, onOpenPage, titles }) {
  const { data: entries, error } = useWikiData(api, `/api/chats/${chatId}/wiki/changelog`, "Could not load the changelog.");
  if (error) return <p className="error-message" role="alert">{error}</p>;
  if (!entries) return <p className="wiki-empty">Loading...</p>;

  const pages = (slugs) =>
    slugs.map((slug, index) => (
      <span key={slug}>
        {index > 0 && ", "}
        {titles[slug] ? (
          <button className="wiki-link" onClick={() => onOpenPage(slug)} type="button">{titles[slug]}</button>
        ) : (
          slug
        )}
      </span>
    ));

  return (
    <section className="wiki-page">
      <h2>Changelog</h2>
      {entries.length === 0 && <p className="wiki-empty">No changes yet.</p>}
      <ol className="wiki-changelog">
        {entries.map((entry, index) => (
          <li key={index}>
            <span className="wiki-changelog-date">
              {formatDate(entry.created_at)} · {EVENT_LABELS[entry.event] || entry.event}
            </span>
            <p>{entry.summary}</p>
            {entry.pages_created.length > 0 && <p className="wiki-changelog-pages">Created: {pages(entry.pages_created)}</p>}
            {entry.pages_updated.length > 0 && <p className="wiki-changelog-pages">Updated: {pages(entry.pages_updated)}</p>}
            {entry.pages_removed.length > 0 && <p className="wiki-changelog-pages">Removed: {entry.pages_removed.join(", ")}</p>}
          </li>
        ))}
      </ol>
    </section>
  );
}

function WikiConflicts({ api, chatId, onChanged, onOpenPage, overview }) {
  const conflicted = overview.pages.filter((page) => page.conflicts > 0);
  const [pages, setPages] = useState(null);
  const [error, setError] = useState("");
  // Choices being applied: the fact chosen, from the resolve jobs still running.
  const applying = new Set(
    overview.jobs
      .filter((job) => job.kind === "resolve" && ACTIVE_STATUSES.includes(job.status))
      .map((job) => job.progress?.request?.keep),
  );

  useEffect(() => {
    let current = true;
    Promise.all(
      conflicted.map((page) =>
        api(`/api/chats/${chatId}/wiki/pages/${page.slug}`).then((response) => readJson(response, "Could not load the conflicts.")),
      ),
    )
      .then((loaded) => current && setPages(loaded))
      .catch((loadError) => current && setError(loadError.message));
    return () => {
      current = false;
    };
  }, [chatId, conflicted.map((page) => `${page.slug}:${page.version}`).join(",")]);

  if (error) return <p className="error-message" role="alert">{error}</p>;
  if (!pages) return <p className="wiki-empty">Loading...</p>;
  return (
    <section className="wiki-page">
      <h2>Conflicts</h2>
      <p className="wiki-page-summary">
        Facts the documents disagree on, where it is unclear which is right. Choose the correct value
        if you know it: the other is kept in the page&apos;s History. Or leave it open until a document
        settles it.
      </p>
      {pages.length === 0 && <p className="wiki-empty">No open conflicts.</p>}
      {pages.map((page) => {
        // Each conflict is a pair of facts that point at each other.
        const groups = {};
        for (const claim of page.claims.filter((item) => item.status === "disputed")) {
          (groups[[claim.id, claim.conflict_with].sort().join("|")] ||= []).push(claim);
        }
        return (
          <div className="wiki-conflict" key={page.slug}>
            <button className="wiki-link" onClick={() => onOpenPage(page.slug)} type="button">{page.title}</button>
            {Object.entries(groups).map(([key, claims]) => (
              <ConflictChoice
                api={api}
                applying={claims.some((claim) => applying.has(claim.id))}
                chatId={chatId}
                claims={claims}
                key={key}
                label={claims[0].claim_key.replace(/-/g, " ")}
                onChanged={onChanged}
              />
            ))}
          </div>
        );
      })}
    </section>
  );
}

// One conflict: both values with their sources, and a button to choose each.
function ConflictChoice({ api, applying, chatId, claims, label, onChanged }) {
  const [note, setNote] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const conflictNote = claims.find((claim) => claim.conflict_note)?.conflict_note;

  async function choose(claim) {
    setSending(true);
    setError("");
    try {
      await readJson(
        await api(`/api/chats/${chatId}/wiki/conflicts/resolve`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ keep: claim.id, note }),
        }),
        "Could not apply your choice.",
      );
      onChanged();
    } catch (chooseError) {
      setError(chooseError.message);
    } finally {
      setSending(false);
    }
  }

  return (
    <div className="wiki-conflict-pair">
      <strong className="wiki-conflict-label">{label}</strong>
      <ul>
        {claims.map((claim) => (
          <li key={claim.id}>
            {claim.value && <strong>{claim.value}</strong>}
            {claim.value && " · "}
            {claim.statement}{" "}
            <span className="wiki-source">{claim.sources.map((source) => source.label).join("; ")}</span>
          </li>
        ))}
      </ul>
      {conflictNote && <p className="wiki-conflict-note">{conflictNote}</p>}
      {applying ? (
        <p className="wiki-note" role="status">
          <span className="upload-spinner small" aria-hidden="true" /> Applying your choice to the wiki…
        </p>
      ) : (
        <div className="wiki-choice">
          <label className="visually-hidden" htmlFor={`note-${claims[0].id}`}>Why (optional)</label>
          <input
            id={`note-${claims[0].id}`}
            maxLength={300}
            onChange={(event) => setNote(event.target.value)}
            placeholder="Why? (optional), e.g. the policy changed in 2026"
            value={note}
          />
          <div className="wiki-choice-buttons">
            {claims.map((claim) => (
              <button
                className="wiki-tool"
                disabled={sending}
                key={claim.id}
                onClick={() => choose(claim)}
                type="button"
              >
                {(claim.value || claim.statement)} is correct
              </button>
            ))}
          </div>
          {error && <p className="error-message" role="alert">{error}</p>}
        </div>
      )}
    </div>
  );
}

const CHECK_LABELS = {
  unresolved_conflict: "Open conflicts",
  broken_link: "Broken links",
  unsupported_fact: "Facts without a source",
  missing_citation: "Citations to missing passages",
  missing_from_index: "Pages missing from the index",
  orphan_page: "Pages nothing links to",
  possible_duplicate: "Possible duplicate pages",
};

// The maintenance report: problems found and a suggested fix for each. Changes nothing.
function WikiCheck({ api, chatId, onOpenPage, onViewChange }) {
  const { data: report, error } = useWikiData(api, `/api/chats/${chatId}/wiki/lint`, "Could not check the wiki.");
  if (error) return <p className="error-message" role="alert">{error}</p>;
  if (!report) return <p className="wiki-empty">Checking the wiki...</p>;
  const kinds = Object.keys(CHECK_LABELS).filter((kind) => report.counts[kind] > 0);
  return (
    <section className="wiki-page">
      <h2>Wiki check</h2>
      <p className="wiki-page-summary">
        {report.pages_checked} page{report.pages_checked === 1 ? "" : "s"} checked.{" "}
        {kinds.length === 0 ? "No problems found." : "Nothing is changed automatically; each item suggests a fix."}
      </p>
      {kinds.map((kind) => (
        <div className="wiki-check-group" key={kind}>
          <h3>
            {CHECK_LABELS[kind]} ({report.counts[kind]})
          </h3>
          <ul>
            {report.findings.filter((finding) => finding.kind === kind).map((finding, index) => (
              <li key={index}>
                {finding.pages.map((page, pageIndex) => (
                  <span key={page.slug}>
                    {pageIndex > 0 && " and "}
                    <button className="wiki-link" onClick={() => onOpenPage(page.slug)} type="button">{page.title}</button>
                  </span>
                ))}
                : {finding.detail}
                <span className="wiki-check-fix">{finding.suggestion}</span>
              </li>
            ))}
          </ul>
          {kind === "unresolved_conflict" && (
            <button className="wiki-tool" onClick={() => onViewChange({ kind: "conflicts" })} type="button">
              Choose the correct values
            </button>
          )}
        </div>
      ))}
    </section>
  );
}
