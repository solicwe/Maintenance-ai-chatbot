"""Pluggable maintenance data sources — machine list / parts inventory / repair history.

The chat reads ONLY through this adapter layer, never the production server
directly at answer time (see the multi-source plan). The default is the SQL-mirror
MirrorAdapter (real data mirrored to data/mirror/*.json); a plain LocalAdapter
(mc_engine machine list + diagrams from data/diagrams/) and "off" are the other
options, selected by config `sources.provider` ("mssql" | "local" | "off").

The interface is domain-oriented so the adapter, not the caller, owns the joins:

    machine(mc_id)                      -> dict | None
    parts_for(error_code, model, query) -> list[dict]   # parts + MT_Part stock
    repairs_for(mc_id, error_code, q)   -> list[dict]    # Daily-report + outcome
"""

import threading

from config import config
from utils.logger import logger

from engines.data_sources._base import BaseAdapter
from engines.data_sources.local import LocalAdapter
from engines.data_sources.mirror import MirrorAdapter



_adapter = None

_adapter_lock = threading.Lock()



def get_source():
    """Return the configured data-source adapter (cached). Default: mssql."""
    global _adapter
    if _adapter is not None:
        return _adapter
    with _adapter_lock:
        if _adapter is None:  # re-check under the lock
            provider = config.get("sources.provider", "mssql")
            try:
                if provider == "off":
                    _adapter = BaseAdapter()
                elif provider == "local":
                    _adapter = LocalAdapter()
                else:  # 'mssql' (default) and any unknown value
                    _adapter = MirrorAdapter()
            except Exception as e:
                logger.warning(f"Data source '{provider}' unavailable ({e}); falling back to off.")
                _adapter = BaseAdapter()
            logger.info(f"Data source adapter: {_adapter.provider}")
        return _adapter



def invalidate():
    """Drop the cached adapter (call after changing sources.* config)."""
    global _adapter
    with _adapter_lock:
        _adapter = None
