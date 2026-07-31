import os
import json
import tempfile
import threading
from typing import Dict, Any, Optional

# Load a .env file (if present) before anything reads the environment, so all
# entrypoints that import config — the web app AND sync_sources.py — pick up
# MTNBOT_* env vars from one place. Optional: no-op if python-dotenv
# isn't installed or there's no .env. Real env vars always win over .env.
try:
    from dotenv import load_dotenv
    load_dotenv(override=False)
except Exception:
    pass


# Known config keys → expected Python type(s). Drives validate() so a malformed
# config.json (e.g. "vector_search_k": "6" as a string, which silently breaks the
# search top-k) is caught loudly at boot instead of degrading at runtime. Only
# keys with a real behavioural impact are listed; anything unset uses the code
# default and is not a problem.
_SCHEMA: Dict[str, Any] = {
    "search.vector_search_k": int,
    "search.chunk_size": int,
    "search.chunk_overlap": int,
    "search.relevance_threshold": (int, float),
    "search.max_context_chars": int,
    "system.max_context_length": int,
    "system.timeout_seconds": int,
    "ai.local.temperature": (int, float),
    "ai.local.max_tokens": int,
}


class Config:
    def __init__(self, config_file: str = "config.json"):
        self.config_file = config_file
        # Guards the in-memory dict + the file write so concurrent set() calls
        # (two admins, or a settings save racing the sync's last_sync write)
        # don't interleave or corrupt config.json.
        self._lock = threading.RLock()
        self.config = self._load_config()
    
    def _load_config(self) -> Dict[str, Any]:
        """Load configuration from file or create default"""
        if os.path.exists(self.config_file):
            try:
                with open(self.config_file, 'r', encoding='utf-8') as f:
                    return json.load(f)
            except Exception:
                pass
        
        # Default configuration
        # NOTE: all AI settings live under "ai.local" (chat/embed/vision model
        # names, endpoints, vector_db_path) — see engines/llm_client.py. There is
        # no cloud/OpenAI block; the app is local-only.
        default_config = {
            "database": {
                "vector_db_path": "db",
                "error_db_path": "data/error_db.json",
                "knowledge_graph_path": "data/knowledge_graph.json"
            },
            "search": {
                "vector_search_k": 6,
                "chunk_size": 1200,
                "chunk_overlap": 200
            },
            "logging": {
                "log_dir": "logs",
                "level": "INFO"
            },
            "manuals": {
                "manual_dir": "Documents",
                "supported_formats": [".pdf"]
            },
            "system": {
                "max_context_length": 8000,
                "timeout_seconds": 30
            }
        }
        
        # Save default config
        self.save_config(default_config)
        return default_config
    
    def save_config(self, config: Optional[Dict[str, Any]] = None):
        """Save configuration to file (atomic: temp file + os.replace)."""
        config_to_save = config or self.config
        directory = os.path.dirname(self.config_file) or "."
        os.makedirs(directory, exist_ok=True)
        with self._lock:
            # Keep ONE previous generation so an accidental/stale overwrite is
            # recoverable (config.json holds live, hand-tuned settings). Best-effort.
            if os.path.exists(self.config_file):
                try:
                    import shutil
                    shutil.copyfile(self.config_file, self.config_file + ".bak")
                except Exception:
                    pass
            fd, tmp = tempfile.mkstemp(dir=directory, prefix=".tmp-cfg-", suffix=".json")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(config_to_save, f, indent=2, ensure_ascii=False)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, self.config_file)
            except Exception:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
    
    def get(self, key: str, default: Any = None) -> Any:
        """Get configuration value using dot notation (e.g., 'ai.local.chat_model')"""
        keys = key.split('.')
        value = self.config
        
        for k in keys:
            if isinstance(value, dict) and k in value:
                value = value[k]
            else:
                return default
        
        return value
    
    def validate(self) -> list:
        """Type-check known config keys against _SCHEMA.

        Returns a list of human-readable problems (empty == OK). NON-FATAL by
        design: config.json is gitignored live data, so a startup type check
        warns rather than refusing to boot. An unset key is skipped (the code
        default applies). bool is rejected where a number is expected (bool is an
        int subclass, so it would otherwise slip through)."""
        problems = []
        for key, types in _SCHEMA.items():
            val = self.get(key, None)
            if val is None:
                continue
            want = types if isinstance(types, tuple) else (types,)
            if isinstance(val, bool) or not isinstance(val, want):
                names = "/".join(t.__name__ for t in want)
                problems.append(f"{key}: expected {names}, got {type(val).__name__} ({val!r})")
        return problems

    def set(self, key: str, value: Any):
        """Set configuration value using dot notation"""
        keys = key.split('.')
        with self._lock:
            config = self.config
            # Walk to the parent dict, creating/replacing any intermediate node
            # that isn't a dict (so a scalar at a mid-path key can't crash the
            # traversal or silently shadow structure).
            for k in keys[:-1]:
                nxt = config.get(k)
                if not isinstance(nxt, dict):
                    nxt = {}
                    config[k] = nxt
                config = nxt
            config[keys[-1]] = value
            self.save_config()
    
# Global config instance
config = Config()
