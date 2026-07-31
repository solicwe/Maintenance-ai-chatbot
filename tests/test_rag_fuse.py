"""Hybrid fusion + identifier detection in rag_engine — pure, no DB/network."""
import engines.rag_engine as R


class _Doc:
    def __init__(self, content, meta=None):
        self.page_content = content
        self.metadata = meta or {}


class _FakeLex:
    """Minimal stand-in for lexical_index.BM25Index."""
    def __init__(self, docs):
        self.docs = docs
        self.metas = [{} for _ in docs]

    def search(self, query, k):
        term = (query.split() or [""])[0].lower()
        return [(i, 1.0) for i, d in enumerate(self.docs) if term in d.lower()][:k]


def test_identifier_detection():
    assert R._IDENT_RX.search("E1035")
    assert R._IDENT_RX.search("90206-1049DE")
    assert R._IDENT_RX.search("RB-204")
    assert not R._IDENT_RX.search("ทุก 1000 ชม")   # bare number, not an identifier


def test_fuse_injects_lexical_hit_for_identifier():
    # Dense only found a semantically-similar (but not the exact) chunk.
    dense = [(_Doc("encoder response error on a joint"), 0.7)]
    lex = _FakeLex(["E1035 dedicated detail page text", "unrelated chunk"])
    out = R._fuse("E1035", dense, lex, 5)
    contents = [d.page_content for d, _ in out]
    assert any("E1035" in c for c in contents)   # lexical-only hit got merged in


def test_fuse_keeps_dense_distance():
    dense = [(_Doc("only dense match here"), 0.42)]
    lex = _FakeLex(["nothing matches"])
    out = R._fuse("explain the encoder", dense, lex, 5)
    # the dense doc keeps its real distance (semantic gating unchanged)
    assert any(abs(dist - 0.42) < 1e-9 for _, dist in out)
