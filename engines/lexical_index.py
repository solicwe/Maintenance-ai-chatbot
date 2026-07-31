"""In-process BM25 keyword index over each ChromaDB collection's chunk text.

WHY THIS EXISTS
  Dense (vector) retrieval is near-blind to exact identifiers — error codes
  (E1035), part/YA numbers, model/order strings (90206-1049DE) — which are the
  highest-signal tokens in industrial manuals. Measured on the LIVE index, a
  bare-code query gets ~0% recall@10 with dense vs 100% with BM25 (see the
  _rag_eval probe). rag_engine fuses this lexical retriever with the dense one
  (hybrid) so exact-term recall stops depending on the agent's error-code rewrite
  workaround, and so non-code identifier queries work too.

NO NEW INFRA
  The index is built in memory from the documents ALREADY stored in Chroma
  (collection.get → text), so there is no second datastore to keep in sync. It is
  cached per collection and dropped together with rag_engine's dense cache on
  rebuild/upload (rag_engine.invalidate_cache → invalidate()).
"""

import re
import math
import threading
import collections as _c

from utils.logger import logger

# Split on runs of alphanumerics; keeps codes/part-numbers as single tokens
# (e.g. "E1035", "90206", "1049DE"). Case-folded. Good enough for the English
# manual text (Thai queries still match the English identifiers they contain).
_TOKEN_RX = re.compile(r"[A-Za-z0-9]+")


def _tok(s: str):
    return [t.lower() for t in _TOKEN_RX.findall(s or "")]


class BM25Index:
    """Okapi BM25 over a fixed set of documents. Read-only after construction
    (safe for concurrent search)."""

    __slots__ = ("ids", "docs", "metas", "_toks", "_tf", "_idf", "N", "avgdl", "k1", "b")

    def __init__(self, ids, docs, metas, k1: float = 1.5, b: float = 0.75):
        self.ids = ids or []
        self.docs = docs or []
        self.metas = metas or []
        self._toks = [_tok(d) for d in self.docs]
        self.N = len(self._toks)
        self.avgdl = (sum(len(t) for t in self._toks) / self.N) if self.N else 0.0
        df = _c.defaultdict(int)
        for t in self._toks:
            for w in set(t):
                df[w] += 1
        self._idf = {w: math.log(1 + (self.N - f + 0.5) / (f + 0.5)) for w, f in df.items()}
        self._tf = [_c.Counter(t) for t in self._toks]
        self.k1, self.b = k1, b

    def search(self, query: str, k: int):
        """Return up to k (index, score) best-first; only positive-scoring docs."""
        qt = _tok(query)
        if not qt or not self.N:
            return []
        k1, b, avgdl = self.k1, self.b, self.avgdl
        scored = []
        for i, tf in enumerate(self._tf):
            s = 0.0
            dl = len(self._toks[i])
            for w in qt:
                f = tf.get(w)
                if not f:
                    continue
                s += self._idf.get(w, 0.0) * (f * (k1 + 1)) / (
                    f + k1 * (1 - b + b * dl / avgdl))
            if s > 0.0:
                scored.append((s, i))
        scored.sort(reverse=True)
        return [(i, s) for s, i in scored[:k]]


# ── Per-collection cache ───────────────────────────────────────────────
_cache = {}                       # collection_name -> BM25Index
_cache_lock = threading.Lock()


def get_index(collection_name: str, fetch_docs) -> BM25Index:
    """Cached BM25 index for a collection. `fetch_docs()` is a zero-arg callable
    returning (ids, docs, metas); it is only invoked on a cache miss. The slow
    build happens OUTSIDE the lock so cold misses for different collections don't
    serialize."""
    with _cache_lock:
        idx = _cache.get(collection_name)
        if idx is not None:
            return idx
    ids, docs, metas = fetch_docs()
    idx = BM25Index(ids, docs, metas)
    logger.info(f"BM25 index built for '{collection_name}': {idx.N} docs")
    with _cache_lock:
        existing = _cache.get(collection_name)
        if existing is not None:
            return existing      # another thread won the race
        _cache[collection_name] = idx
        return idx


def invalidate():
    """Drop all cached indexes (called from rag_engine.invalidate_cache)."""
    with _cache_lock:
        _cache.clear()
