"""Compatibility facade for the contract keyword-search capability.

Bundles the edition lifecycle (:mod:`service.domain.contract_editions`) and
the keyword read model (:mod:`service.domain.keyword_search`) under the
business-facing module name ``contract_search``.
"""

from .contract_editions import (
    activate,
    batch_items,
    chapter_list,
    configure,
    index_dirty,
    index_status,
    ingest_batch,
    register_edition,
    restore_chapter,
    run_index,
    status,
    withdraw_chapter,
)
from .keyword_search import (
    explain,
    match_keywords,
    normalize_text,
    parse_keywords,
    rank_rows,
    retrieval,
    search,
)

__all__ = [
    "activate", "batch_items", "chapter_list", "configure", "index_dirty",
    "index_status", "ingest_batch", "register_edition", "restore_chapter",
    "run_index", "status", "withdraw_chapter",
    "explain", "match_keywords", "normalize_text", "parse_keywords",
    "rank_rows", "retrieval", "search",
]
