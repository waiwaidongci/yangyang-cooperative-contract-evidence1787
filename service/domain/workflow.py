"""Bind operations for the CLI and HTTP entry points."""

from . import clause_editions, buyer_access, term_comparison, comparison_notes, review_outbox
from . import contract_editions, keyword_search


def configure(db):
    clause_editions.configure(db)
    buyer_access.configure(db)
    comparison_notes.configure(db)
    review_outbox.configure(db)
    contract_editions.configure(db)


ACTIONS = {
    "publish-source": clause_editions.publish,
    "withdraw-source": clause_editions.withdraw,
    "source-history": clause_editions.history,
    "grant-desk": buyer_access.grant,
    "desk-access": buyer_access.inspect,
    "block-desk": buyer_access.freeze,
    "desk-history": buyer_access.history,
    "desk-version-status": buyer_access.version_status,
    "preview-grant": buyer_access.preview_change,
    "compare-clauses": term_comparison.search,
    "explain-compare-clauses": term_comparison.search_explain,
    "compose-clause-memo": comparison_notes.build,
    "read-answer": comparison_notes.read,
    "answer-metadata": comparison_notes.metadata,
    "answer-diff": comparison_notes.diff,
    "confirm-answer-digest": comparison_notes.confirm_digest,
    "queue-delivery": review_outbox.enqueue,
    "preview-delivery": review_outbox.preview,
    "acknowledge-delivery": review_outbox.acknowledge,
    "cancel-delivery": review_outbox.cancel,
    "delivery-history": review_outbox.history,
    "reconcile-deliveries": review_outbox.reconcile,
    # Contract edition batch lifecycle and chapter withdrawal ledger.
    "register-contract-edition": contract_editions.register_edition,
    "register-contract-version": contract_editions.register_edition,
    "register-edition": contract_editions.register_edition,
    "ingest-contract-chapters": contract_editions.ingest_batch,
    "ingest-chapter-batch": contract_editions.ingest_batch,
    "ingest-chapters": contract_editions.ingest_batch,
    "activate-contract-edition": contract_editions.activate,
    "activate-contract-version": contract_editions.activate,
    "activate-edition": contract_editions.activate,
    "switch-contract-edition": contract_editions.activate,
    "publish-contract-edition": contract_editions.activate,
    "withdraw-contract-chapter": contract_editions.withdraw_chapter,
    "withdraw-chapter": contract_editions.withdraw_chapter,
    "restore-contract-chapter": contract_editions.restore_chapter,
    "restore-chapter": contract_editions.restore_chapter,
    "run-chapter-index": contract_editions.run_index,
    "resume-chapter-index": contract_editions.run_index,
    "reindex-chapters": contract_editions.run_index,
    "rebuild-chapter-index": contract_editions.run_index,
    "chapter-index-status": contract_editions.index_status,
    "contract-edition-status": contract_editions.status,
    # Keyword payment-term retrieval.
    "search": keyword_search.search,
    "payment-search": keyword_search.search,
    "search-payment-terms": keyword_search.search,
    "search-payment-clauses": keyword_search.search,
    "search-keywords": keyword_search.search,
    "keyword-search": keyword_search.search,
    "find-payment-terms": keyword_search.search,
    "query-payment-terms": keyword_search.search,
    "explain-payment-search": keyword_search.explain,
}

# Permission checks and publication invalidation always use live state.
REPLAY_ACTIONS = {
    "publish-source", "withdraw-source", "grant-desk", "block-desk",
    "register-contract-edition", "register-contract-version", "register-edition",
    "ingest-contract-chapters", "ingest-chapter-batch", "ingest-chapters",
    "activate-contract-edition", "activate-contract-version", "activate-edition",
    "switch-contract-edition", "publish-contract-edition",
    "withdraw-contract-chapter", "withdraw-chapter",
    "restore-contract-chapter", "restore-chapter",
    "run-chapter-index", "resume-chapter-index",
    "reindex-chapters", "rebuild-chapter-index",
}
