import os
import re

SNIPPET_LENGTH = 240

# Models sometimes write fullwidth brackets 【2】 instead of [2].
_FULLWIDTH_CITATION = re.compile(r"【\s*(\d+(?:\s*[,，]\s*\d+)*)\s*】")
_CITATION = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")


def normalize_markers(answer):
    return _FULLWIDTH_CITATION.sub(lambda match: f"[{match.group(1).replace('，', ',')}]", answer)


def page_or_section(chunk):
    """A human label for where a passage is: the page for PDFs, else its section heading."""
    if os.path.splitext(chunk["source"])[1].lower() == ".pdf" and chunk.get("page_number"):
        label = f"Page {chunk['page_number']}"
        return f"{label} · {chunk['heading']}" if chunk.get("heading") else label
    return chunk.get("heading") or None


def snippet(text):
    text = " ".join(text.split())
    if len(text) <= SNIPPET_LENGTH:
        return text
    return text[:SNIPPET_LENGTH].rsplit(" ", 1)[0] + "…"


def extract_citations(answer, passages):
    """Turn the [n] markers in an answer into citations of the passages it was given.

    Returns the answer with normalized markers and the citations in order of first
    use. Markers that do not match a passage are ignored rather than invented.
    """
    answer = normalize_markers(answer)
    citations = []
    seen = set()
    for match in _CITATION.finditer(answer):
        for number in match.group(1).split(","):
            index = int(number)
            if index in seen or not 1 <= index <= len(passages):
                continue
            seen.add(index)
            passage = passages[index - 1]
            citations.append(
                {
                    "index": index,
                    "document_id": passage.get("document_id"),
                    "filename": passage["source"],
                    "page_or_section": page_or_section(passage),
                    "snippet": snippet(passage["text_chunk"]),
                }
            )
    return answer, citations


CLARIFICATION_PREFIX = "Question for you:"
# Tolerates Markdown or quote marks the model may put around the prefix.
_CLARIFICATION_LINE = re.compile(r"^[\s*_>\"'`]*question for you:[*_]*\s*(.+?)[\s*_]*$", re.IGNORECASE)


def clarifying_question(answer):
    """The question the assistant asked the user on the last line of an answer, or None."""
    lines = [line for line in (answer or "").strip().splitlines() if line.strip()]
    match = _CLARIFICATION_LINE.match(lines[-1]) if lines else None
    return match.group(1).strip() if match else None
