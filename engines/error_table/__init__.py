"""error_table package — split from the former error_table.py god module.

The package root re-exports ONLY the public API (`__all__` below). Column/sheet
parsing internals live in `columns`, storage paths/locks in `_base`, xlsx access
in `store`, import orchestration in `core`, and chat context building in
`context`; the underscore names kept on the root are compat re-exports for
existing external callers/tests.
"""
from engines.error_table._base import (
    ERROR_TABLES_DIR, ERROR_TABLE_XLSX, PART_YA_PATH, REGISTRY_PATH, T_SCOPE,
    T_SOURCE_PDF, ensure_registry, scope_key,
)
from engines.error_table.store import (
    list_controllers, load_error_rows, load_error_rows_for, load_part_candidates,
    load_part_candidates_for, load_part_ya, part_ya_delete, part_ya_list,
    part_ya_set, save_part_ya, search_parts, seed_part_ya_for, seed_part_ya_map,
)
from engines.error_table.core import (
    add_error_row, delete_controller, ensure_loaded, force_import,
    import_scope, import_to_error_db, register_error_excel, register_excel,
    register_ya_excel, reimport_scope, seed_t_from_files, update_error_row,
)
from engines.error_table.context import (
    format_parts_context, manual_pages_for_code, manual_reference_context,
    resolve_error, ya_stock,
)

# Compat: private helpers still imported from the package root by callers/tests.
# New code should import them from their submodule — or better, not at all.
from engines.error_table.columns import (   # noqa: F401
    _alias_get, _compose_context, _header_index, _missing_error_columns,
    _parse_part_rows, _pick_part_columns, _split_parts,
)
from engines.error_table.context import _page_label   # noqa: F401
from engines.error_table._base import (   # noqa: F401
    _ERR_SHEET, _part_ya_path, _save_registry, _scope_xlsx, _scope_ya_xlsx,
)

__all__ = [
    'ERROR_TABLES_DIR',
    'ERROR_TABLE_XLSX',
    'PART_YA_PATH',
    'REGISTRY_PATH',
    'T_SCOPE',
    'T_SOURCE_PDF',
    'ensure_registry',
    'scope_key',
    'list_controllers',
    'load_error_rows',
    'load_error_rows_for',
    'load_part_candidates',
    'load_part_candidates_for',
    'load_part_ya',
    'part_ya_delete',
    'part_ya_list',
    'part_ya_set',
    'save_part_ya',
    'search_parts',
    'seed_part_ya_for',
    'seed_part_ya_map',
    'add_error_row',
    'delete_controller',
    'ensure_loaded',
    'force_import',
    'import_scope',
    'import_to_error_db',
    'register_error_excel',
    'register_excel',
    'register_ya_excel',
    'reimport_scope',
    'seed_t_from_files',
    'update_error_row',
    'format_parts_context',
    'manual_pages_for_code',
    'manual_reference_context',
    'resolve_error',
    'ya_stock',
]
