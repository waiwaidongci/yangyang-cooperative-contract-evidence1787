"""Compatibility entry point for keyword payment-term search.

The implementation lives in :mod:`service.domain.keyword_search`; this module
re-exports its public surface for callers that import the capability by the
business name ``payment_search``.
"""

from .keyword_search import (
    DEFAULT_LIMIT,
    MAX_KEYWORDS,
    MAX_LIMIT,
    WORD_RUN,
    build_result,
    chapter_visible,
    explain,
    load_candidates,
    make_snippet,
    match_keywords,
    normalize_text,
    parse_keywords,
    parse_request,
    rank_rows,
    retrieval,
    search,
)

__all__ = [
    "DEFAULT_LIMIT", "MAX_KEYWORDS", "MAX_LIMIT", "WORD_RUN",
    "build_result", "chapter_visible", "explain", "load_candidates",
    "make_snippet", "match_keywords", "normalize_text", "parse_keywords",
    "parse_request", "rank_rows", "retrieval", "search",
]
