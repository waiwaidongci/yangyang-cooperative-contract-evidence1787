"""Contract editions, registered chapter manifests and batch ingestion.

The lifecycle implements the publication protocol for keyword search:

* A contract has ordered editions.  An edition first registers the exact set of
  chapter identifiers it must contain (the manifest).
* Chapter records arrive in batches and land in the canonical ``contract_chapter``
  store.  The old active edition keeps serving searches until the new manifest is
  complete and the cutover action flips the contract head in one transaction.
* The chapter index is a resumable projection of the canonical records.  Each
  write marks the projection dirty; ``run-chapter-index`` processes a bounded
  number of dirty rows in arrival order, so an interrupted run simply resumes
  by calling the action again.
* Publisher withdrawals are durable per ``(contract, chapter)`` events and apply
  to every edition.  A restore is an explicit event targeted at one edition; a
  chapter occurrence is visible only when its edition's latest restore is newer
  than the latest withdrawal.  Query-time evaluation makes late index records
  incapable of resurrecting a withdrawn chapter.
"""

import hashlib
import re

from ..errors import ServiceError
from .clause_editions import identifier, integer, label

MAX_CHAPTERS_PER_EDITION = 64
MAX_BATCH_ITEMS = 32
MAX_BODY = 12000
MAX_REASON = 256
WHITESPACE = re.compile(r"\s+")


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS contract_head(
            contract TEXT PRIMARY KEY,
            caption TEXT NOT NULL,
            active_edition INTEGER,
            generation INTEGER NOT NULL DEFAULT 0,
            switched_at INTEGER NOT NULL DEFAULT 0
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS contract_edition(
            contract TEXT NOT NULL,
            edition INTEGER NOT NULL CHECK(edition > 0),
            caption TEXT NOT NULL,
            manifest_count INTEGER NOT NULL CHECK(manifest_count > 0),
            state TEXT NOT NULL CHECK(state IN ('registering','ready','active','superseded')),
            registered_at INTEGER NOT NULL,
            completed_at INTEGER NOT NULL DEFAULT 0,
            activated_at INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(contract, edition)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS contract_chapter_plan(
            contract TEXT NOT NULL,
            edition INTEGER NOT NULL,
            chapter TEXT NOT NULL,
            PRIMARY KEY(contract, edition, chapter),
            FOREIGN KEY(contract, edition) REFERENCES contract_edition(contract, edition)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS contract_chapter(
            contract TEXT NOT NULL,
            edition INTEGER NOT NULL,
            chapter TEXT NOT NULL,
            title TEXT NOT NULL,
            audience TEXT NOT NULL,
            body TEXT NOT NULL,
            content_digest TEXT NOT NULL,
            batch_id TEXT,
            ingest_seq INTEGER NOT NULL UNIQUE,
            ingested_at INTEGER NOT NULL,
            indexed_digest TEXT,
            PRIMARY KEY(contract, edition, chapter),
            FOREIGN KEY(contract, edition, chapter)
                REFERENCES contract_chapter_plan(contract, edition, chapter)
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS contract_chapter_seq ON contract_chapter(ingest_seq)")
    db.execute("""
        CREATE TABLE IF NOT EXISTS chapter_index(
            contract TEXT NOT NULL,
            edition INTEGER NOT NULL,
            chapter TEXT NOT NULL,
            haystack TEXT NOT NULL,
            content_digest TEXT NOT NULL,
            ingest_seq INTEGER NOT NULL,
            indexed_at INTEGER NOT NULL,
            PRIMARY KEY(contract, edition, chapter)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS chapter_event(
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            contract TEXT NOT NULL,
            chapter TEXT NOT NULL,
            kind TEXT NOT NULL CHECK(kind IN ('withdraw','restore')),
            edition INTEGER,
            at INTEGER NOT NULL,
            reason TEXT NOT NULL DEFAULT ''
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS chapter_event_target ON chapter_event(contract, chapter, seq)")


def body_text(value):
    if not isinstance(value, str):
        raise ValueError("Chapter text must be a string")
    value = value.strip()
    if not value or len(value) > MAX_BODY:
        raise ValueError(f"Chapter text must contain between 1 and {MAX_BODY} characters")
    return value


def reason_text(value):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("Reason must be a string")
    value = WHITESPACE.sub(" ", value.strip())
    if len(value) > MAX_REASON:
        raise ValueError(f"Reason must contain at most {MAX_REASON} characters")
    return value


def chapter_list(value):
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_CHAPTERS_PER_EDITION:
        raise ValueError(f"chapters must be an array of 1..{MAX_CHAPTERS_PER_EDITION} identifiers")
    chapters = []
    for item in value:
        if isinstance(item, str):
            chapter = identifier(item)
        elif isinstance(item, dict):
            chapter = identifier(item["chapter"])
        else:
            raise ValueError("Each registered chapter must be an identifier or an object")
        chapters.append(chapter)
    if len(set(chapters)) != len(chapters):
        raise ValueError("Registered chapter identifiers must be unique")
    return chapters


def batch_items(value):
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_BATCH_ITEMS:
        raise ValueError(f"chapters must be an array of 1..{MAX_BATCH_ITEMS} chapter records")
    items = []
    for raw in value:
        if not isinstance(raw, dict):
            raise ValueError("Each chapter record must be a JSON object")
        item = {
            "chapter": identifier(raw["chapter"]),
            "title": label(raw["title"], 128),
            "audience": identifier(raw["audience"]),
            "body": body_text(raw["text"]),
        }
        items.append(item)
    keys = [(item["chapter"]) for item in items]
    if len(set(keys)) != len(keys):
        raise ValueError("A batch must not contain the same chapter twice")
    return items


def get_edition(db, contract, edition):
    return db.execute(
        "SELECT * FROM contract_edition WHERE contract=? AND edition=?",
        (contract, edition),
    ).fetchone()


def active_head(db, contract):
    return db.execute("SELECT * FROM contract_head WHERE contract=?", (contract,)).fetchone()


def manifest_chapters(db, contract, edition):
    return [row[0] for row in db.execute(
        "SELECT chapter FROM contract_chapter_plan WHERE contract=? AND edition=? ORDER BY chapter",
        (contract, edition),
    )]


def missing_chapters(db, contract, edition):
    return [row[0] for row in db.execute("""
        SELECT p.chapter
        FROM contract_chapter_plan p
        LEFT JOIN contract_chapter c
          ON c.contract=p.contract AND c.edition=p.edition AND c.chapter=p.chapter
        WHERE p.contract=? AND p.edition=? AND c.chapter IS NULL
        ORDER BY p.chapter
    """, (contract, edition))]


def register_edition(db, data):
    contract = identifier(data["contract"])
    caption = label(data["caption"], 200)
    edition = integer(data["edition"], "edition", 1)
    chapters = chapter_list(data["chapters"])
    at = integer(data.get("at", 0), "at")
    expected = db.execute(
        "SELECT COALESCE(MAX(edition),0)+1 FROM contract_edition WHERE contract=?",
        (contract,),
    ).fetchone()[0]
    if edition != expected:
        raise ServiceError(409, "edition_sequence", f"Next edition is {expected}")
    db.execute("""
        INSERT INTO contract_edition(contract,edition,caption,manifest_count,state,registered_at)
        VALUES(?,?,?,?,'registering',?)
    """, (contract, edition, caption, len(chapters), at))
    db.executemany(
        "INSERT INTO contract_chapter_plan(contract,edition,chapter) VALUES(?,?,?)",
        [(contract, edition, chapter) for chapter in chapters],
    )
    # The head is created without an active edition; the first cutover fills it.
    db.execute("""
        INSERT OR IGNORE INTO contract_head(contract,caption,active_edition,generation,switched_at)
        VALUES(?,?,NULL,0,0)
    """, (contract, caption))
    head = active_head(db, contract)
    return {
        "contract": contract,
        "edition": edition,
        "caption": caption,
        "state": "registering",
        "manifest_count": len(chapters),
        "chapters": chapters,
        "active_edition": head["active_edition"],
    }


def ingest_batch(db, data):
    contract = identifier(data["contract"])
    edition = integer(data["edition"], "edition", 1)
    at = integer(data.get("at", 0), "at")
    batch_id = data.get("batch_id")
    if batch_id is not None:
        batch_id = identifier(batch_id)
    items = batch_items(data["chapters"])
    edition_row = get_edition(db, contract, edition)
    if edition_row is None:
        raise ServiceError(404, "edition_missing", "Register this contract edition before ingesting chapters")
    if edition_row["state"] in ("active", "superseded"):
        raise ServiceError(409, "edition_closed",
                            "Only registering or ready editions accept chapter batches; register a new edition")
    planned = set(manifest_chapters(db, contract, edition))
    for item in items:
        if item["chapter"] not in planned:
            raise ServiceError(422, "chapter_not_registered",
                               f"Chapter {item['chapter']!r} is not in the registered manifest for edition {edition}")
    for item in items:
        digest = hashlib.sha256(
            "\x1f".join((item["title"], item["audience"], item["body"])).encode("utf-8")
        ).hexdigest()
        next_seq = db.execute(
            "SELECT COALESCE(MAX(ingest_seq),0)+1 FROM contract_chapter"
        ).fetchone()[0]
        db.execute("""
            INSERT INTO contract_chapter(
                contract,edition,chapter,title,audience,body,content_digest,batch_id,
                ingest_seq,ingested_at,indexed_digest)
            VALUES(?,?,?,?,?,?,?,?,?,?,NULL)
            ON CONFLICT(contract,edition,chapter) DO UPDATE SET
                title=excluded.title,
                audience=excluded.audience,
                body=excluded.body,
                content_digest=excluded.content_digest,
                batch_id=excluded.batch_id,
                ingest_seq=excluded.ingest_seq,
                ingested_at=excluded.ingested_at,
                indexed_digest=NULL
        """, (contract, edition, item["chapter"], item["title"], item["audience"],
              item["body"], digest, batch_id, next_seq, at))
    received = db.execute("""
        SELECT COUNT(*) FROM contract_chapter WHERE contract=? AND edition=?
    """, (contract, edition)).fetchone()[0]
    complete = received >= edition_row["manifest_count"]
    state = edition_row["state"]
    completed_at = edition_row["completed_at"]
    if complete and state == "registering":
        state = "ready"
        completed_at = at
        db.execute(
            "UPDATE contract_edition SET state='ready', completed_at=? WHERE contract=? AND edition=?",
            (at, contract, edition),
        )
    return {
        "contract": contract,
        "edition": edition,
        "state": state,
        "ingested": len(items),
        "received": received,
        "manifest": edition_row["manifest_count"],
        "complete": complete,
        "missing": missing_chapters(db, contract, edition),
    }


def _haystack(title, body):
    # Lazy import keeps the text normalizer owned by the search module and
    # avoids an import cycle at module load.
    from .keyword_search import normalize_text

    return normalize_text(f"{title}\n{body}")


def index_dirty(db, limit, contract=None, edition=None, at=0):
    """Project up to ``limit`` dirty chapter rows in arrival order.

    The per-row ``indexed_digest`` marker is the durable checkpoint: a worker
    that stops after a committed batch simply leaves the remaining rows dirty,
    and the next run continues from them.
    """
    sql = """
        SELECT * FROM contract_chapter
        WHERE indexed_digest IS NULL OR indexed_digest <> content_digest
    """
    args = []
    if contract is not None:
        sql += " AND contract=?"
        args.append(contract)
    if edition is not None:
        if contract is None:
            raise ValueError("edition filter requires a contract")
        sql += " AND edition=?"
        args.append(edition)
    sql += " ORDER BY ingest_seq LIMIT ?"
    args.append(limit)
    rows = db.execute(sql, args).fetchall()
    for row in rows:
        haystack = _haystack(row["title"], row["body"])
        db.execute("""
            INSERT INTO chapter_index(
                contract,edition,chapter,haystack,content_digest,ingest_seq,indexed_at)
            VALUES(?,?,?,?,?,?,?)
            ON CONFLICT(contract,edition,chapter) DO UPDATE SET
                haystack=excluded.haystack,
                content_digest=excluded.content_digest,
                ingest_seq=excluded.ingest_seq,
                indexed_at=excluded.indexed_at
        """, (row["contract"], row["edition"], row["chapter"], haystack,
              row["content_digest"], row["ingest_seq"], at))
        db.execute(
            "UPDATE contract_chapter SET indexed_digest=content_digest "
            "WHERE contract=? AND edition=? AND chapter=?",
            (row["contract"], row["edition"], row["chapter"]),
        )
    return [dict(row) for row in rows]


def dirty_count(db, contract=None, edition=None):
    sql = ("SELECT COUNT(*) FROM contract_chapter "
           "WHERE indexed_digest IS NULL OR indexed_digest <> content_digest")
    args = []
    if contract is not None:
        sql += " AND contract=?"
        args.append(contract)
    if edition is not None:
        sql += " AND edition=?"
        args.append(edition)
    return db.execute(sql, args).fetchone()[0]


def run_index(db, data):
    limit = integer(data.get("limit", 64), "limit", 1, 500)
    at = integer(data.get("at", 0), "at")
    contract = data.get("contract")
    edition = data.get("edition")
    if contract is not None:
        contract = identifier(contract)
    if edition is not None:
        edition = integer(edition, "edition", 1)
    processed_rows = index_dirty(db, limit, contract, edition, at)
    remaining = dirty_count(db, contract, edition)
    return {
        "processed": len(processed_rows),
        "remaining": remaining,
        "limit": limit,
        "checkpoint_seq": processed_rows[-1]["ingest_seq"] if processed_rows else None,
        "indexed": db.execute("SELECT COUNT(*) FROM chapter_index").fetchone()[0],
    }


def index_status(db, data):
    contract = data.get("contract")
    if contract is not None:
        contract = identifier(contract)
    sql = """
        SELECT contract, edition,
               COUNT(*) AS stored,
               SUM(CASE WHEN indexed_digest IS NOT NULL
                         AND indexed_digest = content_digest THEN 1 ELSE 0 END) AS indexed,
               SUM(CASE WHEN indexed_digest IS NULL
                         OR indexed_digest <> content_digest THEN 1 ELSE 0 END) AS pending
        FROM contract_chapter
    """
    args = []
    if contract is not None:
        sql += " WHERE contract=?"
        args.append(contract)
    sql += " GROUP BY contract, edition ORDER BY contract, edition"
    editions = [dict(row) for row in db.execute(sql, args)]
    return {
        "editions": editions,
        "pending_total": sum(row["pending"] for row in editions),
    }


def status(db, data):
    contract = data.get("contract")
    if contract is not None:
        contract = identifier(contract)
    head_sql = "SELECT * FROM contract_head"
    edition_sql = "SELECT * FROM contract_edition"
    args = []
    if contract is not None:
        head_sql += " WHERE contract=?"
        edition_sql += " WHERE contract=?"
        args = [contract]
    head_sql += " ORDER BY contract"
    edition_sql += " ORDER BY contract, edition"
    heads = {row["contract"]: dict(row) for row in db.execute(head_sql, args)}
    contracts = []
    for row in db.execute(edition_sql, args):
        edition = dict(row)
        edition["manifest"] = manifest_chapters(db, row["contract"], row["edition"])
        edition["missing"] = missing_chapters(db, row["contract"], row["edition"])
        index_row = db.execute("""
            SELECT COUNT(*) AS stored,
                   SUM(CASE WHEN indexed_digest IS NOT NULL
                             AND indexed_digest = content_digest THEN 1 ELSE 0 END) AS indexed,
                   SUM(CASE WHEN indexed_digest IS NULL
                             OR indexed_digest <> content_digest THEN 1 ELSE 0 END) AS pending
            FROM contract_chapter WHERE contract=? AND edition=?
        """, (row["contract"], row["edition"])).fetchone()
        edition["index_stored"] = index_row["stored"]
        edition["indexed"] = index_row["indexed"] or 0
        edition["index_pending"] = index_row["pending"] or 0
        head = heads.get(row["contract"])
        bucket = next((c for c in contracts if c["contract"] == row["contract"]), None)
        if bucket is None:
            bucket = {
                "contract": row["contract"],
                "caption": head["caption"] if head else row["caption"],
                "active_edition": head["active_edition"] if head else None,
                "generation": head["generation"] if head else 0,
                "editions": [],
            }
            contracts.append(bucket)
        bucket["editions"].append(edition)
    return {"contracts": contracts}


def activate(db, data):
    contract = identifier(data["contract"])
    edition = integer(data["edition"], "edition", 1)
    at = integer(data.get("at", 0), "at")
    target = get_edition(db, contract, edition)
    if target is None:
        raise ServiceError(404, "edition_missing", "Register this contract edition before activating it")
    head = active_head(db, contract)
    if target["state"] == "active":
        return {
            "contract": contract,
            "edition": edition,
            "caption": target["caption"],
            "switched": False,
            "generation": head["generation"] if head else 0,
            "previous_edition": edition,
            "state": "active",
        }
    if target["state"] == "superseded":
        raise ServiceError(409, "edition_not_activatable", "A superseded edition cannot become active again")
    missing = missing_chapters(db, contract, edition)
    if missing:
        raise ServiceError(409, "chapters_incomplete",
                           f"Edition {edition} is missing registered chapters: {', '.join(missing)}")
    # The cutover must never expose chapters that have not reached the index.
    index_dirty(db, 100_000, contract, edition, at)
    previous = db.execute(
        "SELECT edition FROM contract_edition WHERE contract=? AND state='active'",
        (contract,),
    ).fetchone()
    previous_edition = previous["edition"] if previous else None
    # The head flip and all edition state changes commit in this one transaction,
    # so readers either see the old contract or the complete new edition.
    db.execute(
        "UPDATE contract_edition SET state='superseded' WHERE contract=? AND state='active'",
        (contract,),
    )
    db.execute(
        "UPDATE contract_edition SET state='active', activated_at=? "
        "WHERE contract=? AND edition=?",
        (at, contract, edition),
    )
    db.execute("""
        INSERT INTO contract_head(contract,caption,active_edition,generation,switched_at)
        VALUES(?,?,?,1,?)
        ON CONFLICT(contract) DO UPDATE SET
            caption=excluded.caption,
            active_edition=excluded.active_edition,
            generation=contract_head.generation+1,
            switched_at=excluded.switched_at
    """, (contract, target["caption"], edition, at))
    head = active_head(db, contract)
    return {
        "contract": contract,
        "edition": edition,
        "caption": target["caption"],
        "switched": True,
        "generation": head["generation"],
        "previous_edition": previous_edition,
        "state": "active",
    }


def _chapter_known(db, contract, chapter):
    return db.execute("""
        SELECT 1 FROM contract_chapter_plan WHERE contract=? AND chapter=? LIMIT 1
    """, (contract, chapter)).fetchone() is not None


def withdraw_chapter(db, data):
    contract = identifier(data["contract"])
    chapter = identifier(data["chapter"])
    at = integer(data.get("at", 0), "at")
    reason = reason_text(data.get("reason"))
    if not _chapter_known(db, contract, chapter):
        raise ServiceError(404, "chapter_unknown",
                           "Chapter is not registered for any edition of this contract")
    event = db.execute(
        "INSERT INTO chapter_event(contract,chapter,kind,edition,at,reason) VALUES(?,?, 'withdraw',NULL,?,?)",
        (contract, chapter, at, reason),
    )
    return {
        "contract": contract,
        "chapter": chapter,
        "kind": "withdraw",
        "withdrawn": True,
        "event_seq": event.lastrowid,
        "at": at,
    }


def restore_chapter(db, data):
    contract = identifier(data["contract"])
    chapter = identifier(data["chapter"])
    edition = integer(data["edition"], "edition", 1)
    at = integer(data.get("at", 0), "at")
    reason = reason_text(data.get("reason"))
    edition_row = get_edition(db, contract, edition)
    if edition_row is None:
        raise ServiceError(404, "edition_missing", "Register the restored edition first")
    present = db.execute("""
        SELECT 1 FROM contract_chapter
        WHERE contract=? AND edition=? AND chapter=? LIMIT 1
    """, (contract, edition, chapter)).fetchone()
    if present is None:
        raise ServiceError(404, "chapter_missing_in_edition",
                           "The edition does not contain this chapter; ingest it before restoring")
    latest_withdrawal = db.execute("""
        SELECT MAX(seq) FROM chapter_event
        WHERE contract=? AND chapter=? AND kind='withdraw'
    """, (contract, chapter)).fetchone()[0]
    if latest_withdrawal is None:
        raise ServiceError(409, "restore_without_withdrawal",
                           "A chapter can only be restored after the publisher withdrew it")
    event = db.execute(
        "INSERT INTO chapter_event(contract,chapter,kind,edition,at,reason) "
        "VALUES(?,?, 'restore',?,?,?)",
        (contract, chapter, edition, at, reason),
    )
    return {
        "contract": contract,
        "chapter": chapter,
        "edition": edition,
        "kind": "restore",
        "restored": True,
        "event_seq": event.lastrowid,
        "withdrawal_seq": latest_withdrawal,
        "at": at,
    }
