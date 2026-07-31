"""RAG retrieval regression gate.

Measures recall@k of each error code's dedicated DETAIL page through the REAL
retrieval path (rag_engine._search_collection), with hybrid (dense+BM25) ON vs
OFF, on the live ChromaDB index. Ground truth is auto-derived (the "Error code :
XXXXX" detail chunk), so no hand-labelling is needed. Only the query is embedded
via the local embed server (stored doc vectors are reused) → a few hundred tiny embeddings.

Run before/after any change to chunking, embeddings, or retrieval to confirm you
moved the numbers the right way.

    .venv/Scripts/python.exe rag_eval.py
"""
import re
import random

from config import config
from engines.rag_engine import _search_collection, _collection_docs, _content_key

random.seed(7)
K = 10
SAMPLE = 25
COLLECTIONS = [
    "Robot_Controller_Kawasaki_T_Controller",
    "Robot_Controller_Kawasaki_S_Controller",
]
ERROR_RX = re.compile(r"\b[A-Z]\d{4}\b")
DETAIL_RX = re.compile(r"[\s\S]{0,400}?Error\s*code[\s:]*([A-Z]\d{4})")

VARIANTS = {
    "bare_code         ": lambda c: c,
    "thai_user_phrasing": lambda c: f"{c} คืออะไร แก้ยังไง สาเหตุ",
}


def _gold_pages(docs):
    detail = {}
    for d in docs:
        m = DETAIL_RX.match(d or "")
        if m:
            detail.setdefault(m.group(1), _content_key(d))
    return detail


def _recall(col, codes, gold, hybrid):
    config.config.setdefault("search", {})["hybrid_enabled"] = hybrid  # in-memory only
    hits_by_variant = {v: 0 for v in VARIANTS}
    for c in codes:
        for v, qf in VARIANTS.items():
            hits = _search_collection(col, qf(c), K)
            keys = {_content_key(d.page_content) for d, _ in hits[:K]}
            if gold[c] in keys:
                hits_by_variant[v] += 1
    return {v: hits_by_variant[v] / max(1, len(codes)) for v in VARIANTS}


def main():
    for col in COLLECTIONS:
        ids, docs, _metas = _collection_docs(col)
        gold = _gold_pages(docs)
        codes = list(gold)
        random.shuffle(codes)
        codes = codes[:SAMPLE]

        scatter = sum(1 for code in gold
                      if sum(1 for d in docs if code in (d or "")) > 1)
        print("=" * 60)
        print(f"{col}")
        print(f"  chunks={len(ids)}  detail-codes={len(gold)}  "
              f"sampled={len(codes)}  table-scatter={scatter}/{len(gold)}")
        off = _recall(col, codes, gold, False)
        on = _recall(col, codes, gold, True)
        config.config["search"]["hybrid_enabled"] = True  # restore
        print(f"  recall@{K:<2}        {'DENSE(off)':>11} {'HYBRID(on)':>11}")
        for v in VARIANTS:
            print(f"    {v:18} {off[v]:>10.0%} {on[v]:>10.0%}")
        print()
    print("DONE (hybrid_enabled restored to True in memory)")


if __name__ == "__main__":
    main()
