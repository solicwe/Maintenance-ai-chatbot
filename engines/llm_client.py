"""Centralized LLM client + embedding factory.

Everything (chat / embeddings / vision) runs against ONE OpenAI-compatible
endpoint. That can be a self-hosted server on a separate machine (vLLM /
Ollama / LM Studio) or a cloud provider (OpenAI / OpenRouter / Groq) — the
code is identical either way; only MTNBOT_LOCAL_BASE_URL changes. The `openai`
SDK + `langchain_openai` are kept purely as the HTTP transport.

Three models, each invoked ON DEMAND (the web app never holds a model in memory;
it only sends an HTTP request when a feature is actually used):
  - chat    → ai.local.chat_model     (e.g. Qwen3.x)                       /chat
  - embed   → ai.local.embed_model    (e.g. Qwen3-Embedding-8B) → db_local /embeddings
  - vision  → ai.local.vision_model   (e.g. Qwen3-VL-8B-Instruct)          /chat (image)

Endpoint resolution is PER MODEL, so the 3 models can later be split across
different ports / hosts for VRAM management without any code change:
  shared = env MTNBOT_LOCAL_BASE_URL  or  ai.local.base_url
  chat   = ai.local.chat_base_url     or shared
  embed  = ai.local.embed_base_url    or shared
  vision = ai.local.vision_base_url   or shared
The API key is read ONLY from env MTNBOT_LOCAL_API_KEY (never config.json / the
UI); a dummy 'local' is used for servers that ignore the key.
"""

import os
import time
import threading
import httpx
from openai import OpenAI
from httpx import Timeout
from config import config
from utils.logger import logger

_DEFAULT_BASE_URL = "http://127.0.0.1:11434/v1"
# Timeout for local API calls (connect=5s, read/write/pool=60s).
_API_TIMEOUT = Timeout(60.0, connect=5.0)

# Guards the cached client/embedding singletons; a separate lock guards the
# health cache so a slow health ping never blocks client construction.
_lock = threading.Lock()
_health_lock = threading.Lock()


# ── Config / endpoint resolution ──────────────────────────────────────
def _local_cfg() -> dict:
    return config.get("ai.local", {}) or {}


def _api_key() -> str:
    """Local endpoint key — env only (MTNBOT_LOCAL_API_KEY); 'local' if unset."""
    return os.getenv("MTNBOT_LOCAL_API_KEY") or "local"


def _shared_base_url() -> str:
    """The default endpoint for all models — env wins so it stays out of the repo."""
    return os.getenv("MTNBOT_LOCAL_BASE_URL") or _local_cfg().get("base_url") or _DEFAULT_BASE_URL


def _base_url(kind: str) -> str:
    """Per-model endpoint, in priority order:
      env  MTNBOT_LOCAL_<KIND>_BASE_URL   (e.g. ...VISION_BASE_URL = .../vl/v1)
      cfg  ai.local.<kind>_base_url
      shared base
    `kind` ∈ {'chat','embed','vision'}. (Vision often lives on a different path
    than chat/embed, e.g. /vl/v1 vs /v1.)"""
    return (os.getenv(f"MTNBOT_LOCAL_{kind.upper()}_BASE_URL")
            or _local_cfg().get(f"{kind}_base_url")
            or _shared_base_url())


# Compat shims — the cloud/local "provider" concept is gone (always local), but a
# couple of callers still import these. Kept returning "local" so the catalog's
# per-store bookkeeping (document_processor) keeps working unchanged.
def _provider() -> str:
    return "local"


def _embed_provider() -> str:
    return "local"


# ── Model names ───────────────────────────────────────────────────────
def get_model() -> str:
    return _local_cfg().get("chat_model") or "qwen2.5"


def get_vision_model() -> str:
    """Vision model id, or '' when none is configured (caller degrades gracefully)."""
    return _local_cfg().get("vision_model") or ""


def _embed_model() -> str:
    return _local_cfg().get("embed_model") or "Qwen3-Embedding-8B"


# Back-compat alias (older callers / scripts).
def _active_embed_model() -> str:
    return _embed_model()


def get_temperature() -> float:
    return _local_cfg().get("temperature", config.get("llm.temperature", 0))


def get_max_tokens() -> int:
    return _local_cfg().get("max_tokens", config.get("llm.max_tokens", 4000))


def vector_db_path() -> str:
    """The single local vector-store directory (db_local)."""
    return _local_cfg().get("vector_db_path") or "db_local"


# ── Health Check / Circuit Breaker ─────────────────────────────────────
_last_health_check = 0.0
_health_ok = True
_HEALTH_CHECK_INTERVAL = 30  # seconds between checks
_HEALTH_CHECK_TIMEOUT = 3.0  # fast timeout for the health ping


def check_health() -> bool:
    """Quick health check of the local CHAT endpoint (/models). Cached 30s.
    Reads metadata only — never loads a model."""
    global _last_health_check, _health_ok
    now = time.time()
    if now - _last_health_check < _HEALTH_CHECK_INTERVAL:
        return _health_ok
    with _health_lock:
        now = time.time()
        if now - _last_health_check < _HEALTH_CHECK_INTERVAL:
            return _health_ok
        try:
            resp = httpx.get(
                f"{_base_url('chat')}/models",
                headers={"Authorization": f"Bearer {_api_key()}"},
                timeout=_HEALTH_CHECK_TIMEOUT,
            )
            _health_ok = resp.status_code == 200
        except Exception:
            _health_ok = False
        _last_health_check = now
    if not _health_ok:
        logger.warning("Local AI health check FAILED — check the local server endpoint/connectivity")
    return _health_ok


# ── Chat client (lazy singleton) ──────────────────────────────────────
_client_instance = None
_client_hash = None


def get_client() -> OpenAI:
    """OpenAI-compatible client pointed at the local CHAT endpoint (lazy/cached)."""
    global _client_instance, _client_hash
    h = f"chat|{_base_url('chat')}|{_api_key()}"
    if _client_instance is not None and _client_hash == h:
        return _client_instance
    with _lock:
        h = f"chat|{_base_url('chat')}|{_api_key()}"
        if _client_instance is not None and _client_hash == h:
            return _client_instance
        _client_instance = OpenAI(api_key=_api_key(), base_url=_base_url('chat'), timeout=_API_TIMEOUT)
        _client_hash = h
        logger.info(f"LLM client initialized: base_url={_base_url('chat')} model={get_model()}")
        return _client_instance


# ── Vision client (lazy singleton) — own endpoint so chat/vision can split ──
_vision_client = None
_vision_hash = None


def get_vision_client() -> OpenAI:
    """OpenAI-compatible client pointed at the local VISION endpoint (lazy/cached).
    Defaults to the same endpoint as chat unless ai.local.vision_base_url is set."""
    global _vision_client, _vision_hash
    h = f"vision|{_base_url('vision')}|{_api_key()}"
    if _vision_client is not None and _vision_hash == h:
        return _vision_client
    with _lock:
        h = f"vision|{_base_url('vision')}|{_api_key()}"
        if _vision_client is not None and _vision_hash == h:
            return _vision_client
        _vision_client = OpenAI(api_key=_api_key(), base_url=_base_url('vision'), timeout=_API_TIMEOUT)
        _vision_hash = h
        return _vision_client


def invalidate_client():
    """Force re-creation of the chat + vision clients on next call."""
    global _client_instance, _client_hash, _vision_client, _vision_hash
    _client_instance = None
    _client_hash = None
    _vision_client = None
    _vision_hash = None


# ── Embeddings (lazy singleton) ───────────────────────────────────────
_embeddings_instance = None
_embeddings_hash = None


def get_embeddings():
    """Langchain OpenAI-compatible embedding function pointed at the local EMBED
    endpoint (lazy/cached). Local servers expose /v1/embeddings."""
    global _embeddings_instance, _embeddings_hash
    h = f"embed|{_base_url('embed')}|{_embed_model()}"
    if _embeddings_instance is not None and _embeddings_hash == h:
        return _embeddings_instance
    with _lock:
        h = f"embed|{_base_url('embed')}|{_embed_model()}"
        if _embeddings_instance is not None and _embeddings_hash == h:
            return _embeddings_instance
        from langchain_openai import OpenAIEmbeddings
        # Same request timeout as chat (an embeddings stall mustn't hang a chat).
        # max_retries defaults to 0 so a stalled call frees the worker in ~timeout.
        # Local embedding servers don't use OpenAI's tiktoken tokenizer, so disable
        # the ctx-length check (it would re-tokenize with tiktoken and mis-batch).
        _embeddings_instance = OpenAIEmbeddings(
            api_key=_api_key(), base_url=_base_url('embed'), model=_embed_model(),
            timeout=_API_TIMEOUT, max_retries=config.get("embedding.max_retries", 0),
            check_embedding_ctx_length=False,
        )
        _embeddings_hash = h
        logger.info(f"Embeddings initialized: model={_embed_model()}")
        return _embeddings_instance


def invalidate_embeddings():
    """Force re-creation of embeddings on next call (after config change)."""
    global _embeddings_instance, _embeddings_hash
    _embeddings_instance = None
    _embeddings_hash = None
