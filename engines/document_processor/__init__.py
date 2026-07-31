"""document_processor package — split from the former document_processor.py god module.

The package root re-exports ONLY the public API (`__all__` below). Internal
helpers live in their submodules (`_base` / `catalog` / `errors` / `ingest`) and
are imported from there by package code; the handful of underscore names kept on
the root are compat re-exports for existing external callers/tests.
"""
from engines.document_processor._base import (
    CATALOG_FILE, CATEGORIES, KINDS, MANUAL_CATEGORIES, TAGS,
    categories_for, ensure_manual_template, get_rebuild_progress, save_uploaded_file,
)
from engines.document_processor.catalog import (
    add_to_catalog, docs_by_tag, get_catalog, get_catalog_tree, get_collections,
    prune_missing_files, set_tag,
)
from engines.document_processor.errors import extract_errors_from_pdf, reextract_all_errors
from engines.document_processor.ingest import (
    delete_document, process_all_pending, process_by_id, process_document,
    rebuild_vector_db, rename_path, scan_and_process_new, upload_and_catalog,
)

# Compat: private helpers still imported from the package root by callers/tests
# (chat_pipeline / run_web helpers / test files). New code should import them
# from their submodule — or better, not at all.
from engines.document_processor._base import (   # noqa: F401
    _category_from_path, _collection_name, _kind_category_from_path,
    _safe_path_segment, _set_progress,
)
from engines.document_processor.catalog import _is_embedded_for, _mark_embedded   # noqa: F401

__all__ = [
    'CATALOG_FILE',
    'CATEGORIES',
    'KINDS',
    'MANUAL_CATEGORIES',
    'TAGS',
    'categories_for',
    'ensure_manual_template',
    'get_rebuild_progress',
    'save_uploaded_file',
    'add_to_catalog',
    'docs_by_tag',
    'get_catalog',
    'get_catalog_tree',
    'get_collections',
    'prune_missing_files',
    'set_tag',
    'extract_errors_from_pdf',
    'reextract_all_errors',
    'delete_document',
    'process_all_pending',
    'process_by_id',
    'process_document',
    'rebuild_vector_db',
    'rename_path',
    'scan_and_process_new',
    'upload_and_catalog',
]
