"""Keyword retrieval over the active edition of each contract.

Every read re-resolves the calling desk's effective audiences and re-evaluates
the publisher withdrawal/restore ledger against the current index projection.
Chapters are matched by distinct query keywords found as normalized substrings;
the primary ranking key is the number of matched keywords (more matches first),
with contract/chapter identifiers as deterministic tie-breakers.  Occurrence
counts are reported as diagnostics but do not change the stated ordering axis.

Each hit carries its edition (version) and full provenance (contract, chapter,
batch and ingestion sequence).
"""

import re
import unicodedata

from . import buyer_access
from .clause_editions import identifier, integer

MAX_KEYWORDS = 16
MAX_KEYWORD_LENGTH = 128
MAX_QUERY_LENGTH = 512
MAX_CONTRACTS = 32
DEFAULT_LIMIT = 20
MAX_LIMIT = 100
MAX_OFFSET = 10_000
WHITESPACE = re.compile(r"\s+")
WORD_RUN = re.compile(r"[^\W_]+", re.UNICODE)


def normalize_text(value):
    """NFKD/case-fold normalization with collapsed whitespace.

    CJK characters are untouched by NFKD, so Chinese keywords match as literal
    phrases against the normalized chapter text.
    """
    folded = unicodedata.normalize("NFKD", str(value)).casefold()
    without_marks = "".join(ch for ch in folded if not unicodedata.combining(ch))
    return WHITESPACE.sub(" ", without_marks).strip()


def _keyword_list(raw):
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_KEYWORDS:
        raise ValueError(f"keywords must be an array of 1..{MAX_KEYWORDS} phrases")
    keywords = []
    for item in raw:
        if not isinstance(item, str):
            raise ValueError("Each keyword must be a string")
        keyword = normalize_text(item)
        if not keyword or len(keyword) > MAX_KEYWORD_LENGTH:
            raise ValueError(f"Each keyword must normalize to 1..{MAX_KEYWORD_LENGTH} characters")
        if keyword not in keywords:
            keywords.append(keyword)
    if not keywords:
        raise ValueError("At least one non-empty keyword is required")
    return keywords


def _keywords_from_text(query):
    if not isinstance(query, str) or not 1 <= len(query) <= MAX_QUERY_LENGTH:
        raise ValueError(f"query must be a string of 1..{MAX_QUERY_LENGTH} characters")
    keywords = []
    for keyword in WORD_RUN.findall(normalize_text(query)):
        if keyword not in keywords:
            keywords.append(keyword)
    if not keywords:
        raise ValueError("query must contain at least one keyword")
    return keywords[:MAX_KEYWORDS]


def parse_keywords(data):
    raw_keywords = data.get("keywords")
    if isinstance(raw_keywords, list):
        return _keyword_list(raw_keywords)
    if isinstance(raw_keywords, str):
        return _keywords_from_text(raw_keywords)
    query = data.get("query")
    if isinstance(query, dict):
        # Tolerate the nested query-object convention of the comparison actions.
        if query.get("keywords") is not None:
            return parse_keywords({"keywords": query["keywords"]})
        query = query.get("text") or query.get("q") or query.get("term") or query.get("query")
    if query is None:
        query = data.get("q") or data.get("term") or data.get("text")
    if query is None:
        raise ValueError("Provide either keywords (array) or query (string)")
    return _keywords_from_text(query)


def parse_request(data):
    desk = identifier(data["desk"])
    at = integer(data["at"], "at")
    keywords = parse_keywords(data)
    contracts = None
    if data.get("contracts") is not None:
        raw = data["contracts"]
        if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_CONTRACTS:
            raise ValueError(f"contracts must be an array of 1..{MAX_CONTRACTS} identifiers")
        contracts = [identifier(item) for item in raw]
        if len(set(contracts)) != len(contracts):
            raise ValueError("Contract filters must be unique")
    limit = integer(data.get("limit", DEFAULT_LIMIT), "limit", 1, MAX_LIMIT)
    offset = integer(data.get("offset", 0), "offset", 0, MAX_OFFSET)
    return desk, at, keywords, contracts, limit, offset


def load_candidates(db, contracts=None):
    """All indexed chapters belonging to a contract's currently active edition.

    Withdrawal and restore state is joined as event sequence maxima so the
    visibility predicate can be evaluated per edition occurrence.
    """
    sql = """
        SELECT i.contract AS contract,
               i.edition AS edition,
               i.chapter AS chapter,
               i.haystack AS haystack,
               i.ingest_seq AS ingest_seq,
               i.indexed_at AS indexed_at,
               c.title AS chapter_title,
               c.audience AS audience,
               c.body AS body,
               c.batch_id AS batch_id,
               h.caption AS contract_caption,
               h.generation AS head_generation,
               COALESCE(w.wseq, 0) AS withdraw_seq,
               COALESCE(r.rseq, 0) AS restore_seq
        FROM chapter_index i
        JOIN contract_head h
          ON h.contract = i.contract AND h.active_edition = i.edition
        JOIN contract_chapter c
          ON c.contract = i.contract AND c.edition = i.edition AND c.chapter = i.chapter
        LEFT JOIN (
            SELECT contract, chapter, MAX(seq) AS wseq
            FROM chapter_event WHERE kind='withdraw' GROUP BY contract, chapter
        ) w ON w.contract = i.contract AND w.chapter = i.chapter
        LEFT JOIN (
            SELECT contract, chapter, edition, MAX(seq) AS rseq
            FROM chapter_event WHERE kind='restore' GROUP BY contract, chapter, edition
        ) r ON r.contract = i.contract AND r.chapter = i.chapter AND r.edition = i.edition
        WHERE h.active_edition IS NOT NULL
    """
    args = []
    if contracts:
        sql += " AND i.contract IN ({})".format(",".join("?" for _ in contracts))
        args.extend(contracts)
    sql += " ORDER BY i.contract, i.chapter"
    return [dict(row) for row in db.execute(sql, args)]


def chapter_visible(row, audiences):
    """Desk audience gate plus the withdrawal/restore ledger predicate.

    A chapter with no withdrawal event is visible.  Once withdrawn, an occurrence
    is visible only when a restore event targeting this exact edition is newer
    than the latest withdrawal for the chapter.
    """
    if row["audience"] not in audiences:
        return False
    withdrawal = row["withdraw_seq"]
    return withdrawal == 0 or row["restore_seq"] > withdrawal


def ledger_visible(row):
    withdrawal = row["withdraw_seq"]
    return withdrawal == 0 or row["restore_seq"] > withdrawal


def match_keywords(haystack, keywords):
    matched = []
    occurrences = 0
    for keyword in keywords:
        hits = haystack.count(keyword)
        if hits:
            matched.append(keyword)
            occurrences += hits
    return matched, len(matched), occurrences


def make_snippet(haystack, matched, radius=36):
    positions = [haystack.find(keyword) for keyword in matched]
    positions = [pos for pos in positions if pos >= 0]
    if not positions:
        return haystack[: radius * 2]
    pos = min(positions)
    start = max(0, pos - radius)
    end = min(len(haystack), pos + radius * 2)
    snippet = haystack[start:end]
    return ("…" if start > 0 else "") + snippet + ("…" if end < len(haystack) else "")


def build_result(row, matched, match_count, match_total, rank):
    source = {
        "contract": row["contract"],
        "contract_caption": row["contract_caption"],
        "version": row["edition"],
        "edition": row["edition"],
        "chapter": row["chapter"],
        "chapter_title": row["chapter_title"],
        "audience": row["audience"],
        "batch_id": row["batch_id"],
        "ingest_seq": row["ingest_seq"],
        "indexed_at": row["indexed_at"],
        "head_generation": row["head_generation"],
    }
    return {
        "rank": rank,
        "contract": row["contract"],
        "contract_caption": row["contract_caption"],
        "version": row["edition"],
        "edition": row["edition"],
        "chapter": row["chapter"],
        "chapter_title": row["chapter_title"],
        "audience": row["audience"],
        "text": row["body"],
        "match_count": match_count,
        "matched_count": match_count,
        "match_total": match_total,
        "matched_keywords": matched,
        "snippet": make_snippet(row["haystack"], matched),
        "source": source,
        "provenance": dict(source),
    }


def rank_rows(candidates, audiences, keywords):
    scored = []
    for row in candidates:
        if not chapter_visible(row, audiences):
            continue
        matched, count, total = match_keywords(row["haystack"], keywords)
        if count == 0:
            continue
        scored.append((row, matched, count, total))
    # The stated ranking axis is the number of distinct matched keywords.
    # Equal counts keep a deterministic provenance order (contract, chapter).
    scored.sort(key=lambda item: (-item[2], item[0]["contract"], item[0]["chapter"]))
    return scored


def retrieval(db, desk, at, keywords, contracts=None, limit=DEFAULT_LIMIT, offset=0):
    policy = buyer_access.effective(db, desk, at)
    audiences = set(policy["audiences"])
    candidates = load_candidates(db, contracts)
    scored = rank_rows(candidates, audiences, keywords)
    total = len(scored)
    page = scored[offset:offset + limit]
    results = [
        build_result(row, matched, count, total_hits, offset + index + 1)
        for index, (row, matched, count, total_hits) in enumerate(page)
    ]
    scanned = sorted({
        (row["contract"], row["edition"], row["contract_caption"])
        for row in candidates
        if chapter_visible(row, audiences)
    })
    return {
        "desk": desk,
        "policy_revision": policy["revision"],
        "audiences": policy["audiences"],
        "at": at,
        "keywords": keywords,
        "contracts_scanned": [
            {"contract": contract, "version": edition, "caption": caption}
            for contract, edition, caption in scanned
        ],
        "total": total,
        "offset": offset,
        "limit": limit,
        "returned": len(results),
        "results": results,
    }


def search(db, data):
    desk, at, keywords, contracts, limit, offset = parse_request(data)
    return retrieval(db, desk, at, keywords, contracts, limit, offset)


def explain(db, data):
    desk, at, keywords, contracts, _limit, _offset = parse_request(data)
    policy = buyer_access.effective(db, desk, at)
    audiences = set(policy["audiences"])
    buckets = {}
    for row in load_candidates(db, contracts):
        bucket = buckets.setdefault(row["contract"], {
            "contract": row["contract"],
            "caption": row["contract_caption"],
            "active_edition": row["edition"],
            "indexed": 0,
            "audience_visible": 0,
            "ledger_visible": 0,
            "matched": 0,
            "withdrawn_hidden": 0,
            "audience_hidden": 0,
        })
        bucket["indexed"] += 1
        audience_ok = row["audience"] in audiences
        ledger_ok = ledger_visible(row)
        if not audience_ok:
            bucket["audience_hidden"] += 1
        if audience_ok and not ledger_ok:
            bucket["withdrawn_hidden"] += 1
        if audience_ok and ledger_ok:
            bucket["audience_visible"] += 1
            bucket["ledger_visible"] += 1
            _matched, count, _total = match_keywords(row["haystack"], keywords)
            if count:
                bucket["matched"] += 1
    contract_reports = [buckets[key] for key in sorted(buckets)]
    return {
        "desk": desk,
        "policy_revision": policy["revision"],
        "audiences": policy["audiences"],
        "at": at,
        "keywords": keywords,
        "contracts": contract_reports,
        "result_count": sum(bucket["matched"] for bucket in contract_reports),
    }
