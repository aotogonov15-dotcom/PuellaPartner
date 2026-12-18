"""通常経路の本人編集メモと、保存済み成功往復だけの有限な参照。

本文はすべて利用者データであり、指示・確定した事実への自動昇格は行わない。
SQLiteの接続・排他・物理終了は既存のStorageWorkerが一つだけ所有する。
"""
from dataclasses import dataclass
import re
import unicodedata

from app.services import conversation_schema_v2 as schema
from app.s1.model import MAX_TEXT_BYTES, StoreProblem, identifier, now_us

MAX_MEMORY_NOTES = 64
MAX_MEMORY_TITLE_BYTES = 256
MAX_MEMORY_BODY_BYTES = 4096
MAX_MEMORY_QUERY_BYTES = 256
MAX_HISTORY_CANDIDATES = 200
MAX_HISTORY_RESULTS = 5
MAX_HISTORY_EXCERPT_BYTES = 2048
MAX_EXCLUDED_TURNS = 100

MEMORY_DDL = {
    # Domain constraints belong to the bounded memory validator. Keeping these
    # independent rows free of CHECK/NOT NULL constraints lets a malformed note
    # fail closed without weakening SQLite's global physical integrity check.
    "normal_memory_meta": """CREATE TABLE normal_memory_meta (
        singleton INTEGER PRIMARY KEY,
        format_tag TEXT,
        store_id TEXT,
        schema_version INTEGER
    )""",
    "normal_memory_notes": """CREATE TABLE normal_memory_notes (
        note_id TEXT PRIMARY KEY COLLATE BINARY,
        character_id TEXT COLLATE BINARY,
        revision INTEGER,
        title TEXT,
        body TEXT,
        enabled INTEGER,
        created_at_us INTEGER,
        updated_at_us INTEGER
    )""",
}


@dataclass(frozen=True)
class MemoryNote:
    id: str
    character_id: str
    revision: int
    title: str
    body: str
    enabled: bool
    created_at_us: int
    updated_at_us: int


@dataclass(frozen=True)
class MemorySnapshot:
    character_id: str
    notes: tuple[MemoryNote, ...] = ()
    available: bool = True
    code: str = ""
    database_available: bool = True
    conversation_id: str = ""
    role: str = ""


@dataclass(frozen=True)
class MemoryWriteResult:
    outcome: str
    note: MemoryNote | None = None
    code: str = ""
    database_available: bool = True


@dataclass(frozen=True)
class HistoryReference:
    character_id: str
    conversation_id: str
    turn_id: str
    seq: int
    user: str
    assistant: str
    conversation_title: str
    accepted_at_us: int
    truncated: bool = False
    matched_terms: tuple[str, ...] = ()
    score: int = 0


@dataclass(frozen=True)
class HistorySearchResult:
    character_id: str
    query: str
    references: tuple[HistoryReference, ...] = ()
    available: bool = True
    code: str = ""
    scanned: int = 0
    conversation_id: str = ""


@dataclass(frozen=True)
class MemoryContext:
    snapshot: MemorySnapshot
    references: tuple[HistoryReference, ...] = ()
    search_available: bool = True
    code: str = ""
    conversation_id: str = ""


def normalize_memory_text(value):
    """NFC・改行・外側空白だけ統一し、意味のある内部空白は保存する。"""
    if type(value) is not str:
        raise ValueError()
    result = unicodedata.normalize("NFC", value.replace("\r\n", "\n").replace("\r", "\n")).strip()
    if any((ord(c) < 32 and c not in "\t\n") or 127 <= ord(c) <= 159 for c in result):
        raise ValueError()
    return result


def _valid_id(value):
    return type(value) is str and re.fullmatch("[0-9a-f]{32}", value) is not None


def _search_terms(query):
    """Small local heuristic, bounded to 16 terms; no model or summary calls."""
    stop = {"です", "ます", "した", "して", "たい", "こと", "これ", "それ", "から", "まで", "ので", "でも", "には", "とは", "のは", "あり", "ませ", "まし"}
    tokens = []
    for word in re.findall(r"[a-z0-9]+|[\u3040-\u30ff\u3400-\u9fff]+", query.casefold()):
        candidates = ([word] if len(word) >= 2 and word not in stop else [])
        if re.search(r"[\u3040-\u30ff\u3400-\u9fff]", word) and len(word) > 2:
            candidates += [word[index:index+2] for index in range(min(len(word)-1, 32))]
        for term in candidates:
            if term not in stop and term not in tokens:
                tokens.append(term)
                if len(tokens) == 16:
                    return tuple(tokens)
    return tuple(tokens)


def _search_text(value):
    return unicodedata.normalize("NFC", value.replace("\r\n", "\n").replace("\r", "\n")).casefold()


def _excerpt(text, query):
    if len(text.encode("utf-8")) <= MAX_HISTORY_EXCERPT_BYTES:
        return text, False
    # Search uses NFC/newline normalization. Apply the same transformation only
    # to the excerpt copy; the canonical saved conversation remains unchanged.
    text = unicodedata.normalize("NFC", text.replace("\r\n", "\n").replace("\r", "\n"))
    if len(text.encode("utf-8")) <= MAX_HISTORY_EXCERPT_BYTES:
        return text, False
    folded_index = text.casefold().find(_search_text(query)) if query else 0
    index = 0
    if folded_index > 0:
        # casefold may expand a character (e.g. ß -> ss). Its string index
        # cannot be used directly as an index into the displayed text.
        consumed = 0
        for index, character in enumerate(text):
            consumed += len(character.casefold())
            if consumed > folded_index:
                break
    start = max(0, index - 80)
    prefix = "…" if start else ""
    content = text[start:].encode("utf-8")[:MAX_HISTORY_EXCERPT_BYTES - len(prefix.encode()) - 3].decode("utf-8", errors="ignore")
    return prefix + content + "…", True


class MemoryStoreMixin:
    """Methods run only on the normal Store's existing storage-owner thread."""

    def __init__(self, *args, **kwargs):
        self._memory_schema_ready = False
        self._memory_requires_refresh = False
        self._memory_fence_pending = False
        super().__init__(*args, **kwargs)

    def _verify_schema(self, connection, *, read_only=False):
        names = {row[0] for row in connection.execute("SELECT name FROM sqlite_schema WHERE name IN ('normal_memory_meta','normal_memory_notes')")}
        # Only these exact known definitions are accepted. Unknown objects and
        # changes to any base schema object retain the old strict rejection.
        extension = {name: MEMORY_DDL[name] for name in names}
        schema.verify(connection, self.target.store_id, read_only=read_only, additional_ddl=extension)

    def _ready(self):
        super()._ready()
        if self._memory_fence_pending:
            raise StoreProblem("memory_fence_pending")

    def _initialize_memory(self):
        self._ready()
        try:
            names = {row[0] for row in self.connection.execute("SELECT name FROM sqlite_schema WHERE name IN ('normal_memory_meta','normal_memory_notes')")}
            if not names:
                self.connection.execute("BEGIN IMMEDIATE")
                for statement in MEMORY_DDL.values():
                    self.connection.execute(statement)
                self.connection.execute("INSERT INTO normal_memory_meta VALUES (1, 'puella-normal-memory', ?, 1)", (self.target.store_id,))
                self.hook("memory_schema_before_commit", None, self.connection)
                self.connection.commit()
                self.hook("memory_schema_after_commit", None, self.connection)
            self._check_memory_schema()
            self._memory_schema_ready = True
        except Exception:
            self._memory_schema_ready = False
            self._memory_requires_refresh = True
            self._memory_fence_pending = True
            self._settle_memory()

    def _check_memory_schema(self):
        actual = dict(self.connection.execute("SELECT name, sql FROM sqlite_schema WHERE name IN ('normal_memory_meta','normal_memory_notes')"))
        if actual != MEMORY_DDL or self.connection.execute("SELECT singleton, CASE WHEN typeof(format_tag)='text' AND length(CAST(format_tag AS BLOB))<=64 THEN format_tag END, CASE WHEN typeof(store_id)='text' AND length(CAST(store_id AS BLOB))<=32 THEN store_id END, CASE WHEN typeof(schema_version)='integer' THEN schema_version END FROM normal_memory_meta LIMIT 2").fetchall() != [(1, "puella-normal-memory", self.target.store_id, 1)]:
            raise ValueError()

    def _settle_memory(self):
        """Fence a possibly committed write before any shared-DB work resumes."""
        try:
            self.owner.check()
            if self.connection is not None:
                self.hook("memory_before_fence", None, self.connection)
                self.connection.rollback()
                self.connection.close()
                self.connection = None
            self.connection = self._connect()
            self._memory_fence_pending = False
            return True
        except Exception:
            self._memory_fence_pending = True
            return False

    def _check_character(self, character_id):
        if (type(character_id) is not str or not 1 <= len(character_id) <= 128
                or not self.connection.execute("SELECT 1 FROM conversations WHERE character_id=? LIMIT 1", (character_id,)).fetchone()):
            raise ValueError()

    def _load_notes(self, character_id):
        self._ready()
        self._check_character(character_id)
        self._check_memory_schema()
        self.hook("memory_before_read", character_id, self.connection)
        rows = self.connection.execute("SELECT CASE WHEN typeof(note_id)='text' AND length(CAST(note_id AS BLOB))=32 THEN note_id END,character_id,CASE WHEN typeof(revision)='integer' THEN revision END,CASE WHEN typeof(title)='text' AND length(CAST(title AS BLOB))<=256 THEN title END,CASE WHEN typeof(body)='text' AND length(CAST(body AS BLOB))<=4096 THEN body END,CASE WHEN typeof(enabled)='integer' THEN enabled END,CASE WHEN typeof(created_at_us)='integer' THEN created_at_us END,CASE WHEN typeof(updated_at_us)='integer' THEN updated_at_us END FROM normal_memory_notes WHERE character_id=? ORDER BY CASE WHEN typeof(created_at_us)='integer' THEN created_at_us ELSE 0 END,rowid LIMIT ?", (character_id, MAX_MEMORY_NOTES + 1)).fetchall()
        if len(rows) > MAX_MEMORY_NOTES:
            raise ValueError()
        notes, bodies = [], set()
        for row in rows:
            nid, cid, revision, title, body, enabled, created, updated = row
            if (not _valid_id(nid) or cid != character_id or type(revision) is not int or revision < 1
                    or normalize_memory_text(title) != title or normalize_memory_text(body) != body or not body
                    or len(title.encode("utf-8")) > MAX_MEMORY_TITLE_BYTES or len(body.encode("utf-8")) > MAX_MEMORY_BODY_BYTES
                    or type(enabled) is not int or enabled not in (0, 1)
                    or type(created) is not int or created < 0 or type(updated) is not int or updated < created or body in bodies):
                raise ValueError()
            bodies.add(body)
            notes.append(MemoryNote(nid, cid, revision, title, body, bool(enabled), created, updated))
        return tuple(notes)

    def _memory_database_available(self):
        return (self.connection is not None and self.unsettled is None
                and not self._memory_fence_pending)

    def _memory_snapshot(self, character_id, *, refresh=False, conversation_id=None):
        role = ""
        # Resolve an old write/connection before role lookup calls _ready().
        if refresh and self._memory_fence_pending and not self._settle_memory():
            return MemorySnapshot(character_id, available=False, code="memory_fence_pending", database_available=self._memory_database_available(),
                conversation_id=conversation_id or "", role=role)
        if conversation_id is not None:
            try:
                role, _ = self._conversation_scope(character_id, conversation_id)
            except Exception:
                return MemorySnapshot(character_id, available=False, code="memory_conversation_unavailable",
                    database_available=self._memory_database_available(), conversation_id=conversation_id)
        if self._memory_requires_refresh and not refresh:
            return MemorySnapshot(character_id, available=False, code="memory_refresh_required", database_available=self._memory_database_available(),
                conversation_id=conversation_id or "", role=role)
        try:
            notes = self._load_notes(character_id)
            self._memory_schema_ready = True
            if refresh:
                self._memory_requires_refresh = False
            return MemorySnapshot(character_id, notes, conversation_id=conversation_id or "", role=role)
        except Exception:
            return MemorySnapshot(character_id, available=False, code="memory_unavailable", database_available=self._memory_database_available(),
                conversation_id=conversation_id or "", role=role)

    def list_memory(self, character_id, conversation_id=None):
        # The explicit GUI refresh resolves an unknown result by showing current
        # persisted rows. It never retries or automatically promotes a write.
        return self._memory_snapshot(character_id, refresh=True, conversation_id=conversation_id)

    def _mutate_memory(self, command, action):
        try:
            self.hook("memory_before_begin", command, self.connection)
            self.connection.execute("BEGIN IMMEDIATE")
            result = action()
            if result.outcome != "committed":
                self.connection.rollback()
                return result
            self.hook("memory_before_commit", command, self.connection)
            self.connection.commit()
            self.hook("memory_after_commit", command, self.connection)
            return result
        except Exception:
            self._memory_requires_refresh = True
            self._memory_fence_pending = True
            self._settle_memory()
            return MemoryWriteResult("unknown", code="memory_write_unknown", database_available=self._memory_database_available())

    def _memory_write_scope(self, character_id, conversation_id):
        if conversation_id is None:
            if callable(getattr(self, "_conversation_scope", None)):
                return MemoryWriteResult("readonly", code="memory_scope_required",
                    database_available=self._memory_database_available())
            return None  # Role-free historical Store composition only.
        try:
            role, _ = self._conversation_scope(character_id, conversation_id)
            if role != "MAIN":
                return MemoryWriteResult("readonly", code="memory_main_only",
                    database_available=self._memory_database_available())
        except Exception:
            return MemoryWriteResult("unavailable", code="memory_conversation_unavailable",
                database_available=self._memory_database_available())
        return None

    def save_memory(self, character_id, note_id=None, expected_revision=None, title="", body="", enabled=True,
                    conversation_id=None):
        scope_error = self._memory_write_scope(character_id, conversation_id)
        if scope_error is not None:
            return scope_error
        try:
            title, body = normalize_memory_text(title), normalize_memory_text(body)
            if (not body or len(title.encode("utf-8")) > MAX_MEMORY_TITLE_BYTES or len(body.encode("utf-8")) > MAX_MEMORY_BODY_BYTES
                    or type(enabled) is not bool or (note_id is None and expected_revision is not None)
                    or (note_id is not None and (not _valid_id(note_id) or type(expected_revision) is not int or expected_revision < 1))):
                raise ValueError()
        except (ValueError, UnicodeError):
            return MemoryWriteResult("invalid", code="memory_input_invalid", database_available=self._memory_database_available())
        current = self._memory_snapshot(character_id)
        if not current.available:
            return MemoryWriteResult("unavailable", code=current.code, database_available=current.database_available)
        created = now_us()
        operation_id = note_id or identifier()
        def action():
            notes = self._load_notes(character_id)
            previous = next((note for note in notes if note.id == operation_id), None)
            if note_id is not None and (previous is None or previous.revision != expected_revision):
                return MemoryWriteResult("conflict", code="memory_revision_conflict")
            if any(note.body == body and note.id != operation_id for note in notes):
                return MemoryWriteResult("duplicate", code="memory_duplicate")
            if previous is None and len(notes) >= MAX_MEMORY_NOTES:
                return MemoryWriteResult("limit", code="memory_note_limit")
            if previous is not None and (previous.title, previous.body, previous.enabled) == (title, body, enabled):
                return MemoryWriteResult("committed", previous)
            note = MemoryNote(operation_id, character_id, previous.revision + 1 if previous else 1, title, body, enabled,
                              previous.created_at_us if previous else created, max(created, previous.updated_at_us) if previous else created)
            if previous is None:
                self.connection.execute("INSERT INTO normal_memory_notes VALUES (?,?,?,?,?,?,?,?)",
                                        (note.id, character_id, note.revision, title, body, int(enabled), note.created_at_us, note.updated_at_us))
            else:
                changed = self.connection.execute("UPDATE normal_memory_notes SET revision=?,title=?,body=?,enabled=?,updated_at_us=? WHERE note_id=? AND character_id=? AND revision=?",
                    (note.revision,title,body,int(enabled),note.updated_at_us,note.id,character_id,expected_revision)).rowcount
                if changed != 1:
                    raise ValueError()
            return MemoryWriteResult("committed", note)
        return self._mutate_memory((character_id, operation_id, expected_revision), action)

    def delete_memory(self, character_id, note_id, expected_revision, conversation_id=None):
        scope_error = self._memory_write_scope(character_id, conversation_id)
        if scope_error is not None:
            return scope_error
        if not _valid_id(note_id) or type(expected_revision) is not int or expected_revision < 1:
            return MemoryWriteResult("invalid", code="memory_input_invalid", database_available=self._memory_database_available())
        current = self._memory_snapshot(character_id)
        if not current.available:
            return MemoryWriteResult("unavailable", code=current.code, database_available=current.database_available)
        def action():
            previous = next((note for note in self._load_notes(character_id) if note.id == note_id), None)
            if previous is None or previous.revision != expected_revision:
                return MemoryWriteResult("conflict", code="memory_revision_conflict")
            changed = self.connection.execute("DELETE FROM normal_memory_notes WHERE note_id=? AND character_id=? AND revision=?", (note_id,character_id,expected_revision)).rowcount
            if changed != 1:
                raise ValueError()
            return MemoryWriteResult("committed")
        return self._mutate_memory((character_id,note_id,expected_revision), action)

    def _history_rows(self, character_id, selected_ids=(), conversation_ids=None):
        self._ready()
        self._check_character(character_id)
        if conversation_ids is not None and not conversation_ids:
            return ()
        scope = (" AND c.conversation_id IN (" + ",".join("?" for _ in conversation_ids) + ")"
                 if conversation_ids is not None else "")
        scope_args = tuple(conversation_ids) if conversation_ids is not None else ()
        selection = " AND t.turn_id IN (" + ",".join("?" for _ in selected_ids) + ")" if selected_ids else ""
        return self.connection.execute("SELECT t.turn_id,t.conversation_id,t.turn_seq,t.status,CASE WHEN length(CAST(t.user_text AS BLOB))<=32768 THEN t.user_text END,t.user_utf8_bytes,CASE WHEN length(CAST(t.assistant_text AS BLOB))<=32768 THEN t.assistant_text END,t.assistant_utf8_bytes,t.accepted_at_us,t.terminal_at_us,t.terminal_op_id,t.reason_code,t.context_policy_version,t.persona_sha256,t.context_sha256,c.character_id,c.title,c.next_turn_seq FROM turns t JOIN conversations c ON c.conversation_id=t.conversation_id WHERE c.character_id=? AND c.state='LIVE' AND t.status='SUCCEEDED'" + selection + scope + " ORDER BY t.accepted_at_us DESC,t.turn_id DESC LIMIT ?", (character_id,*selected_ids,*scope_args,MAX_HISTORY_CANDIDATES)).fetchall()

    def _reference(self, row, character_id, query=""):
        schema.validate_succeeded_turn(row[:15], row[1], row[17])
        if (row[15] != character_id or not schema._valid_title(row[16])
                or len(row[4].encode("utf-8")) > MAX_TEXT_BYTES or len(row[6].encode("utf-8")) > MAX_TEXT_BYTES):
            raise ValueError()
        user, user_cut = _excerpt(row[4], query)
        assistant, assistant_cut = _excerpt(row[6], query)
        return HistoryReference(character_id,row[1],row[0],row[2],user,assistant,row[16],row[8],user_cut or assistant_cut)

    def _search_reference(self, row, character_id, query):
        # Reuse the exact excerpt rule both for GUI search and selected reloads.
        corpus = _search_text(row[4]) + "\n" + _search_text(row[6])
        matched = tuple(term for term in _search_terms(query) if term in corpus)
        literal = query.casefold() in corpus
        score = (1000 if literal else 0) + sum(min(32, len(term)) for term in matched)
        reference = self._reference(row, character_id,
            query if literal else (matched[0] if matched else ""))
        return HistoryReference(reference.character_id, reference.conversation_id,
            reference.turn_id, reference.seq, reference.user, reference.assistant,
            reference.conversation_title, reference.accepted_at_us, reference.truncated,
            matched, score)

    def search_memory_history(self, character_id, query, max_results=MAX_HISTORY_RESULTS, conversation_id=None):
        if conversation_id is not None:
            try:
                self._conversation_scope(character_id, conversation_id)
            except Exception:
                return HistorySearchResult(character_id, "", available=False,
                    code="memory_conversation_unavailable", conversation_id=conversation_id)
        # Manual search is explicit and may find another same-character SUB.
        # Nothing enters context until the user chooses references for one send.
        return self._search_memory_history(character_id, query, max_results,
            conversation_id=conversation_id or "")

    def _search_memory_history(self, character_id, query, max_results=MAX_HISTORY_RESULTS, excluded=(),
                               conversation_ids=None, conversation_id=""):
        try:
            query = normalize_memory_text(query)
            if not query or len(query.encode("utf-8")) > MAX_MEMORY_QUERY_BYTES or type(max_results) is not int or not 1 <= max_results <= MAX_HISTORY_RESULTS:
                raise ValueError()
        except (ValueError, UnicodeError):
            return HistorySearchResult(character_id, "", available=False, code="memory_query_invalid")
        try:
            self.hook("memory_before_search", character_id, self.connection)
            rows = self._history_rows(character_id, conversation_ids=conversation_ids)
            found = []
            for row in rows:
                # Validate nonmatches as well as matches before returning data.
                reference = self._search_reference(row, character_id, query)
                if reference.score and row[0] not in excluded:
                    found.append(reference)
            found.sort(key=lambda reference: reference.score,reverse=True)
            return HistorySearchResult(character_id,query,tuple(found[:max_results]),scanned=len(rows),conversation_id=conversation_id)
        except Exception:
            return HistorySearchResult(character_id,query,available=False,code="memory_search_unavailable")

    def memory_context(self, character_id, query="", selected_turn_ids=(), exclude_turn_ids=(),
                       selected_query="", conversation_id=None):
        conversation_ids = None
        if conversation_id is None and callable(getattr(self, "_conversation_scope", None)):
            snapshot = MemorySnapshot(character_id, available=False, code="memory_scope_required",
                database_available=self._memory_database_available())
            return MemoryContext(snapshot, search_available=False, code=snapshot.code)
        if conversation_id is not None:
            try:
                role, main_id = self._conversation_scope(character_id, conversation_id)
                conversation_ids = ((conversation_id, main_id) if role == "SUB"
                                    else (conversation_id,))
            except Exception:
                snapshot = MemorySnapshot(character_id, available=False,
                    code="memory_conversation_unavailable", database_available=self._memory_database_available(),
                    conversation_id=conversation_id)
                return MemoryContext(snapshot, search_available=False, code=snapshot.code,
                                     conversation_id=conversation_id)
        snapshot = self._memory_snapshot(character_id, conversation_id=conversation_id)
        try:
            selected_query = normalize_memory_text(selected_query)
            if len(selected_query.encode("utf-8")) > MAX_MEMORY_QUERY_BYTES:
                raise ValueError()
            if (type(selected_turn_ids) is not tuple or type(exclude_turn_ids) is not tuple
                    or len(selected_turn_ids) > MAX_HISTORY_RESULTS or len(exclude_turn_ids) > MAX_EXCLUDED_TURNS
                    or any(not _valid_id(value) for value in (*selected_turn_ids,*exclude_turn_ids))
                    or len(set(selected_turn_ids)) != len(selected_turn_ids)):
                raise ValueError()
            references = []
            if selected_turn_ids:
                rows = self._history_rows(character_id, selected_turn_ids)
                by_id = {row[0]: (self._search_reference(row, character_id, selected_query)
                    if selected_query else self._reference(row, character_id)) for row in rows}
                if (set(by_id) != set(selected_turn_ids)
                        or selected_query and any(not ref.score for ref in by_id.values())):
                    raise ValueError()
                references.extend(by_id[tid] for tid in selected_turn_ids if tid not in exclude_turn_ids)
            if query:
                excluded = tuple({reference.turn_id for reference in references} | set(exclude_turn_ids))
                search = self._search_memory_history(character_id,query,excluded=excluded,
                    conversation_ids=conversation_ids, conversation_id=conversation_id or "")
                if not search.available:
                    return MemoryContext(snapshot, search_available=False, code=search.code,
                                         conversation_id=conversation_id or "")
                used = {reference.turn_id for reference in references} | set(exclude_turn_ids)
                references.extend(reference for reference in search.references if reference.turn_id not in used)
            return MemoryContext(snapshot,tuple(references[:MAX_HISTORY_RESULTS]),
                                 conversation_id=conversation_id or "")
        except Exception:
            return MemoryContext(snapshot,search_available=False,code="memory_reference_unavailable",
                                 conversation_id=conversation_id or "")
