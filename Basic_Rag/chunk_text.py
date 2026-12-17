def chunking_text(text, chunk_size, chunk_overlap, min_length=80):

    if chunk_overlap >= chunk_size:
        raise ValueError("Chunk overlap must be smaller than chunk size.")

    text = " ".join(text.split())
    chunks = []
    start = 0

    while start < len(text):
        end = start + chunk_size

        if end < len(text):
            last_space = text.rfind(" ", start, end)
            if last_space > start + chunk_overlap:
                end = last_space

        chunks.append(text[start:end].strip())

        if end >= len(text):
            break

        next_start = text.rfind(" ", start, end - chunk_overlap)
        start = next_start + 1 if next_start > start else end - chunk_overlap

    return [c for c in chunks if len(c) >= min_length]