"""Normal main/sub roles and navigation on the existing SQLite owner."""
from dataclasses import dataclass
import re

from app.s1.model import Conversation, Snapshot, StoreProblem

CONVERSATION_DDL = {
    "normal_conversation_meta": """CREATE TABLE normal_conversation_meta (
        singleton INTEGER PRIMARY KEY,
        format_tag TEXT NOT NULL,
        store_id TEXT NOT NULL,
        schema_version INTEGER NOT NULL
    )""",
    "normal_conversation_roles": """CREATE TABLE normal_conversation_roles (
        conversation_id TEXT PRIMARY KEY COLLATE BINARY REFERENCES conversations(conversation_id),
        character_id TEXT NOT NULL COLLATE BINARY,
        role TEXT NOT NULL CHECK(role IN ('MAIN','SUB','LEGACY')),
        main_id TEXT COLLATE BINARY REFERENCES conversations(conversation_id)
    )""",
    "normal_conversation_main": """CREATE UNIQUE INDEX normal_conversation_main ON normal_conversation_roles(character_id) WHERE role='MAIN'""",
    "normal_conversation_navigation": """CREATE TABLE normal_conversation_navigation (
        character_id TEXT PRIMARY KEY COLLATE BINARY,
        conversation_id TEXT COLLATE BINARY REFERENCES conversations(conversation_id),
        selected INTEGER NOT NULL CHECK(selected IN (0,1))
    )""",
    "normal_conversation_selected": """CREATE UNIQUE INDEX normal_conversation_selected ON normal_conversation_navigation(selected) WHERE selected=1""",
}


@dataclass(frozen=True)
class NormalConversation(Conversation):
    role: str = "LEGACY"
    main_id: str | None = None
    revision: int = 1
    title_revision: int = 1


@dataclass(frozen=True)
class NormalSnapshot(Snapshot):
    character_id: str = ""
    selection_repair_needed: bool = False


@dataclass(frozen=True)
class ConversationResult:
    outcome: str
    snapshot: NormalSnapshot | None = None
    code: str = ""
    operation_id: str | None = None


def extension_ddl(connection, memory_ddl, *, allow_partial_memory=False):
    """Accept old normal stores or the exact complete known extensions."""
    names = {row[0] for row in connection.execute("SELECT name FROM sqlite_schema")}
    result = {}
    memory_names = names & memory_ddl.keys()
    if memory_names and memory_names != set(memory_ddl) and not allow_partial_memory:
        raise StoreProblem("conversation_memory_schema_partial")
    result.update({name: memory_ddl[name] for name in memory_names})
    present = names & CONVERSATION_DDL.keys()
    if present and present != set(CONVERSATION_DDL):
        raise StoreProblem("conversation_schema_partial")
    if present:
        result.update(CONVERSATION_DDL)
    return result


def verify_conversations(connection, store_id):
    actual = dict(connection.execute(
        "SELECT name,sql FROM sqlite_schema WHERE name LIKE 'normal_conversation_%'"))
    if actual != CONVERSATION_DDL:
        raise StoreProblem("conversation_schema_invalid")
    if connection.execute("SELECT * FROM normal_conversation_meta").fetchall() != [
            (1, "puella-normal-conversations", store_id, 1)]:
        raise StoreProblem("conversation_identity_invalid")
    base = {r[0]: (r[1], r[2]) for r in connection.execute(
        "SELECT conversation_id,character_id,state FROM conversations")}
    roles = {r[0]: r[1:] for r in connection.execute(
        "SELECT conversation_id,character_id,role,main_id FROM normal_conversation_roles")}
    if set(base) != set(roles):
        raise StoreProblem("conversation_roles_incomplete")
    mains = {}
    for cid, (character, role, main) in roles.items():
        if (character != base[cid][0] or role not in ("MAIN", "SUB", "LEGACY")
                or (role == "LEGACY" and main is not None)):
            raise StoreProblem("conversation_role_invalid")
        if role == "MAIN":
            if base[cid][1] != "LIVE" or main != cid or character in mains:
                raise StoreProblem("conversation_main_invalid")
            mains[character] = cid
    for cid, (character, role, main) in roles.items():
        if role == "SUB" and (base[cid][1] != "LIVE" or main is None
                or character not in mains or main != mains[character]):
            raise StoreProblem("conversation_parent_invalid")
    selected_count = 0
    for character, conversation, selected in connection.execute(
            "SELECT character_id,conversation_id,selected FROM normal_conversation_navigation"):
        if (type(character) is not str or not 1 <= len(character) <= 128
                or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in character)
                or type(selected) is not int or selected not in (0, 1)
                or (conversation is not None and
                    (conversation not in base or base[conversation] != (character, "LIVE")))):
            raise StoreProblem("conversation_navigation_invalid")
        selected_count += selected
    if selected_count > 1:
        raise StoreProblem("conversation_navigation_invalid")
