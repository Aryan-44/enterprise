import numpy as np

# In-memory search for the terminal chat (main.py). The API searches stored
# chunks in Postgres with pgvector instead.


def _normalize(vectors):
    vectors = np.asarray(vectors, dtype=np.float32)
    norms = np.linalg.norm(vectors, axis=-1, keepdims=True)
    return vectors / np.maximum(norms, 1e-12)


def build_index(embeddings_data):
    return _normalize(embeddings_data)


def search(index, question_embed, all_chunks, k=8, threshold=0.25, debug=False):
    similarities = index @ _normalize(question_embed).reshape(-1)
    top_indices = np.argsort(-similarities)[:min(k, len(all_chunks))]

    r_chunks = []
    for i in top_indices:
        similarity = float(similarities[i])
        chunk = all_chunks[i]
        if debug:
            print(f"Similarity: {similarity:.3f} | {chunk['source']} p.{chunk['page_number']}")
        if similarity >= threshold:
            r_chunks.append({
                "chunk_index": int(i),
                "source": chunk["source"],
                "page_number": chunk["page_number"],
                "similarity": similarity,
                "text_chunk": chunk["chunk"],
            })
    return r_chunks
