import re
from collections import Counter

from pypdf import PdfReader

PAGE_NUMBER = re.compile(r'^page\s+\d+(\s+of\s+\d+)?$', re.IGNORECASE)


def document_into_text(file_path):
    reader = PdfReader(file_path)
    raw_pages = [(n, page.extract_text() or "") for n, page in enumerate(reader.pages, start=1)]

    line_counts = Counter()
    for _, text in raw_pages:
        line_counts.update({line.strip() for line in text.splitlines() if line.strip()})
    repeated = {line for line, count in line_counts.items()
                if len(raw_pages) >= 3 and count >= len(raw_pages) * 0.5}

    all_pages = []
    for page_number, text in raw_pages:
        lines = [line.strip() for line in text.splitlines()]
        lines = [l for l in lines if l and l not in repeated and not PAGE_NUMBER.match(l)]
        text = "\n".join(lines).strip()
        if text:
            all_pages.append({'page_number': page_number, 'text': text})

    return all_pages