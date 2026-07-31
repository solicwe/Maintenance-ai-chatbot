"""data_sources package — split from the former data_sources.py god module.

The package root re-exports ONLY the public adapter API. Internal constants and
loaders stay in their submodules (`_base` / `local` / `mirror` / `factory`).
"""
from engines.data_sources._base import BaseAdapter
from engines.data_sources.local import LocalAdapter
from engines.data_sources.mirror import MirrorAdapter
from engines.data_sources.factory import get_source, invalidate

# Compat: still imported from the package root by callers/tests.
from engines.data_sources.mirror import _alnum   # noqa: F401

__all__ = [
    'BaseAdapter',
    'LocalAdapter',
    'MirrorAdapter',
    'get_source',
    'invalidate',
]
