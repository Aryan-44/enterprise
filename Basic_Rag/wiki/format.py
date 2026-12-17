"""Wiki page format: slugs, links, citations, validation and rendering to Markdown.

The model never writes a whole page. It writes sections ({"heading", "markdown"}),
and the code renders the page around them: title, summary, Conflicts, History and
Sources, plus the index and changelog pages. Those parts therefore always match the
database.

In stored sections, a citation is a reference to a chunk, {{src:<document id>:<chunk
index>}}. A page's body keeps a label for each source it cites, so it renders the same
after the document is deleted. When a page is shown to the model, the references
become numbered markers ([E1] for citations already on the page, [S1] for new
passages), and the markers it writes back are turned into references again. Every
marker it uses must exist, so a citation always points to a real chunk.
"""
import hashlib
import os
import re
import unicodedata

SLUG_LENGTH = 60
RESERVED_SLUGS = {"index", "changelog"}
# Section indexes created when the index grows too long: index-sources, index-concepts, ...
SECTION_INDEX_PREFIX = "index-"
PAGE_TYPES = ("source_summary", "concept", "entity", "index", "changelog")
# Sections the code renders; the model may not write its own.
GENERATED_HEADINGS = {"conflicts", "history", "sources"}
HEADING_LENGTH = 120

LINK = re.compile(r"\[\[([^\[\]\n]*)\]\]")
REFERENCE = re.compile(r"\{\{src:([0-9a-fA-F-]{36}):(\d+)\}\}")
# [S1], [E2], [S1, S3] and [S1][E2], as the model writes them.
MARKER_GROUP = re.compile(r"\[((?:[SE]\d+)(?:\s*,\s*[SE]\d+)*)\]")
_MARKER = re.compile(r"[SE]\d+")

# Things a page may not contain. Links to the web and images could leak data if a
# document's text talked the model into writing them, and HTML could run in the browser.
FORBIDDEN = [
    (re.compile(r"!\[[^\]]*\]\("), "images are not allowed"),
    (re.compile(r"(?<!\[)\[[^\[\]]*\]\([^)]*\)"), "Markdown links are not allowed; link pages with [[slug]] only"),
    (re.compile(r"https?://|\bwww\.", re.IGNORECASE), "web addresses are not allowed"),
    (re.compile(r"<\s*/?\s*[a-zA-Z!][^>]*>"), "HTML is not allowed"),
    (re.compile(r"^\s{0,3}#{1,2}(\s|$)", re.MULTILINE), "use ### for headings inside a section"),
]
_LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_TABLE_SEPARATOR = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")

REASON_LABELS = {
    "newer_effective_date": "Newer date",
    "explicit_correction": "Correction",
    "more_authoritative": "More authoritative source",
    "other": "Other",
    "user_decision": "Decided by you",
}


# --- Slugs -----------------------------------------------------------------


def slugify(text):
    """A lower-case, hyphenated ASCII slug of at most 60 characters ("page" if nothing is left)."""
    ascii_text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")
    if len(slug) > SLUG_LENGTH:
        slug = slug[:SLUG_LENGTH].rsplit("-", 1)[0] or slug[:SLUG_LENGTH]
    return slug or "page"


def is_valid_slug(slug):
    return bool(re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug or "")) and len(slug) <= SLUG_LENGTH


def is_reserved(slug):
    return slug in RESERVED_SLUGS or slug in SECTION_INDEX_SLUGS


def unique_slug(base, taken):
    """`base`, or base-2, base-3, ... when it is already taken or reserved."""
    slug = slugify(base)
    if slug not in taken and not is_reserved(slug):
        return slug
    number = 2
    while True:
        suffix = f"-{number}"
        candidate = slug[: SLUG_LENGTH - len(suffix)].rstrip("-") + suffix
        if candidate not in taken and not is_reserved(candidate):
            return candidate
        number += 1


def links_in(markdown):
    """The [[slugs]] a text links to, in order of first appearance."""
    return list(dict.fromkeys(match.strip() for match in LINK.findall(markdown or "")))


# --- Citations ---------------------------------------------------------------


def source_key(document_id, chunk_index):
    return f"{str(document_id).lower()}:{int(chunk_index)}"


def reference(document_id, chunk_index):
    return "{{src:" + source_key(document_id, chunk_index) + "}}"


def references_in(markdown):
    """The source keys a stored text cites, in order of first appearance."""
    return list(dict.fromkeys(source_key(doc, index) for doc, index in REFERENCE.findall(markdown or "")))


def source_label(source):
    """Where a source is, for a reader: "file.pdf p.4", "notes.docx §Scope" or the filename."""
    filename = source["filename"]
    if os.path.splitext(filename)[1].lower() == ".pdf" and source.get("page_number"):
        return f"{filename} p.{source['page_number']}"
    if source.get("section"):
        # The last part of a section path such as "Plan > Scoring > Definitions".
        return f"{filename} §{source['section'].rsplit(' > ', 1)[-1]}"
    return filename


def to_model_markers(sections):
    """Sections with their references shown as [E1], [E2], ... for the model.

    Returns the sections and a map from marker to source key.
    """
    markers = {}

    def replace(match):
        key = source_key(match.group(1), match.group(2))
        marker = next((name for name, value in markers.items() if value == key), None)
        if marker is None:
            marker = f"E{len(markers) + 1}"
            markers[marker] = key
        return f"[{marker}]"

    shown = [
        {"heading": section["heading"], "markdown": REFERENCE.sub(replace, section["markdown"])}
        for section in sections
    ]
    return shown, markers


def from_model_markers(text, markers):
    """The model's text with [S1]/[E1] markers turned into stored references.

    Returns the text and the markers that do not exist (left in the text as written).
    """
    unknown = []

    def replace(match):
        names = _MARKER.findall(match.group(1))
        missing = [name for name in names if name not in markers]
        if missing:
            unknown.extend(missing)
            return match.group(0)
        return "".join("{{src:" + markers[name] + "}}" for name in names)

    return MARKER_GROUP.sub(replace, text or ""), list(dict.fromkeys(unknown))


def render_citations(markdown, sources):
    """Stored references as [src: label], with a repeat of the same label right after itself dropped."""
    rendered = REFERENCE.sub(
        lambda match: f"[src: {_label_for(source_key(match.group(1), match.group(2)), sources)}]", markdown or ""
    )
    previous = None
    while previous != rendered:
        previous = rendered
        rendered = re.sub(r"(\[src: [^\]]+\])\s*\1", r"\1", rendered)
    return rendered


def _label_for(key, sources):
    source = sources.get(key)
    return source_label(source) if source else "unknown source"


# --- Validation --------------------------------------------------------------


def word_count(markdown):
    return len(re.findall(r"\w+", REFERENCE.sub("", LINK.sub(r"\1", markdown or ""))))


# Words that only point to other pages ("See also [[a]] and [[b]].") and state no fact.
NAVIGATION_WORDS = {"see", "also", "related", "page", "pages", "more", "on", "about", "details", "for", "and", "or",
                    "the", "this", "topic", "topics", "part", "of", "under", "in", "sub"}
LEAD_IN_WORDS = 15


def _needs_citation(line):
    """True for a line of statements; headings, link lists, navigation and table separators need none."""
    text = line.strip()
    if not text or text.startswith("#") or _TABLE_SEPARATOR.match(text):
        return False
    has_link = bool(LINK.search(text))
    text = REFERENCE.sub("", LINK.sub("", _LIST_ITEM.sub("", text)))
    words = re.findall(r"[A-Za-z0-9]+", text.lower())
    if has_link and all(word in NAVIGATION_WORDS for word in words):
        return False
    # A short lead-in ("Two tracks are being built:") introduces items that carry the citations.
    if text.rstrip().endswith(":") and len(words) <= LEAD_IN_WORDS:
        return False
    return bool(words)


def _uncited_units(markdown):
    """Paragraphs, list items and table rows that state something without a citation."""
    uncited = []
    for block in re.split(r"\n\s*\n", markdown or ""):
        lines = [line for line in block.splitlines() if line.strip()]
        table_header_seen = False
        paragraph = []
        units = []
        for line in lines:
            if line.lstrip().startswith("|"):
                # The first row of a table is its header.
                if not table_header_seen:
                    table_header_seen = True
                    continue
                units.append(line)
            elif _LIST_ITEM.match(line) or line.lstrip().startswith("#"):
                units.append(line)
            elif units and _LIST_ITEM.match(units[-1]) and line.startswith((" ", "\t")):
                units[-1] += " " + line.strip()  # a list item continued on the next line
            else:
                paragraph.append(line)
        if paragraph:
            units.append(" ".join(paragraph))
        uncited.extend(unit for unit in units if _needs_citation(unit) and not REFERENCE.search(unit))
    return uncited


def _excerpt(text, length=80):
    text = " ".join(REFERENCE.sub("", text).split())
    return text if len(text) <= length else text[:length].rsplit(" ", 1)[0] + "…"


def validate_sections(sections, link_targets, sources, max_words):
    """Problems with a page's sections, as sentences the model can act on; empty when valid.

    `sections` hold stored references (after from_model_markers). `link_targets` are the
    slugs a page may link to; `sources` maps each citable source key to its label data.
    """
    errors = []
    if not sections:
        errors.append("The page has no sections.")
    seen_headings = set()
    for number, section in enumerate(sections, start=1):
        heading = (section.get("heading") or "").strip()
        markdown = section.get("markdown") or ""
        where = f'Section {number} ("{heading}")' if heading else f"Section {number}"
        if not heading:
            errors.append(f"{where} has no heading.")
        elif "\n" in heading or len(heading) > HEADING_LENGTH:
            errors.append(f"{where}: a heading must be one line of at most {HEADING_LENGTH} characters.")
        elif heading.lower() in GENERATED_HEADINGS:
            errors.append(f'{where}: "{heading}" is written automatically; do not add it.')
        elif heading.lower() in seen_headings:
            errors.append(f"{where}: another section has the same heading.")
        seen_headings.add(heading.lower())
        if not markdown.strip():
            errors.append(f"{where} is empty.")
        for pattern, problem in FORBIDDEN:
            if pattern.search(markdown) or pattern.search(heading):
                errors.append(f"{where}: {problem}.")
        for slug in links_in(markdown):
            if slug not in link_targets:
                errors.append(f"{where} links to [[{slug}]], which is not a page in this wiki.")
        for key in references_in(markdown):
            if key not in sources:
                errors.append(f"{where} cites a source that does not exist.")
        for unit in _uncited_units(markdown):
            errors.append(
                f'{where} states something without a citation; add the id that supports it, such as [S2], '
                f'at its end: "{_excerpt(unit)}"'
            )
    words = sum(word_count(section.get("markdown")) for section in sections)
    if words > max_words:
        errors.append(f"The page has {words} words; the limit is {max_words}.")
    return errors


def validate_claims(claims, sources):
    """Problems with a page's key facts: each needs a key, a statement and real sources."""
    errors = []
    keys = set()
    for number, claim in enumerate(claims, start=1):
        key = claim.get("claim_key") or ""
        where = f'Fact {number} ("{key}")' if key else f"Fact {number}"
        if not is_valid_slug(key):
            errors.append(f"{where}: the key must be lower-case words joined by hyphens.")
        if key in keys:
            errors.append(f"{where}: another current fact on this page has the same key.")
        keys.add(key)
        if not (claim.get("statement") or "").strip():
            errors.append(f"{where} has no statement.")
        claim_sources = claim.get("sources") or []
        if not claim_sources:
            errors.append(f"{where} has no source.")
        if any(source_key(s["document_id"], s["chunk_index"]) not in sources for s in claim_sources):
            errors.append(f"{where} cites a source that does not exist.")
    return errors


# --- Rendering ---------------------------------------------------------------


def strip_markers(text):
    """Text without the model's [S1]/[E2] markers, for reasons and notes shown as plain text."""
    return " ".join(re.sub(r"\s*" + MARKER_GROUP.pattern, "", text or "").split())


def _cell(text):
    return " ".join(str(text or "").split()).replace("|", "\\|")


def _claim_citations(claim):
    labels = dict.fromkeys(source_label(source) for source in claim.get("sources") or [])
    return "".join(f"[src: {label}]" for label in labels)


def _humanize(key):
    return key.replace("-", " ").capitalize()


def _date(value):
    return value.date().isoformat() if hasattr(value, "date") else str(value or "")[:10]


def history_rows(claims):
    """One row per replaced fact: what it was, what it became, when, from where and why."""
    by_id = {claim["id"]: claim for claim in claims}
    rows = []
    for claim in claims:
        if claim["status"] != "superseded":
            continue
        new = by_id.get(claim.get("superseded_by"))
        changed = f"recorded {_date(claim.get('superseded_at'))}"
        if new and new.get("effective_date"):
            changed = f"{new['effective_date']} (stated), {changed}"
        reason_type = claim.get("supersede_reason_type") or "other"
        reason = REASON_LABELS.get(reason_type, "Other")
        if claim.get("supersede_reason"):
            reason = f"{reason}: {claim['supersede_reason']}"
        rows.append(
            {
                "fact": _humanize(claim["claim_key"]),
                "before": f"{claim.get('value') or claim['statement']} {_claim_citations(claim)}".strip(),
                "now": (new.get("value") or new["statement"]) if new else "(removed)",
                "changed": changed,
                "source": _claim_citations(new) if new else "",
                "reason": reason,
                "superseded_at": claim.get("superseded_at"),
            }
        )
    for claim in claims:
        # Current again because the source that replaced or contradicted it was deleted.
        if claim.get("restored_at") and claim["status"] == "current":
            gone = by_id.get(claim.get("restored_from"))
            rows.append(
                {
                    "fact": _humanize(claim["claim_key"]),
                    "before": (gone.get("value") or gone["statement"]) if gone else "(removed)",
                    "now": f"{claim.get('value') or claim['statement']} {_claim_citations(claim)}".strip(),
                    "changed": f"restored {_date(claim['restored_at'])}",
                    "source": "",
                    "reason": f"Restored: {claim.get('restore_reason') or 'its replacement was removed'}",
                    "superseded_at": claim["restored_at"],
                }
            )
    return sorted(rows, key=lambda row: str(row["superseded_at"] or ""))


def _conflict_lines(claims):
    by_id = {claim["id"]: claim for claim in claims}
    lines, shown = [], set()
    for claim in claims:
        other = by_id.get(claim.get("conflict_with"))
        if claim["status"] != "disputed" or not other or claim["id"] in shown:
            continue
        shown.update({claim["id"], other["id"]})
        first, second = sorted([claim, other], key=lambda c: str(c.get("created_at") or ""))
        note = claim.get("conflict_note") or other.get("conflict_note") or ""
        line = (
            f"- **{_humanize(first['claim_key'])}**: {first.get('value') or first['statement']} {_claim_citations(first)} "
            f"vs {second.get('value') or second['statement']} {_claim_citations(second)}"
        )
        lines.append(f"{line}. {note}".rstrip() if note else line)
    return lines


def _sources_lines(sources, keys):
    """ "- file.pdf: p.2, p.4" per document, for the sources a page cites."""
    by_file = {}
    for key in keys:
        source = sources.get(key)
        if source:
            by_file.setdefault(source["filename"], set()).add(source_label(source))
    lines = []
    for filename in sorted(by_file):
        places = sorted(
            (label[len(filename):].strip() for label in by_file[filename]),
            key=lambda place: (len(place), place),
        )
        places = [place for place in places if place]
        lines.append(f"- {filename}: {', '.join(places)}" if places else f"- {filename}")
    return lines


def render_page(title, summary, sections, sources, claims=()):
    """The page's Markdown: its sections, then Conflicts, History and Sources from its facts."""
    parts = [f"# {title}", f"> {summary}" if summary else ""]
    for section in sections:
        parts.append(f"## {section['heading']}\n{render_citations(section['markdown'].strip(), sources)}")
    conflicts = _conflict_lines(claims)
    if conflicts:
        parts.append("## Conflicts\n" + "\n".join(conflicts))
    rows = history_rows(claims)
    if rows:
        table = [
            "| Fact | Before | Now | Changed | Source of change | Reason |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        table += [
            "| " + " | ".join(_cell(row[name]) for name in ("fact", "before", "now", "changed", "source", "reason")) + " |"
            for row in rows
        ]
        parts.append("## History\n" + "\n".join(table))
    keys = [key for section in sections for key in references_in(section["markdown"])]
    claim_sources = {
        source_key(source["document_id"], source["chunk_index"]): source
        for claim in claims
        for source in claim.get("sources") or []
    }
    listed = _sources_lines({**claim_sources, **sources}, list(dict.fromkeys(keys + list(claim_sources))))
    if listed:
        parts.append("## Sources\n" + "\n".join(listed))
    return "\n\n".join(part for part in parts if part) + "\n"


INDEX_GROUPS = [
    ("source_summary", "sources", "Sources"),
    ("concept", "concepts", "Concepts"),
    ("entity", "entities", "Entities"),
]
SECTION_INDEX_SLUGS = {SECTION_INDEX_PREFIX + name for _, name, _ in INDEX_GROUPS}


def _index_entries(pages):
    return "\n".join(f"- [[{page['slug']}]] {page['title']}: {page['summary']}" for page in pages)


def render_index(pages, max_entries):
    """The index page(s): every page's link, title and summary, grouped by type.

    Returns a list of {"slug", "title", "summary", "content"}. With more than
    `max_entries` pages, the main index links to one section index per type instead.
    """
    listed = sorted(
        (page for page in pages if page["page_type"] not in ("index", "changelog")),
        key=lambda page: page["title"].lower(),
    )
    groups = [(page_type, name, heading, [p for p in listed if p["page_type"] == page_type])
              for page_type, name, heading in INDEX_GROUPS]
    groups = [group for group in groups if group[3]]
    summary = "Every page in this wiki, with a one-line summary."
    if len(listed) <= max_entries:
        body = [f"## {heading}\n{_index_entries(members)}" for _, _, heading, members in groups]
        content = "\n\n".join(["# Index", f"> {summary}", *body, "See also [[changelog]]."]) + "\n"
        return [{"slug": "index", "title": "Index", "summary": summary, "content": content}]
    result = []
    main_lines = []
    for _, name, heading, members in groups:
        slug = f"{SECTION_INDEX_PREFIX}{name}"
        section_summary = f"All {len(members)} {heading.lower()} pages."
        result.append(
            {
                "slug": slug,
                "title": f"Index: {heading}",
                "summary": section_summary,
                "content": f"# Index: {heading}\n\n> {section_summary}\n\n{_index_entries(members)}\n\nBack to [[index]].\n",
            }
        )
        main_lines.append(f"- [[{slug}]] {heading}: {len(members)} pages")
    content = "\n\n".join(["# Index", f"> {summary}", "\n".join(main_lines), "See also [[changelog]]."]) + "\n"
    return [{"slug": "index", "title": "Index", "summary": summary, "content": content}, *result]


EVENT_LABELS = {
    "document_added": "Document added",
    "document_removed": "Document removed",
    "lint_fix": "Maintenance",
    "conflict_resolved": "Conflict settled",
}


def render_changelog(entries, existing_slugs):
    """The changelog page from wiki_changelog rows, newest first. Links only to pages that exist."""
    summary = "What changed in this wiki, when and why."
    parts = ["# Changelog", f"> {summary}"]

    def pages(slugs):
        return ", ".join(f"[[{slug}]]" if slug in existing_slugs else slug for slug in slugs)

    for entry in sorted(entries, key=lambda entry: str(entry["created_at"]), reverse=True):
        lines = [f"### {_date(entry['created_at'])}: {EVENT_LABELS.get(entry['event'], entry['event'])}", entry["summary"]]
        for label, name in (("Created", "pages_created"), ("Updated", "pages_updated"), ("Removed", "pages_removed")):
            if entry.get(name):
                lines.append(f"- {label}: {pages(entry[name])}")
        parts.append("\n".join(lines))
    if not entries:
        parts.append("No changes yet.")
    return {"slug": "changelog", "title": "Changelog", "summary": summary, "content": "\n\n".join(parts) + "\n"}


EXPORT_ORDER = ["index", *sorted(SECTION_INDEX_SLUGS), *(page_type for page_type, _, _ in INDEX_GROUPS), "changelog"]
_FENCE = re.compile(r"^\s*(```|~~~)")
_HEADING = re.compile(r"^(#{1,5}) ")
_LINK_TEXT = re.compile(r"[\[\]\\]")
_REPEATED_TITLE = re.compile(r"^(\s*[-*] \[((?:\\.|[^\]\\])+)\]\(#[a-z0-9-]+\)) (?:\2):")


def _export_rank(page):
    generated = page["slug"] in RESERVED_SLUGS or page["slug"] in SECTION_INDEX_SLUGS
    key = page["slug"] if generated else page["page_type"]
    return (EXPORT_ORDER.index(key) if key in EXPORT_ORDER else len(EXPORT_ORDER), page["title"].lower())


def _export_link(slug, titles):
    """A [[slug]] link as a link to the page's anchor, or plain text if the page is not exported."""
    if slug not in titles:
        return _humanize(slug)
    text = _LINK_TEXT.sub(r"\\\g<0>", titles[slug])
    return f"[{text}](#{slug})"


def _export_body(content, titles):
    """A page for the export: headings one level down, and [[slug]] links pointing inside the file."""
    lines, fenced = [], False
    for line in content.strip().splitlines():
        if _FENCE.match(line):
            fenced = not fenced
        elif not fenced:
            line = _HEADING.sub(lambda match: "#" + match.group(1) + " ", line)
            line = LINK.sub(lambda match: _export_link(match.group(1), titles), line)
            # Index entries ("- [[slug]] Title: summary") would otherwise repeat the title.
            line = _REPEATED_TITLE.sub(r"\1:", line)
        lines.append(line)
    return "\n".join(lines)


def render_export(chat_title, pages, exported_at):
    """The whole wiki as one Markdown file: index first, then the pages by type, then the changelog.

    `pages` are the live pages ({"slug", "title", "page_type", "content"}). Each page gets an
    anchor named after its slug, so links between pages work inside the file.
    """
    pages = sorted((page for page in pages if (page.get("content") or "").strip()), key=_export_rank)
    titles = {page["slug"]: page["title"] for page in pages}
    topics = sum(page["page_type"] not in ("index", "changelog") for page in pages)
    parts = [
        f"# {chat_title or 'Chat'}: wiki\n\n"
        f"> Exported {_date(exported_at)}. {topics} page{'s' if topics != 1 else ''}. "
        "Citations such as [src: file p.4] point to the chat's documents."
    ]
    for page in pages:
        parts.append(f'<a id="{page["slug"]}"></a>\n\n{_export_body(page["content"], titles)}')
    return "\n\n---\n\n".join(parts) + "\n"


def search_sections(title, summary, sections, sources):
    """(heading, text) pairs to embed for search: the summary, then each section."""
    pairs = [(title, summary)] if summary else []
    pairs += [
        (f"{title} > {section['heading']}", render_citations(section["markdown"], sources))
        for section in sections
    ]
    return pairs


def content_hash(title, summary, content):
    return hashlib.sha256("\x00".join([title, summary, content]).encode("utf-8")).hexdigest()
