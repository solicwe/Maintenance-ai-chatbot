
import re
import hashlib
import threading
from langchain_chroma import Chroma
import chromadb
from config import config
from utils.logger import logger
from utils.exceptions import SearchError
from utils.patterns import ERROR_CODE_RX
from engines.llm_client import get_embeddings, vector_db_path
from engines import lexical_index

embeddings = None  # lazy init


def _get_embeddings():
    global embeddings
    if embeddings is None:
        embeddings = get_embeddings()
    return embeddings

# Score threshold: ChromaDB distance score — lower = more similar
# Typical good matches < 0.8, weak matches > 1.2. Tunable via config; default 1.3
# is a bit lenient so short queries still surface several relevant pages/images.
# Read fresh inside search_manual so a runtime config change applies w/o restart.

# Cache: collection_name -> Chroma instance
_db_cache: dict = {}
_client_cache = None
# Guards the cache dicts above so a rebuild's invalidate_cache() (which clears
# them while collections are deleted/recreated) can't race concurrent searches
# into a half-torn state. The slow Chroma construction happens OUTSIDE the lock
# (see _get_db); a generation counter, bumped by invalidate_cache, lets a builder
# detect a concurrent invalidate and avoid caching a now-stale handle.
_cache_lock = threading.Lock()
_cache_gen = 0

# Collections that are NOT manual content, so the cross-collection manual search
# never pulls them in as "manual" results (mirrors feedback_engine.FEEDBACK_COLLECTION).
_NON_MANUAL_COLLECTIONS = frozenset({"user_feedback"})


def _get_db(collection_name=None):
    """Get ChromaDB instance (cached)"""
    cache_key = collection_name or "__default__"
    with _cache_lock:
        db = _db_cache.get(cache_key)
        if db is not None:
            return db
        gen = _cache_gen

    # Build OUTSIDE the lock — Chroma() opens the on-disk index and sets up the
    # embedding fn (slow), so cold misses for DIFFERENT collections shouldn't
    # serialize on the cache lock.
    kwargs = {
        "persist_directory": vector_db_path(),
        "embedding_function": _get_embeddings(),
    }
    if collection_name:
        kwargs["collection_name"] = collection_name
    new_db = Chroma(**kwargs)

    with _cache_lock:
        if _cache_gen != gen:
            # invalidate_cache() ran while we were building (e.g. a rebuild) —
            # don't cache a possibly-stale handle; use it once for this call.
            return new_db
        existing = _db_cache.get(cache_key)
        if existing is not None:
            return existing  # another thread won the race; reuse its instance
        _db_cache[cache_key] = new_db
        return new_db


def _list_collections():
    """List all collection names in the ChromaDB (cached)"""
    global _client_cache
    db_path = vector_db_path()
    try:
        with _cache_lock:
            if _client_cache is None:
                _client_cache = chromadb.PersistentClient(path=db_path)
            client = _client_cache
        return [c.name for c in client.list_collections()]
    except Exception:
        return []


def invalidate_cache():
    """Clear DB cache (call after rebuild/upload)"""
    global _db_cache, _client_cache, embeddings, _cache_gen
    with _cache_lock:
        _db_cache = {}
        _client_cache = None
        embeddings = None  # re-init on next use
        _cache_gen += 1    # tell in-flight builders their handle may be stale
    # The BM25 keyword index is built from the same on-disk chunks, so it must be
    # rebuilt whenever the vector store changes (rebuild/upload/delete).
    lexical_index.invalidate()


# ── Hybrid retrieval (dense + BM25 keyword) ────────────────────────────
# Dense vectors are blind to exact identifiers (error codes / part numbers /
# model strings); BM25 nails them. We fuse the two with weighted RRF, biasing
# toward the keyword side when the query contains an exact identifier token.
# All of this is gated by config `search.hybrid_enabled` (default ON) — turn it
# off to fall back to the original dense-only behaviour with no other change.
_RRF_K = 60

# An exact-identifier token dense retrieval tends to miss: an error code, a YA /
# part number, a model/order string (RB-204, 90206-1049DE), an alphanumeric run.
# Deliberately does NOT match a bare number ("1000 ชม") — see maintenance_agent.
_IDENT_RX = re.compile(
    r"\b(?:[A-Za-z]\d{4}|YA[A-Za-z0-9]{2,}|[A-Za-z]{2,}\d{2,}|\d{2,}-\d{2,}[A-Za-z0-9]*"
    r"|[A-Za-z0-9]+-[A-Za-z0-9]*\d[A-Za-z0-9]*)\b",
    re.I,
)


class _LexDoc:
    """Minimal stand-in for a langchain Document so BM25-only hits flow through
    _format_results unchanged (it only reads .page_content / .metadata)."""
    __slots__ = ("page_content", "metadata")

    def __init__(self, content, metadata):
        self.page_content = content or ""
        self.metadata = metadata or {}


def _collection_docs(col_name):
    """(ids, docs, metas) for a collection, read straight from Chroma — no
    embeddings needed (we only read the stored text/metadata)."""
    global _client_cache
    with _cache_lock:
        if _client_cache is None:
            _client_cache = chromadb.PersistentClient(path=vector_db_path())
        client = _client_cache
    col = client.get_collection(col_name)
    got = col.get(include=["documents", "metadatas"])
    return got.get("ids", []), got.get("documents", []), got.get("metadatas", [])


def _content_key(content):
    return hashlib.md5((content or "").encode("utf-8")).hexdigest()


def _fuse(query, dense_scored, lex_index, k):
    """Weighted Reciprocal-Rank-Fusion of dense + BM25, returning [(doc, dist)]
    with `dist` on the Chroma distance scale (lower = better) so every downstream
    consumer (threshold filter, _format_results, run_web image gating) keeps
    working unchanged.

    - A doc dense already found keeps its REAL dense distance (semantic gating
      stays identical to today).
    - A doc only BM25 surfaced gets a synthetic distance in the "relevant" band;
      for an identifier query these lexical hits are measured ~100% reliable, so
      they are banded clearly-good and also cap the distance of any dense dup.
    """
    identifier = bool(_IDENT_RX.search(query or ""))
    w_lex = (config.get("search.hybrid_lexical_weight_id", 0.85) if identifier
             else config.get("search.hybrid_lexical_weight", 0.4))
    w_den = 1.0 - w_lex
    # Synthetic distance for a BM25-only hit, on the Chroma distance scale.
    #  • identifier query → 0.5: clears the error-image gate (0.85) AND the context
    #    cap (1.3); these exact-match hits are measured ~100% reliable, so show them.
    #  • semantic query → 1.2: sits BETWEEN the semantic image gate (1.1) and the
    #    context cap (1.3), so a keyword hit enriches the LLM context WITHOUT
    #    changing which page images a non-code question shows (image set stays
    #    dense-driven, exactly as before).
    band = (config.get("search.hybrid_lexical_distance_id", 0.5) if identifier
            else config.get("search.hybrid_lexical_distance", 1.2))

    # key -> [fused_score, doc, dense_dist|None, lex_rank|None]
    fused = {}
    for r, (doc, dist) in enumerate(dense_scored):
        key = _content_key(doc.page_content)
        ent = fused.get(key)
        contrib = w_den / (_RRF_K + r + 1)
        if ent:
            ent[0] += contrib
            ent[2] = dist
        else:
            fused[key] = [contrib, doc, dist, None]

    for r, (i, _s) in enumerate(lex_index.search(query, k * 3)):
        content = lex_index.docs[i]
        key = _content_key(content)
        contrib = w_lex / (_RRF_K + r + 1)
        ent = fused.get(key)
        if ent:
            ent[0] += contrib
            if ent[3] is None:
                ent[3] = r
        else:
            meta = lex_index.metas[i] if i < len(lex_index.metas) else {}
            fused[key] = [contrib, _LexDoc(content, meta), None, r]

    ranked = sorted(fused.values(), key=lambda e: -e[0])[:k]
    out = []
    for _score, doc, dense_dist, lex_rank in ranked:
        dist = dense_dist
        # A strong lexical hit (esp. for an identifier query) is reliable even when
        # dense scored it poorly — band its distance so it isn't threshold-filtered.
        if lex_rank is not None and (dist is None or (identifier and lex_rank < k)):
            dist = band if dist is None else min(dist, band)
        if dist is None:
            dist = band
        out.append((doc, dist))
    return out


def _embed_query_once(question):
    """Embed the query text ONCE for reuse across every collection searched.
    Returns None on failure — callers then fall back to per-collection embedding
    (the pre-optimization path, where an embed outage surfaces per collection)."""
    try:
        return _get_embeddings().embed_query(question)
    except Exception as e:
        logger.warning(f"Query embedding failed; per-collection fallback: {e}")
        return None


def _search_collection(col_name, question, k, q_emb=None):
    """Retrieve [(doc, dist)] from one collection — dense-only, or dense+BM25
    fused when search.hybrid_enabled. Never raises for the lexical side: any
    BM25 problem falls back to the dense result so search can't regress.

    `q_emb` = precomputed query embedding; searching N collections with it costs
    ONE embed API call total instead of N (same raw distance scale — both Chroma
    methods run __query_collection → _results_to_docs_and_scores)."""
    db = _get_db(collection_name=col_name)
    if q_emb is not None:
        dense = db.similarity_search_by_vector_with_relevance_scores(q_emb, k=k)
    else:
        dense = db.similarity_search_with_score(question, k=k)
    if not config.get("search.hybrid_enabled", True):
        return dense
    try:
        lex = lexical_index.get_index(col_name, lambda: _collection_docs(col_name))
        return _fuse(question, dense, lex, k)
    except Exception as e:
        logger.warning(f"Hybrid lexical fusion failed for '{col_name}' (dense-only): {e}")
        return dense


# Max chars of manual context to send to the LLM (~5000 lets several relevant
# chunks/pages through). Read fresh inside _format_results (tunable via config
# search.max_context_chars) so a runtime change applies without a restart.

# Counts DISTINCT error codes in a chunk. Focused troubleshooting pages mention
# 0–3 codes; appendix "Error Message List" dumps mention 7+. The chat uses this
# (run_web._extract_sources) to keep list-dump pages out of the IMAGE set for a
# specific error-code query — they match many codes' vocabulary but show nothing
# useful about the asked code. Pattern shared via utils.patterns.ERROR_CODE_RX.


def search_manual(question, doc_type=None, brand=None, model=None):
    try:
        if not question or not question.strip():
            raise ValueError("Empty question provided")

        k = config.get("search.vector_search_k")  # default: 10 from config.json
        RELEVANCE_THRESHOLD = config.get("search.relevance_threshold", 1.3)
        scoped = bool(doc_type and brand and model)

        # Scoped to a controller (type/brand/model): collections are split per KIND
        # (…_Manual / …_Knowledge), so search BOTH — plus the legacy no-kind name
        # for any pre-split store — and merge/sort the hits.
        if scoped:
            from engines.document_processor import _collection_name, KINDS
            candidates = [_collection_name(doc_type, brand, model, kind) for kind in KINDS]
            candidates.append(_collection_name(doc_type, brand, model))   # legacy (pre-kind)
            cols = _list_collections()
            # เก็บเฉพาะ collection ที่มีจริง; ถ้า list ว่าง/พังชั่วคราว (cols=[]) ลองทั้งหมด
            # แบบ guarded แทนการ short-circuit (กันเข้าใจผิดว่า "ยังไม่ ingest")
            targets = [c for c in candidates if c in cols] if cols else candidates
            if cols and not targets:
                logger.info(f"No collection for {doc_type}/{brand}/{model} (not ingested): {question}")
                return ""
            q_emb = _embed_query_once(question)
            try:
                docs_scores = []
                for col_name in targets:
                    docs_scores.extend(_search_collection(col_name, question, k, q_emb=q_emb))
                docs_scores = [(doc, score) for doc, score in docs_scores if score <= RELEVANCE_THRESHOLD]
                if docs_scores:
                    docs_scores.sort(key=lambda x: x[1])   # รวมหลาย kind → เรียงระยะ แล้วตัด top-k
                    result = _format_results(docs_scores[:k])
                    logger.log_search_result("RAG", question, len(result))
                    return result
                logger.info(f"No relevant results for {doc_type}/{brand}/{model}: {question}")
                return ""
            except Exception as e:
                # error (not warning): a failure here is an infra/API/DB problem,
                # not just an empty collection — surface it so outages are visible.
                logger.error(f"Scoped search failed (infra/API/DB?) {doc_type}/{brand}/{model}: {e}")
                return ""

        # No scope filter — search across all collections (manual content only;
        # never the feedback collection, which isn't manual text).
        all_docs_scores = []
        collections = [c for c in _list_collections() if c not in _NON_MANUAL_COLLECTIONS]

        if not collections:
            try:
                db = _get_db()
                docs_scores = db.similarity_search_with_score(question, k=k)
                all_docs_scores.extend(docs_scores)
            except Exception as e:
                logger.warning("Default-collection search failed (treating as no "
                               "results — may mask a DB/embedding outage): %s", e, exc_info=True)
        else:
            q_emb = _embed_query_once(question)
            for col_name in collections:
                try:
                    # Pull k from EVERY collection (not k//N, which starved big
                    # manuals to ~3 candidates and dropped relevant pages). The
                    # threshold + global sort + top-k below select the real winners.
                    # Hybrid (dense+BM25) fused per collection when enabled.
                    all_docs_scores.extend(_search_collection(col_name, question, k, q_emb=q_emb))
                except Exception as e:
                    logger.warning(f"Search in collection '{col_name}' failed: {e}")

        all_docs_scores = [(doc, score) for doc, score in all_docs_scores if score <= RELEVANCE_THRESHOLD]

        if not all_docs_scores:
            logger.warning(f"No documents found for query: {question}")
            return ""

        all_docs_scores.sort(key=lambda x: x[1])

        seen = set()
        unique = []
        for doc, score in all_docs_scores:
            # Hash the FULL chunk text with a stable digest. The old
            # hash(page_content[:200]) collided whenever two different chunks
            # shared the same 200-char header/boilerplate (dropping a relevant
            # chunk), and builtin hash() is salted per-process (nondeterministic).
            content_hash = hashlib.md5((doc.page_content or "").encode("utf-8")).hexdigest()
            if content_hash not in seen:
                seen.add(content_hash)
                unique.append((doc, score))

        top_results = unique[:k]

        result = _format_results(top_results)
        logger.log_search_result("RAG", question, len(result))
        return result

    except Exception as e:
        logger.error(f"Error in search_manual: {e}")
        raise SearchError(f"Manual search failed: {e}")


def _format_results(docs_scores):
    """Format search results with source attribution.

    The full chunk TEXT is capped to MAX_CONTEXT_CHARS (keeps the LLM prompt
    light), but EVERY retrieved page is also listed in a trailing block so the
    chat can show ALL relevant page images — not just the few whose text fit.
    """
    MAX_CONTEXT_CHARS = config.get("search.max_context_chars", 5000)
    # Pass 1: aggregate error-code density PER PAGE across all retrieved chunks
    # of that page. A page is rendered as a WHOLE image, so chunk-level counts
    # under-report — an appendix "Error Message List" page splits into chunks
    # that individually look light. Union the codes (and flag the appendix header
    # phrase) so list-dump pages are reliably identified.
    page_codes = {}
    page_is_list = {}
    for doc, _score in docs_scores:
        meta = doc.metadata
        key = (meta.get("filename", "unknown"), meta.get("page", "?"))
        txt = doc.page_content or ""
        page_codes.setdefault(key, set()).update(ERROR_CODE_RX.findall(txt))
        if "Error Message List" in txt:
            page_is_list[key] = True

    def _page_code_count(source, page):
        key = (source, page)
        n = len(page_codes.get(key, set()))
        return 99 if page_is_list.get(key) else n  # 99 = definitely an appendix dump

    parts = []
    total_len = 0
    capped = False
    all_refs = []
    for doc, score in docs_scores:
        meta = doc.metadata
        source = meta.get("filename", "unknown")
        page = meta.get("page", "?")
        doc_type = meta.get("doc_type", "")
        brand = meta.get("brand", "")
        model = meta.get("model", "")
        category = meta.get("category", "")
        ncodes = _page_code_count(source, page)
        all_refs.append((source, page, category, doc_type, brand, model, score, ncodes))

        if not capped:
            header = f"[Source: {source}, Page {page}"
            if category:
                header += f", Category: {category}"
            if doc_type:
                header += f", {doc_type}/{brand}/{model}"
            header += f", relevance: {score:.2f}, codes: {ncodes}]"
            chunk = f"{header}\n{doc.page_content}"
            # Stop BEFORE exceeding the budget (but always keep the first chunk),
            # so the assembled body can't overshoot the cap by a whole chunk.
            if parts and total_len + len(chunk) > MAX_CONTEXT_CHARS:
                capped = True
            else:
                total_len += len(chunk)
                parts.append(chunk)

    body = "\n\n---\n\n".join(parts)

    # Trailing list of EVERY retrieved page (deduped, best score first) so the
    # chat can show ALL relevant page images — even those whose text didn't fit
    # above. The relevance score is carried on each line so the chat's image
    # extractor (run_web._extract_sources) can gate weak pages out.
    seen = set()
    ref_lines = []
    for source, page, category, doc_type, brand, model, score, ncodes in all_refs:
        key = (source, page)
        if key in seen:
            continue
        seen.add(key)
        line = f"[Source: {source}, Page {page}"
        if category:
            line += f", Category: {category}"
        if doc_type:
            line += f", {doc_type}/{brand}/{model}"
        line += f", relevance: {score:.2f}, codes: {ncodes}]"
        ref_lines.append(line)
    if ref_lines:
        body += "\n\n=== Related manual pages ===\n" + "\n".join(ref_lines)

    return body


def _build_filter(doc_type=None, brand=None, model=None):
    """Build ChromaDB where filter from optional metadata fields"""
    conditions = []
    if doc_type:
        conditions.append({"doc_type": doc_type})
    if brand:
        conditions.append({"brand": brand})
    if model:
        conditions.append({"model": model})

    if not conditions:
        return None
    if len(conditions) == 1:
        return conditions[0]
    return {"$and": conditions}
