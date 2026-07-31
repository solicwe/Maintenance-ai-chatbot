from engines.lexical_index import BM25Index


def test_bm25_ranks_exact_token_first():
    docs = [
        "spare parts list index page",
        "Error code E1035 Encoder response error joint",
        "motor power off countermeasure",
    ]
    idx = BM25Index(["a", "b", "c"], docs, [{}, {}, {}])
    hits = idx.search("E1035", 5)
    assert hits, "expected at least one hit"
    assert hits[0][0] == 1  # the doc literally containing E1035


def test_bm25_empty_inputs():
    assert BM25Index([], [], []).search("x", 5) == []
    idx = BM25Index(["a"], ["hello world"], [{}])
    assert idx.search("", 5) == []
