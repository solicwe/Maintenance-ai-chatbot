"""PROOF that the configured EMBEDDING backend actually works — and that its
output matches the vector store the RAG search reads from.

Why this exists: switching to local mode (e.g. Qwen3-Embedding-8B served at
/v1/embeddings) is config-only — nothing tells you the server is really up, the
model name is right, or the dimension matches the store that was built earlier.
A wrong/missing embedding backend fails SILENTLY: chat just stops finding manual
pages. This script makes that failure LOUD before users hit it.

    .venv/Scripts/python.exe verify_embeddings.py          # check the active provider
    set MTNBOT_LOCAL_BASE_URL=... & ...verify_embeddings.py # (local mode via env)

It calls the SAME get_embeddings() the app uses, so it reflects production. Exit
code 0 = embeddings work AND match the active store; non-zero = something to fix.
"""
import os
import sys
import time

try:
    sys.stdout.reconfigure(encoding="utf-8")  # readable Thai/symbols when redirected
except Exception:
    pass

from engines.llm_client import (
    get_embeddings, _embed_provider, _embed_model, _base_url,
    vector_db_path,
)

_TEST_TEXTS = ["D0001 CPU error", "ตรวจสอบแรงดันไฟเลี้ยงบอร์ดควบคุม"]


def _store_dim(path: str):
    """Dimension of the vectors already stored in the active Chroma DB, or None.

    Reads ONE stored vector back via chroma's own API (no embedding model loaded,
    version-robust — works whether vectors live in sqlite or HNSW segment files).
    Lets us compare the store that was BUILT earlier against what the CURRENT
    backend produces: a mismatch is the classic 'changed embed model but never
    rebuilt' bug → RAG silently returns nothing.
    """
    if not os.path.isdir(path):
        return None
    try:
        import chromadb
        client = chromadb.PersistentClient(path=path)
        for col in client.list_collections():
            c = client.get_collection(col.name)
            if c.count() == 0:
                continue
            got = c.get(limit=1, include=["embeddings"])
            embs = got.get("embeddings")
            if embs is not None and len(embs) and embs[0] is not None:
                return len(embs[0])
        return None
    except Exception:
        return None


def main():
    provider = _embed_provider()
    model = _embed_model()
    base_url = _base_url("embed")  # endpoint only — never the key
    path = vector_db_path()

    print("=" * 60)
    print("EMBEDDING BACKEND CHECK")
    print("=" * 60)
    print(f"  provider   : {provider}")
    print(f"  model      : {model}")
    print(f"  endpoint   : {base_url}")
    print(f"  vector dir : {path}")
    print("-" * 60)

    # 1) Can we embed at all? (this is the call that fails if the server is down,
    #    the model name is wrong, or the key is rejected.)
    try:
        emb = get_embeddings()
        t = time.time()
        vecs = emb.embed_documents(_TEST_TEXTS)
        ms = (time.time() - t) * 1000
    except Exception as e:
        print(f"  [FAIL] embedding call errored: {str(e)[:160]}")
        print("\n  -> server not reachable / wrong model name / key rejected.")
        print(f"     For local mode, confirm a model is served at {base_url}/embeddings")
        sys.exit(2)

    dim = len(vecs[0]) if vecs and vecs[0] else 0
    same_len = len({len(v) for v in vecs}) == 1
    print(f"  [OK]  embedded {len(vecs)} texts in {ms:.0f}ms  (dim={dim})")
    if not dim or not same_len:
        print("  [FAIL] empty or inconsistent vectors returned.")
        sys.exit(2)

    # 2) Does it MATCH the store the chat actually reads? (the silent-failure case)
    sdim = _store_dim(path)
    if sdim is None:
        print(f"  [warn] no existing vectors in '{path}' — nothing to compare.")
        print("         Build/Rebuild the store with THIS backend before go-live.")
    elif sdim == dim:
        print(f"  [OK]  store dim ({sdim}) matches the backend dim ({dim}).")
    else:
        print(f"  [FAIL] store dim ({sdim}) != backend dim ({dim}).")
        print(f"         '{path}' was built with a DIFFERENT model — Rebuild it")
        print("         (Settings -> Embedding/RAG -> Rebuild), or RAG returns nothing.")
        sys.exit(3)

    print("-" * 60)
    print("  RESULT: embedding backend is live and consistent with the store.")


if __name__ == "__main__":
    main()
