// Wiki job states as short labels for the documents list and the Wiki tab.

export const ACTIVE_STATUSES = ["queued", "running"];

const STAGES = {
  reading: "reading",
  planning: "planning pages",
  writing: "writing pages",
  saving: "saving",
};

// The latest job that adds each document to the wiki, by document ID.
export function ingestJobsByDocument(jobs = []) {
  const byDocument = {};
  for (const job of jobs) {
    if (job.kind === "ingest" && job.document_id) byDocument[job.document_id] = job;
  }
  return byDocument;
}

export function hasActiveJobs(overview) {
  return Boolean(overview?.jobs?.some((job) => ACTIVE_STATUSES.includes(job.status)));
}

export function wikiJobLabel(job) {
  if (!job) return "";
  switch (job.status) {
    case "queued":
      return "Wiki: waiting";
    case "running": {
      const stage = STAGES[job.stage] || "updating";
      const { done, total } = job.progress || {};
      const count = total ? ` ${Math.min((done || 0) + 1, total)} of ${total}` : "";
      return `Updating wiki: ${stage}${count}…`;
    }
    case "waiting_for_allowance":
      return "Wiki: paused until the daily AI limit resets";
    case "done":
      return "In wiki";
    case "failed":
      return "Wiki update failed";
    default:
      return "";
  }
}

export function formatDate(value) {
  if (!value) return "";
  return new Date(value).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}
