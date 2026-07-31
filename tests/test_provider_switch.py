"""Local-only model/endpoint resolution — pure config logic, no network."""
import copy
from config import config
import engines.llm_client as L


def _snapshot():
    return copy.deepcopy(config.config.get("ai", {}))


def _restore(snap):
    config.config["ai"] = snap
    L.invalidate_client()
    L.invalidate_embeddings()


def _set_local(**local):
    lc = config.config.setdefault("ai", {}).setdefault("local", {})
    lc.update(local)
    L.invalidate_client()
    L.invalidate_embeddings()


def test_always_local():
    assert L._provider() == "local"
    assert L._embed_provider() == "local"


def test_models_and_db_from_config():
    snap = _snapshot()
    try:
        _set_local(chat_model="Qwen/Chat", embed_model="Qwen-Embed",
                   vision_model="Qwen-VL", vector_db_path="db_local")
        assert L.get_model() == "Qwen/Chat"
        assert L._embed_model() == "Qwen-Embed"
        assert L.get_vision_model() == "Qwen-VL"
        assert L.vector_db_path() == "db_local"
    finally:
        _restore(snap)


def _clear_endpoint_env(monkeypatch):
    """Per-model env endpoints win over config by design; clear them so these
    pure-config tests aren't perturbed by a real .env on disk."""
    for v in ("MTNBOT_LOCAL_BASE_URL", "MTNBOT_LOCAL_CHAT_BASE_URL",
              "MTNBOT_LOCAL_EMBED_BASE_URL", "MTNBOT_LOCAL_VISION_BASE_URL"):
        monkeypatch.delenv(v, raising=False)


def test_shared_endpoint(monkeypatch):
    _clear_endpoint_env(monkeypatch)
    snap = _snapshot()
    try:
        _set_local(base_url="http://endpoint:8000/v1",
                   chat_base_url="", embed_base_url="", vision_base_url="")
        assert L._base_url("chat") == "http://endpoint:8000/v1"
        assert L._base_url("embed") == "http://endpoint:8000/v1"
        assert L._base_url("vision") == "http://endpoint:8000/v1"
    finally:
        _restore(snap)


def test_per_model_endpoint_override(monkeypatch):
    _clear_endpoint_env(monkeypatch)
    snap = _snapshot()
    try:
        _set_local(base_url="http://shared:8000/v1", vision_base_url="http://vision:8001/v1")
        assert L._base_url("chat") == "http://shared:8000/v1"
        assert L._base_url("vision") == "http://vision:8001/v1"   # per-model wins
    finally:
        _restore(snap)


def test_base_url_env_wins(monkeypatch):
    monkeypatch.setenv("MTNBOT_LOCAL_BASE_URL", "http://from-env/v1")
    snap = _snapshot()
    try:
        _set_local(base_url="http://from-config/v1")
        assert L._base_url("chat") == "http://from-env/v1"
    finally:
        _restore(snap)


def test_local_api_key_env_wins(monkeypatch):
    monkeypatch.setenv("MTNBOT_LOCAL_API_KEY", "sk-from-env")
    assert L._api_key() == "sk-from-env"


def test_vision_model_blank_degrades(monkeypatch):
    snap = _snapshot()
    try:
        _set_local(vision_model="")
        assert L.get_vision_model() == ""   # blank → caller skips image analysis
    finally:
        _restore(snap)
