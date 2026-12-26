"""Hybrid retrieval: BM25 + hashing-vector cosine, reranked, ACL-filtered.

Embeddings are deterministic local hashing embeddings (no network, no API key):
each token hashes to a dimension with a sign; counts are accumulated and the
vector L2-normalised. This keeps CI/network-free tests honest and reproducible.
On Postgres/pgvector the same vectors can be stored in a `vector` column; the
portable JSON column used here keeps SQLite CI identical.
"""
import hashlib
import math
import re

from .config import EMBED_DIM

_TOKEN = re.compile(r"[a-z0-9][a-z0-9./-]*")


def tokenize(text: str):
    return _TOKEN.findall((text or "").lower())


def embed(text: str, dim: int = EMBED_DIM):
    vec = [0.0] * dim
    for tok in tokenize(text):
        h = hashlib.md5(tok.encode()).digest()
        idx = int.from_bytes(h[:4], "little") % dim
        sign = 1.0 if h[4] % 2 == 0 else -1.0
        vec[idx] += sign
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def cosine(a, b) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    return float(sum(x * y for x, y in zip(a, b)))


def chunk_text(text: str, size: int = 600, overlap: int = 120):
    text = (text or "").strip()
    if not text:
        return []
    chunks, i = [], 0
    while i < len(text):
        chunks.append(text[i:i + size])
        if i + size >= len(text):
            break
        i += size - overlap
    return chunks


class BM25:
    def __init__(self, docs_tokens):
        self.docs = docs_tokens
        self.n = len(docs_tokens) or 1
        self.avgdl = (sum(len(d) for d in docs_tokens) / self.n) or 1.0
        df = {}
        for d in docs_tokens:
            for t in set(d):
                df[t] = df.get(t, 0) + 1
        self.idf = {t: math.log(1 + (self.n - c + 0.5) / (c + 0.5)) for t, c in df.items()}

    def score(self, query_tokens, idx, k1=1.5, b=0.75):
        doc = self.docs[idx]
        if not doc:
            return 0.0
        tf = {}
        for t in doc:
            tf[t] = tf.get(t, 0) + 1
        s = 0.0
        for t in query_tokens:
            if t not in tf:
                continue
            denom = tf[t] + k1 * (1 - b + b * len(doc) / self.avgdl)
            s += self.idf.get(t, 0.0) * tf[t] * (k1 + 1) / denom
        return s


def retrieve(db, query: str, user_id: str = "public", top_k: int = 5, embeddings=None):
    """ACL is applied in the DB query BEFORE scoring, so another tenant's
    private chunks can never enter the candidate set (leak-by-rerank impossible)."""
    from .models import Chunk

    rows = (db.query(Chunk)
            .filter((Chunk.visibility == "public") | (Chunk.owner_id == user_id))
            .all())
    if not rows:
        return []
    docs_tokens = [tokenize(c.text) for c in rows]
    bm25 = BM25(docs_tokens)
    q_tokens = tokenize(query)
    q_vec = embeddings if embeddings is not None else embed(query)
    raw_bm25 = [bm25.score(q_tokens, i) for i in range(len(rows))]
    max_b = max(raw_bm25) if raw_bm25 else 0.0
    scored = []
    for i, c in enumerate(rows):
        try:
            import json
            c_vec = json.loads(c.embedding or "[]")
        except Exception:
            c_vec = []
        vec_s = max(0.0, cosine(q_vec, c_vec))
        bm_s = (raw_bm25[i] / max_b) if max_b else 0.0
        hybrid = 0.5 * vec_s + 0.5 * bm_s
        # Rerank: keyword-coverage bonus favours chunks answering more query terms.
        coverage = (len(set(q_tokens) & set(docs_tokens[i])) / len(set(q_tokens))) if q_tokens else 0.0
        reranked = hybrid * (1.0 + 0.5 * coverage)
        scored.append((reranked, hybrid, c))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [{"chunk_id": c.id, "document_id": c.document_id,
             "title": c.document.title if c.document else "",
             "text": c.text, "score": round(s, 4), "hybrid_score": round(h, 4)}
            for s, h, c in scored[:top_k]]


def answer_from_chunks(query: str, hits):
    """Extractive cited answer: sentences containing query terms, with citations.
    No generative model is called, so no uncited claims can be introduced."""
    if not hits:
        return "No relevant passages were retrieved for this question.", []
    q = set(tokenize(query))
    snippets, citations = [], []
    for h in hits:
        citations.append({"title": h["title"], "chunk_id": h["chunk_id"], "document_id": h["document_id"]})
        sentences = re.split(r"(?<=[.!?])\s+", h["text"].replace("\n", " "))
        scored = sorted(sentences, key=lambda s: len(q & set(tokenize(s))), reverse=True)
        picked = [s for s in scored if q & set(tokenize(s))][:3] if scored and (q & set(tokenize(scored[0]))) else sentences[:1]
        for s in picked:
            snippets.append(f"{s.strip()} [{h['title']}]")
    return " ".join(snippets), citations
