"""The single v1 DDL source and strict opened-store verification.

Only the storage thread calls these helpers.  No connection escapes this module.
"""

from __future__ import annotations

from hashlib import sha256
import re
import sqlite3
from time import time_ns


FORMAT_TAG = "puella-partner-conversations"
SCHEMA_VERSION = 1
_HEX32 = "[0-9a-f]{32}"
_HEX64 = "[0-9a-f]{64}"
# The title policy trims Unicode whitespace. Freeze the code points used by
# Python's strip() and express that same set in SQLite's two-argument trim().
_TITLE_TRIM_CODEPOINTS = (9, 10, 11, 12, 13, 28, 29, 30, 31, 32, 133, 160,
                          5760, *range(8192, 8203), 8232, 8233, 8239, 8287, 12288)
_TITLE_TRIM_CHARS = "".join(map(chr, _TITLE_TRIM_CODEPOINTS))
_TITLE_TRIM_SQL = "char(" + ",".join(map(str, _TITLE_TRIM_CODEPOINTS)) + ")"
_CONVERSATION_COLUMNS = ("conversation_id, character_id, title, state, created_at_us, "
                         "updated_at_us, revision, title_revision, next_turn_seq, deleted_at_us, "
                         "last_rename_op_id, delete_op_id")

REASON_CODES = {
    "CANCELLED": ("activation_failed", "activation_revoked", "user_cancelled", "superseded",
                  "conversation_switched", "character_switched", "conversation_deleted"),
    "REJECTED": ("provider_entry_rejected", "worker_allocation_failed", "worker_dispatch_failed",
                 "preparation_failed", "initial_save_failed", "worker_finished_before_entry"),
    "FAILED": ("provider_error", "provider_incomplete", "provider_result_invalid",
               "provider_empty_result", "worker_finished_without_result"),
    "INTERRUPTED": ("app_shutdown", "unclean_exit"),
}


def _reason_sql(state: str) -> str:
    return ", ".join("'" + code + "'" for code in REASON_CODES[state])

# Keep every correctness-sensitive schema object here.  Verification compares the
# actual sqlite_schema SQL to these same statements, never to a second DDL copy.
DDL = {
    "store_meta": """CREATE TABLE store_meta (
        singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
        format_tag TEXT NOT NULL CHECK (format_tag = 'puella-partner-conversations'),
        store_id TEXT NOT NULL UNIQUE COLLATE BINARY CHECK (length(store_id) = 32 AND store_id NOT GLOB '*[^0-9a-f]*'),
        schema_version INTEGER NOT NULL CHECK (schema_version = 1)
    )""",
    "schema_migrations": """CREATE TABLE schema_migrations (
        version INTEGER PRIMARY KEY CHECK (version >= 1),
        applied_at_us INTEGER NOT NULL CHECK (applied_at_us >= 0),
        migration_sha256 TEXT NOT NULL CHECK (length(migration_sha256) = 64 AND migration_sha256 NOT GLOB '*[^0-9a-f]*'),
        maintenance_id TEXT CHECK (maintenance_id IS NULL OR (length(maintenance_id) = 32 AND maintenance_id NOT GLOB '*[^0-9a-f]*'))
    )""",
    "conversations": f"""CREATE TABLE conversations (
        conversation_id TEXT PRIMARY KEY COLLATE BINARY CHECK (length(conversation_id) = 32 AND conversation_id NOT GLOB '*[^0-9a-f]*'),
        character_id TEXT NOT NULL COLLATE BINARY CHECK (length(character_id) > 0),
        title TEXT CHECK (title IS NULL OR (length(trim(title, {_TITLE_TRIM_SQL})) BETWEEN 1 AND 80
            AND instr(title, char(0)) = 0
            AND instr(title, char(8232)) = 0 AND instr(title, char(8233)) = 0
            AND title NOT GLOB ('*[' || char(1) || '-' || char(31) || char(127) || '-' || char(159) || ']*'))),
        state TEXT NOT NULL CHECK (state IN ('LIVE', 'DELETED')),
        created_at_us INTEGER NOT NULL CHECK (created_at_us >= 0),
        updated_at_us INTEGER NOT NULL CHECK (updated_at_us >= created_at_us),
        revision INTEGER NOT NULL CHECK (revision >= 1),
        title_revision INTEGER NOT NULL CHECK (title_revision >= 1),
        next_turn_seq INTEGER NOT NULL CHECK (next_turn_seq >= 1),
        deleted_at_us INTEGER,
        last_rename_op_id TEXT UNIQUE CHECK (last_rename_op_id IS NULL OR (length(last_rename_op_id) = 32 AND last_rename_op_id NOT GLOB '*[^0-9a-f]*')),
        delete_op_id TEXT UNIQUE CHECK (delete_op_id IS NULL OR (length(delete_op_id) = 32 AND delete_op_id NOT GLOB '*[^0-9a-f]*')),
        CHECK ((state = 'LIVE' AND title IS NOT NULL AND deleted_at_us IS NULL AND delete_op_id IS NULL)
            OR (state = 'DELETED' AND title IS NULL AND deleted_at_us IS NOT NULL AND deleted_at_us >= created_at_us AND delete_op_id IS NOT NULL))
    )""",
    "turns": f"""CREATE TABLE turns (
        turn_id TEXT PRIMARY KEY COLLATE BINARY CHECK (length(turn_id) = 32 AND turn_id NOT GLOB '*[^0-9a-f]*'),
        conversation_id TEXT NOT NULL COLLATE BINARY REFERENCES conversations(conversation_id) ON DELETE CASCADE,
        turn_seq INTEGER NOT NULL CHECK (turn_seq >= 1),
        status TEXT NOT NULL CHECK (status IN ('PENDING', 'SUCCEEDED', 'CANCELLED', 'REJECTED', 'FAILED', 'INTERRUPTED')),
        user_text TEXT NOT NULL CHECK (length(user_text) > 0),
        user_utf8_bytes INTEGER NOT NULL CHECK (user_utf8_bytes > 0),
        assistant_text TEXT,
        assistant_utf8_bytes INTEGER,
        accepted_at_us INTEGER NOT NULL CHECK (accepted_at_us >= 0),
        terminal_at_us INTEGER,
        terminal_op_id TEXT UNIQUE CHECK (terminal_op_id IS NULL OR (length(terminal_op_id) = 32 AND terminal_op_id NOT GLOB '*[^0-9a-f]*')),
        reason_code TEXT,
        context_policy_version TEXT NOT NULL CHECK (context_policy_version = 'recent-pairs-v1'),
        persona_sha256 TEXT NOT NULL CHECK (length(persona_sha256) = 64 AND persona_sha256 NOT GLOB '*[^0-9a-f]*'),
        context_sha256 TEXT CHECK (context_sha256 IS NULL OR (length(context_sha256) = 64 AND context_sha256 NOT GLOB '*[^0-9a-f]*')),
        UNIQUE (conversation_id, turn_seq),
        CHECK (((status = 'PENDING' AND assistant_text IS NULL AND assistant_utf8_bytes IS NULL
                    AND terminal_at_us IS NULL AND terminal_op_id IS NULL AND reason_code IS NULL)
            OR (status = 'SUCCEEDED' AND assistant_text IS NOT NULL AND length(assistant_text) > 0
                    AND assistant_utf8_bytes > 0 AND terminal_at_us >= accepted_at_us
                    AND terminal_op_id IS NOT NULL AND reason_code IS NULL)
            OR (status = 'CANCELLED' AND assistant_text IS NULL AND assistant_utf8_bytes IS NULL
                    AND terminal_at_us >= accepted_at_us AND terminal_op_id IS NOT NULL
                    AND reason_code IS NOT NULL AND reason_code IN ({_reason_sql('CANCELLED')}))
            OR (status = 'REJECTED' AND assistant_text IS NULL AND assistant_utf8_bytes IS NULL
                    AND terminal_at_us >= accepted_at_us AND terminal_op_id IS NOT NULL
                    AND reason_code IS NOT NULL AND reason_code IN ({_reason_sql('REJECTED')}))
            OR (status = 'FAILED' AND assistant_text IS NULL AND assistant_utf8_bytes IS NULL
                    AND terminal_at_us >= accepted_at_us AND terminal_op_id IS NOT NULL
                    AND reason_code IS NOT NULL AND reason_code IN ({_reason_sql('FAILED')}))
            OR (status = 'INTERRUPTED' AND assistant_text IS NULL AND assistant_utf8_bytes IS NULL
                    AND terminal_at_us >= accepted_at_us AND terminal_op_id IS NOT NULL
                    AND reason_code IS NOT NULL AND reason_code IN ({_reason_sql('INTERRUPTED')}))) IS TRUE)
    )""",
    "idx_conversations_character_live": "CREATE INDEX idx_conversations_character_live ON conversations(character_id, updated_at_us DESC, conversation_id) WHERE state = 'LIVE'",
    "idx_turns_succeeded_seq": "CREATE INDEX idx_turns_succeeded_seq ON turns(conversation_id, turn_seq DESC) WHERE status = 'SUCCEEDED'",
    "idx_turns_pending": "CREATE INDEX idx_turns_pending ON turns(conversation_id, turn_seq) WHERE status = 'PENDING'",
    "trg_conversation_identity": """CREATE TRIGGER trg_conversation_identity BEFORE UPDATE ON conversations
        WHEN NEW.conversation_id != OLD.conversation_id OR NEW.character_id != OLD.character_id
            OR NEW.created_at_us != OLD.created_at_us OR (OLD.state = 'DELETED' AND NEW.state != 'DELETED')
        BEGIN SELECT RAISE(ABORT, 'conversation identity/tombstone immutable'); END""",
    "trg_conversation_delete_body": """CREATE TRIGGER trg_conversation_delete_body BEFORE UPDATE ON conversations
        WHEN NEW.state = 'DELETED' AND EXISTS
            (SELECT 1 FROM turns WHERE conversation_id = NEW.conversation_id)
        BEGIN SELECT RAISE(ABORT, 'delete must remove turns first'); END""",
    "trg_turn_tombstone_insert": """CREATE TRIGGER trg_turn_tombstone_insert BEFORE INSERT ON turns
        WHEN (SELECT state FROM conversations WHERE conversation_id = NEW.conversation_id) != 'LIVE'
        BEGIN SELECT RAISE(ABORT, 'tombstoned conversation'); END""",
    "trg_turn_tombstone_update": """CREATE TRIGGER trg_turn_tombstone_update BEFORE UPDATE ON turns
        WHEN (SELECT state FROM conversations WHERE conversation_id = NEW.conversation_id) != 'LIVE'
        BEGIN SELECT RAISE(ABORT, 'tombstoned conversation'); END""",
    "trg_turn_identity": """CREATE TRIGGER trg_turn_identity BEFORE UPDATE ON turns
        WHEN NEW.turn_id != OLD.turn_id OR NEW.conversation_id != OLD.conversation_id
            OR NEW.turn_seq != OLD.turn_seq OR NEW.user_text != OLD.user_text
            OR NEW.user_utf8_bytes != OLD.user_utf8_bytes OR NEW.accepted_at_us != OLD.accepted_at_us
            OR OLD.status != 'PENDING'
        BEGIN SELECT RAISE(ABORT, 'turn identity/terminal immutable'); END""",
}

MIGRATION_SHA256 = sha256("\n".join(DDL.values()).encode("utf-8")).hexdigest()


class StoreVerificationError(RuntimeError):
    """The opened store cannot be admitted as trustworthy v1."""

    def __init__(self, message, failure=None):
        from app.models.recovery import StartupFailure
        self.failure = failure or StartupFailure.SCHEMA
        super().__init__(message)


def _require(condition: bool, message: str, failure=None) -> None:
    if not condition:
        raise StoreVerificationError(message, failure)


def _valid_title(title: object) -> bool:
    return (type(title) is str and 1 <= len(title.strip(_TITLE_TRIM_CHARS)) <= 80
            and all(not (ord(char) < 32 or 127 <= ord(char) <= 159 or char in "\u2028\u2029")
                    for char in title))


def validate_succeeded_turn(row: tuple[object, ...], conversation_id: str,
                            before_turn_seq: int) -> None:
    """Validate every persisted success field before creating a history value."""
    (tid, cid, seq, state, user, user_bytes, assistant, assistant_bytes,
     accepted, terminal, op, reason, policy, persona, context) = row
    _require(type(tid) is str and bool(re.fullmatch(_HEX32, tid))
             and cid == conversation_id and bool(re.fullmatch(_HEX32, cid)), "history identity")
    _require(type(seq) is int and 1 <= seq < before_turn_seq and state == "SUCCEEDED",
             "history sequence/state")
    _require(type(user) is str and bool(user) and type(user_bytes) is int
             and user_bytes > 0 and len(user.encode("utf-8")) == user_bytes, "history user")
    _require(type(assistant) is str and bool(assistant) and type(assistant_bytes) is int
             and assistant_bytes > 0 and len(assistant.encode("utf-8")) == assistant_bytes,
             "history assistant")
    _require(type(accepted) is int and accepted >= 0 and type(terminal) is int
             and terminal >= accepted and type(op) is str and bool(re.fullmatch(_HEX32, op))
             and reason is None, "history terminal")
    _require(policy == "recent-pairs-v1" and type(persona) is str
             and bool(re.fullmatch(_HEX64, persona)) and
             (context is None or (type(context) is str and bool(re.fullmatch(_HEX64, context)))),
             "history context")


def configure(connection: sqlite3.Connection) -> None:
    for key, value in (("journal_mode", "DELETE"), ("synchronous", "EXTRA"),
                       ("foreign_keys", "ON"), ("busy_timeout", "1000"),
                       ("secure_delete", "ON")):
        connection.execute(f"PRAGMA {key}={value}")
    effective = {key: connection.execute(f"PRAGMA {key}").fetchone()[0]
                 for key in ("journal_mode", "synchronous", "foreign_keys", "busy_timeout", "secure_delete")}
    _require(str(effective["journal_mode"]).lower() == "delete", "journal mode")
    _require(effective["synchronous"] == 3, "synchronous")
    _require(effective["foreign_keys"] == 1, "foreign keys")
    _require(effective["busy_timeout"] == 1000, "busy timeout")
    _require(effective["secure_delete"] == 1, "secure delete")


def bootstrap(connection: sqlite3.Connection, store_id: str) -> None:
    connection.execute("BEGIN IMMEDIATE")
    try:
        for statement in DDL.values():
            connection.execute(statement)
        connection.execute("INSERT INTO store_meta VALUES (1, ?, ?, 1)", (FORMAT_TAG, store_id))
        connection.execute("INSERT INTO schema_migrations VALUES (1, ?, ?, NULL)",
                           (time_ns() // 1000, MIGRATION_SHA256))
        connection.execute("PRAGMA user_version=1")
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def verify(connection: sqlite3.Connection, expected_store_id: str, *, read_only: bool = False) -> None:
    from app.models.recovery import StartupFailure
    if read_only:
        # No journal-mode assignment: a read-only inspection must never ask
        # SQLite to convert or recover persistent sidecars.
        connection.execute("PRAGMA query_only=ON")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=1000")
        _require(connection.execute("PRAGMA journal_mode").fetchone() == ("delete",), "journal mode")
        _require(connection.execute("PRAGMA foreign_keys").fetchone() == (1,), "foreign keys")
    else:
        configure(connection)
    _require(connection.execute("PRAGMA user_version").fetchone()[0] == 1, "user version", StartupFailure.VERSION)
    actual = {row[0]: row[1] for row in connection.execute(
        "SELECT name, sql FROM sqlite_schema WHERE type IN ('table','index','trigger','view') AND name NOT LIKE 'sqlite_autoindex_%'"
    )}
    _require(actual == DDL, "schema drift")
    meta = connection.execute("SELECT singleton, format_tag, store_id, schema_version FROM store_meta").fetchall()
    _require(meta == [(1, FORMAT_TAG, expected_store_id, 1)], "store identity")
    migration = connection.execute("SELECT version, applied_at_us, migration_sha256, maintenance_id FROM schema_migrations").fetchall()
    _require(len(migration) == 1 and migration[0][0] == 1 and migration[0][1] >= 0
             and migration[0][2] == MIGRATION_SHA256 and migration[0][3] is None, "migration metadata")
    _require(connection.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "integrity", StartupFailure.CORRUPT)
    _require(not connection.execute("PRAGMA foreign_key_check").fetchall(), "foreign keys")
    _verify_domain(connection)


def _verify_domain(connection: sqlite3.Connection) -> None:
    for row in connection.execute(f"SELECT {_CONVERSATION_COLUMNS} FROM conversations"):
        _validate_conversation(connection, row)
    for row in connection.execute("SELECT turn_id, conversation_id, turn_seq, status, user_text, user_utf8_bytes, assistant_text, assistant_utf8_bytes, accepted_at_us, terminal_at_us, terminal_op_id, reason_code, context_policy_version, persona_sha256, context_sha256 FROM turns"):
        validate_turn(row)


def validate_turn(row: tuple[object, ...]) -> None:
    """Canonical domain validation shared by startup and product history reads."""
    tid, cid, seq, state, user, user_bytes, assistant, assistant_bytes, accepted, terminal, op, reason, policy, persona, context = row
    _require(bool(re.fullmatch(_HEX32, tid)) and bool(re.fullmatch(_HEX32, cid)), "turn identity")
    _require(type(seq) is int and seq >= 1 and type(user) is str and bool(user)
             and len(user.encode("utf-8")) == user_bytes, "turn user/seq")
    _require(bool(re.fullmatch(_HEX64, persona)) and (context is None or bool(re.fullmatch(_HEX64, context))), "turn digest")
    _require(policy == "recent-pairs-v1", "context policy")
    if state == "SUCCEEDED":
        _require(type(assistant) is str and bool(assistant)
                 and len(assistant.encode("utf-8")) == assistant_bytes and reason is None,
                 "successful turn body")
    else:
        _require(assistant is None and assistant_bytes is None, "non-success assistant")
    _require((state in ("PENDING", "SUCCEEDED") and reason is None)
             or (state in REASON_CODES and reason in REASON_CODES[state]), "turn reason")
    _require(type(accepted) is int and accepted >= 0, "turn accepted time")
    _require((state == "PENDING" and terminal is None and op is None and reason is None)
             or (state != "PENDING" and type(terminal) is int and terminal >= accepted
                 and bool(re.fullmatch(_HEX32, op or "")) and (reason is None if state == "SUCCEEDED" else reason is not None)),
             "turn terminal")


def _validate_conversation(connection: sqlite3.Connection, row: tuple[object, ...]) -> str:
    """Check the canonical parent domain within the caller's read snapshot."""
    cid, character, title, state, created, updated, revision, title_revision, next_seq, deleted, rename_op, delete_op = row
    _require(type(cid) is str and bool(re.fullmatch(_HEX32, cid))
             and type(character) is str and bool(character), "conversation identity")
    _require(type(created) is int and created >= 0 and type(updated) is int and updated >= created,
             "conversation time")
    _require(all(type(n) is int and n >= 1 for n in (revision, title_revision, next_seq)),
             "conversation revision/seq")
    _require(rename_op is None or (type(rename_op) is str and bool(re.fullmatch(_HEX32, rename_op))),
             "rename operation identity")
    _require((state == "LIVE" and _valid_title(title) and deleted is None and delete_op is None)
             or (state == "DELETED" and title is None and type(deleted) is int
                 and deleted >= created and type(delete_op) is str
                 and bool(re.fullmatch(_HEX32, delete_op))), "conversation state")
    if state == "DELETED":
        _require(connection.execute("SELECT 1 FROM turns WHERE conversation_id=? LIMIT 1", (cid,)).fetchone() is None,
                 "deleted conversation retains turn body")
    maximum = connection.execute("SELECT max(turn_seq) FROM turns WHERE conversation_id=?", (cid,)).fetchone()[0]
    _require(maximum is None or (type(maximum) is int and next_seq > maximum), "next sequence")
    return state
