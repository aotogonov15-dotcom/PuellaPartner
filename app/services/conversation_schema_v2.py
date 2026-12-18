"""Fixed schema 2 and the sole 1→2 program. v1 remains an independent verifier."""
from hashlib import sha256
import re
from time import time_ns

from app.services import conversation_schema as v1

FORMAT_TAG = v1.FORMAT_TAG
SCHEMA_VERSION = 2
StoreVerificationError = v1.StoreVerificationError
configure = v1.configure
_require = v1._require
_CONVERSATION_COLUMNS = v1._CONVERSATION_COLUMNS
_validate_conversation = v1._validate_conversation
_valid_title = v1._valid_title
_TITLE_TRIM_CHARS = v1._TITLE_TRIM_CHARS
REASON_CODES = v1.REASON_CODES

DDL = dict(v1.DDL)
DDL["store_meta"] = v1.DDL["store_meta"].replace("schema_version = 1", "schema_version = 2")
DDL["turns"] = v1.DDL["turns"].replace(
    "context_policy_version = 'recent-pairs-v1'",
    "context_policy_version IN ('recent-pairs-v1', 'recent-pairs-v2')")

# Rebuild only tables with changed CHECKs, without recreating any logical row.
# All dependent triggers/indexes are declared here and recreated verbatim.
_DEPENDENT = tuple(k for k in DDL if k.startswith(("trg_", "idx_turns_")))
_TURN_NAMES = ("turn_id, conversation_id, turn_seq, status, user_text, user_utf8_bytes, "
               "assistant_text, assistant_utf8_bytes, accepted_at_us, terminal_at_us, "
               "terminal_op_id, reason_code, context_policy_version, persona_sha256, context_sha256")
MIGRATION_SQL = (
    *(f"DROP {'TRIGGER' if k.startswith('trg_') else 'INDEX'} {k}" for k in _DEPENDENT),
    "ALTER TABLE turns RENAME TO source_turns",
    DDL["turns"],
    f"INSERT INTO turns (rowid, {_TURN_NAMES}) SELECT rowid, {_TURN_NAMES} FROM source_turns",
    "DROP TABLE source_turns",
    "ALTER TABLE store_meta RENAME TO source_store_meta",
    DDL["store_meta"],
    "INSERT INTO store_meta SELECT singleton, format_tag, store_id, 2 FROM source_store_meta",
    "DROP TABLE source_store_meta",
    *(DDL[k] for k in _DEPENDENT),
    "PRAGMA user_version=2",
)
MIGRATION_SHA256 = sha256("\n".join(MIGRATION_SQL).encode("utf-8")).hexdigest()
PROGRAM = "puella-schema-1-to-2-r1"


def _legacy_row(row):
    _require(row[12] in ("recent-pairs-v1", "recent-pairs-v2"), "context policy")
    return (*row[:12], "recent-pairs-v1", *row[13:])


def validate_turn(row):
    v1.validate_turn(_legacy_row(row))


def validate_succeeded_turn(row, conversation_id, before_turn_seq):
    v1.validate_succeeded_turn(_legacy_row(row), conversation_id, before_turn_seq)


def bootstrap(connection, store_id):
    connection.execute("BEGIN IMMEDIATE")
    try:
        for statement in DDL.values():
            connection.execute(statement)
        connection.execute("INSERT INTO store_meta VALUES (1, ?, ?, 2)", (FORMAT_TAG, store_id))
        now = time_ns() // 1000
        connection.execute("INSERT INTO schema_migrations VALUES (1, ?, ?, NULL)", (now, v1.MIGRATION_SHA256))
        connection.execute("INSERT INTO schema_migrations VALUES (2, ?, ?, NULL)", (now, MIGRATION_SHA256))
        connection.execute("PRAGMA user_version=2")
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def verify(connection, expected_store_id, *, read_only=False, additional_ddl=None):
    from app.models.recovery import StartupFailure
    if read_only:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=1000")
        _require(connection.execute("PRAGMA journal_mode").fetchone() == ("delete",), "journal mode")
    else:
        configure(connection)
    _require(connection.execute("PRAGMA user_version").fetchone() == (2,), "user version", StartupFailure.VERSION)
    actual = dict(connection.execute("SELECT name, sql FROM sqlite_schema WHERE type IN ('table','index','trigger','view') AND name NOT LIKE 'sqlite_autoindex_%'"))
    extension = {} if additional_ddl is None else additional_ddl
    _require(type(extension) is dict and not (DDL.keys() & extension.keys())
             and all(type(name) is str and type(sql) is str for name, sql in extension.items()),
             "invalid schema extension")
    _require(actual == {**DDL, **extension}, "schema drift")
    _require(connection.execute("SELECT * FROM store_meta").fetchall() == [(1, FORMAT_TAG, expected_store_id, 2)], "store identity")
    rows = connection.execute("SELECT * FROM schema_migrations ORDER BY version").fetchall()
    _require(len(rows) == 2 and rows[0][0] == 1 and type(rows[0][1]) is int and rows[0][1] >= 0
             and rows[0][2] == v1.MIGRATION_SHA256 and rows[0][3] is None
             and rows[1][0] == 2 and type(rows[1][1]) is int and rows[1][1] >= 0
             and rows[1][2] == MIGRATION_SHA256
             and (rows[1][3] is None or type(rows[1][3]) is str and re.fullmatch("[0-9a-f]{32}", rows[1][3])), "migration metadata")
    _require(connection.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "integrity", StartupFailure.CORRUPT)
    _require(not connection.execute("PRAGMA foreign_key_check").fetchall(), "foreign keys")
    for row in connection.execute(f"SELECT {_CONVERSATION_COLUMNS} FROM conversations"):
        _validate_conversation(connection, row)
    for row in connection.execute("SELECT * FROM turns"):
        validate_turn(row)


def verify_known(connection, store_id, *, read_only=False):
    """Read compatibility does not grant v1 ordinary write authority."""
    from app.models.recovery import StartupFailure
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    _require(version in (1, 2), "unsupported schema version", StartupFailure.VERSION)
    (v1.verify if version == 1 else verify)(connection, store_id, read_only=read_only)
    return version
