"""One storage thread owns the connection, transaction order and shared DB mutex.

An exception is not proof of rollback. Before inspecting an uncertain write we
rollback/close its original connection on this thread, then reopen the same
identified store while retaining the mutex. A stuck write remains pending.
"""
from concurrent.futures import Future
from dataclasses import dataclass
import json
import os
from pathlib import Path
from queue import Queue
import re
import sqlite3
from threading import Lock, Thread

from app.services import conversation_schema_v2 as schema
from app.services.store_exclusive import ExclusiveOwner, canonical_database_path
from .model import (CHARACTERS, Conversation, InitialWrite, MAX_TEXT_BYTES, Snapshot,
                    StoreProblem, TerminalWrite, Turn, WriteResult, identifier, now_us)


def conversation_title(name):
    # Auto-generated display title has a separate schema contract from profile text.
    clean="".join(" " if ord(char)<32 or 127<=ord(char)<=159 or char in "\u2028\u2029" else char for char in name)
    return (clean.strip()[:76] or "キャラクター")+"との会話"


@dataclass(frozen=True)
class Sandbox:
    root: Path
    store_id: str
    new: bool = False

    @property
    def database(self):
        return self.root / "PuellaPartner" / "conversations" / "conversations.sqlite3"

    @classmethod
    def prepare(cls, root, *, create=False):
        root = Path(os.path.abspath(root))
        canonical_database_path(root / "PuellaPartner" / "conversations" / "conversations.sqlite3")
        marker = root / "s1-sandbox.json"
        if create:
            # Only a new directory can be initialized. Never adopt existing data.
            root.mkdir(parents=False, exist_ok=False)
            record = {"type": "puella-s1-synthetic", "version": 1, "store_id": identifier()}
            with marker.open("x", encoding="utf-8") as output:
                json.dump(record, output)
                output.flush()
                os.fsync(output.fileno())
            return cls(root, record["store_id"], True)
        try:
            record = json.loads(marker.read_text(encoding="utf-8"))
            if (set(record) != {"type", "version", "store_id"}
                    or record["type"] != "puella-s1-synthetic" or record["version"] != 1
                    or not re.fullmatch("[0-9a-f]{32}", record["store_id"])):
                raise ValueError()
        except (OSError, ValueError, TypeError):
            raise StoreProblem("試験保存先の識別を確認できません。既存データは変更しません。") from None
        return cls(root, record["store_id"])


class Store:
    """Synchronous core; every method is called exclusively on its owner thread."""

    def __init__(self, target, hook=None, *, characters=CHARACTERS):
        self.characters = tuple(characters)
        self.target = target
        self.owner = ExclusiveOwner(target.database)
        self.connection = None
        self.hook = hook or (lambda stage, command, connection: None)
        self.unsettled = None
        self.selection_broken = False

    def _verify_schema(self, connection, *, read_only=False):
        schema.verify(connection, self.target.store_id, read_only=read_only)

    def _connect(self):
        # mode=rw prevents missing/corrupt/unknown stores from becoming empty DBs.
        raw = self.target.database.open("rb")
        with raw:
            header = raw.read(100)
        if (len(header) != 100 or header[:16] != b"SQLite format 3\x00"
                or header[18:20] != b"\x01\x01" or int.from_bytes(header[60:64], "big") != 2):
            raise StoreProblem("unsupported_database")
        # Immutable preflight cannot recover/change an unknown file or its WAL.
        preflight = sqlite3.connect(self.target.database.as_uri() + "?mode=ro&immutable=1", uri=True)
        try:
            if preflight.execute("SELECT * FROM store_meta").fetchall() != [(1, schema.FORMAT_TAG, self.target.store_id, 2)]:
                raise StoreProblem("store_identity")
        finally:
            preflight.close()
        connection = sqlite3.connect(self.target.database.as_uri() + "?mode=rw", uri=True,
                                     isolation_level=None, timeout=1)
        try:
            self._verify_schema(connection, read_only=True)
            connection.execute("PRAGMA query_only=OFF")
            schema.configure(connection)
        except BaseException:
            connection.close()
            raise
        return connection

    def open(self):
        self.owner.acquire()
        if self.target.new:
            self.target.database.parent.mkdir(parents=True, exist_ok=False)
            with self.target.database.open("xb"):
                pass
            self.connection = sqlite3.connect(self.target.database, isolation_level=None)
            schema.configure(self.connection)
            schema.bootstrap(self.connection, self.target.store_id)
            self._verify_schema(self.connection)
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                for cid, name, _ in self.characters:
                    created = now_us()
                    self.connection.execute("INSERT INTO conversations VALUES (?, ?, ?, 'LIVE', ?, ?, 1, 1, 1, NULL, NULL, NULL)",
                                            (identifier(), cid, conversation_title(name), created, created))
                self.connection.commit()
            except BaseException:
                self.connection.rollback()
                raise
        else:
            self.connection = self._connect()
        # SQLite performs hot-journal recovery while opening/validating under the
        # acquired mutex, including WAIT_ABANDONED. No legacy recovery is invoked.
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            rows = self.connection.execute("SELECT turn_id, accepted_at_us FROM turns WHERE status='PENDING'").fetchall()
            for tid, accepted in rows:
                self.connection.execute("UPDATE turns SET status='INTERRUPTED', terminal_at_us=?, terminal_op_id=?, reason_code='unclean_exit' WHERE turn_id=?",
                                        (max(now_us(), accepted), identifier(), tid))
            self.connection.commit()
        except BaseException:
            self.connection.rollback()
            raise
        self._verify_schema(self.connection)
        return self.snapshot()

    def _ready(self):
        self.owner.check()
        if self.unsettled is not None or self.connection is None:
            raise StoreProblem("保存結果が未確認です。照合してください。")

    def snapshot(self, selected=None):
        self._ready()
        rows = self.connection.execute("SELECT conversation_id, character_id, title, next_turn_seq FROM conversations WHERE state='LIVE' ORDER BY character_id, conversation_id").fetchall()
        conversations = tuple(Conversation(*row) for row in rows)
        ids = {c.id for c in conversations}
        warning = ""
        if selected is None:
            try:
                saved = json.loads((self.target.root / "selection.json").read_text(encoding="utf-8"))
                selected = saved["conversation_id"]
                if selected not in ids:
                    raise ValueError()
            except FileNotFoundError:
                pass
            except (OSError, ValueError, KeyError, TypeError):
                selected = None
                self.selection_broken = True
                warning = "前回の選択設定を読めません。設定は保持しています。"
        elif selected not in ids:
            raise StoreProblem("会話が見つかりません。")
        selected = selected or (conversations[0].id if conversations else "")
        turns = tuple(Turn(*row) for row in self.connection.execute(
            "SELECT turn_id, turn_seq, status, user_text, assistant_text FROM (SELECT * FROM turns WHERE conversation_id=? ORDER BY turn_seq DESC LIMIT 100) ORDER BY turn_seq", (selected,)))
        if not self.selection_broken and selected:
            temp = self.target.root / (identifier() + ".selection.tmp")
            try:
                temp.write_text(json.dumps({"conversation_id": selected}), encoding="utf-8")
                temp.replace(self.target.root / "selection.json")
            except OSError:
                warning = "選択設定を保存できません。会話の保存は継続できます。"
            finally:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    warning = "選択設定の補助ファイルを削除できません。会話の保存は継続できます。"
        recent = self.connection.execute(
            "SELECT user_text, assistant_text FROM turns WHERE conversation_id=? AND status='SUCCEEDED' ORDER BY turn_seq DESC LIMIT 8", (selected,)).fetchall()
        return Snapshot(conversations, selected, turns, warning, tuple(reversed(recent)))

    def _initial_matches(self, command, row):
        return row is not None and ((row[0], row[1], row[2], row[4], row[5]) == (
                command.turn_id, command.conversation_id, command.seq, command.user, len(command.user.encode("utf-8")))
                and row[8] == command.accepted_at and row[12:16] == (
                    "recent-pairs-v2", command.persona_hash, command.context_hash))

    def inspect(self, command):
        initial = command.initial if isinstance(command, TerminalWrite) else command
        if initial.store_id != self.target.store_id:
            return WriteResult("conflict", "store_identity")
        parent = self.connection.execute("SELECT character_id, state, next_turn_seq FROM conversations WHERE conversation_id=?", (initial.conversation_id,)).fetchone()
        if parent is None or parent[:2] != (initial.character_id, "LIVE"):
            return WriteResult("conflict", "conversation_identity")
        row = self.connection.execute("SELECT * FROM turns WHERE turn_id=?", (initial.turn_id,)).fetchone()
        if row is None:
            return WriteResult("absent") if isinstance(command, InitialWrite) and parent[2] == initial.seq else WriteResult("conflict", "missing_turn")
        if not self._initial_matches(initial, row):
            return WriteResult("conflict", "initial_identity")
        if isinstance(command, InitialWrite):
            return WriteResult("committed")
        if row[3] == "PENDING":
            return WriteResult("absent")
        expected = (command.status, command.text,
                    len(command.text.encode("utf-8")) if command.text is not None else None,
                    command.terminal_at, command.op_id, command.reason)
        actual = (row[3], row[6], row[7], row[9], row[10], row[11])
        return WriteResult("committed") if expected == actual else WriteResult("conflict", "terminal_identity")

    def write(self, command, cancel=None):
        self._ready()
        try:
            existing = self.inspect(command)
            if existing.outcome != "absent":
                return existing
            initial = command.initial if isinstance(command, TerminalWrite) else command
            if not initial.user or len(initial.user.encode("utf-8")) > MAX_TEXT_BYTES:
                return WriteResult("absent", "input_limit")
            self.hook("before_begin", command, self.connection)
            self.connection.execute("BEGIN IMMEDIATE")
            # Same thread + single transaction; recheck after taking SQLite lock.
            existing = self.inspect(command)
            if existing.outcome != "absent":
                self.connection.rollback()
                return existing
            if isinstance(command, InitialWrite):
                self.connection.execute("INSERT INTO turns VALUES (?, ?, ?, 'PENDING', ?, ?, NULL, NULL, ?, NULL, NULL, NULL, 'recent-pairs-v2', ?, ?)",
                                        (command.turn_id, command.conversation_id, command.seq, command.user,
                                         len(command.user.encode("utf-8")), command.accepted_at, command.persona_hash, command.context_hash))
                self.connection.execute("UPDATE conversations SET next_turn_seq=next_turn_seq+1, revision=revision+1, updated_at_us=max(updated_at_us, ?) WHERE conversation_id=?", (command.accepted_at, command.conversation_id))
            else:
                if command.text is not None and len(command.text.encode("utf-8")) > MAX_TEXT_BYTES:
                    raise ValueError("output_limit")
                self.connection.execute("UPDATE turns SET status=?, assistant_text=?, assistant_utf8_bytes=?, terminal_at_us=?, terminal_op_id=?, reason_code=? WHERE turn_id=? AND status='PENDING'",
                                        (command.status, command.text,
                                         len(command.text.encode("utf-8")) if command.text is not None else None,
                                         command.terminal_at, command.op_id, command.reason, initial.turn_id))
                self.connection.execute("UPDATE conversations SET revision=revision+1, updated_at_us=max(updated_at_us, ?) WHERE conversation_id=?", (command.terminal_at, initial.conversation_id))
            self.hook("before_commit", command, self.connection)
            if isinstance(command, InitialWrite) and cancel is not None and cancel.is_set():
                self.connection.rollback()
                return WriteResult("absent", "stopped_before_commit")
            self.connection.commit()
            self.hook("after_commit", command, self.connection)
            return WriteResult("committed")
        except Exception:
            self.unsettled = command
            return self.reconcile(command)

    def reconcile(self, command):
        if self.unsettled is not None and self.unsettled != command:
            return WriteResult("pending", "different_operation")
        try:
            if self.unsettled is not None:
                # No inspection/retry while the former connection could commit.
                if self.connection is not None:
                    self.hook("before_fence", command, self.connection)
                    self.connection.rollback()
                    self.connection.close()
                    self.connection = None
                self.connection = self._connect()
            result = self.inspect(command)
            self.unsettled = None
            return result
        except Exception:
            self.unsettled = command
            return WriteResult("pending", "reconciliation_unconfirmed")

    def close(self):
        try:
            if self.connection is not None:
                self.hook("before_close", None, self.connection)
                self.connection.rollback()
                self.connection.close()
                self.connection = None
            self.owner.release()
            return True
        except Exception:
            # Ownership remains on this thread and can be retried. Never release
            # the mutex before the connection has physically closed.
            return False


class StorageWorker:
    """Plain Python worker: GUI polls Futures; it never mutates GUI/Qt state."""

    def __init__(self, target, *, hook=None, store_factory=Store):
        self.target = target
        self._store = store_factory(target, hook)
        self._queue = Queue()
        self._gate = Lock()
        self._closing = False
        self.startup = Future()
        self._thread = Thread(target=self._run, name="PuellaS1Storage", daemon=False)
        self._thread.start()

    def _run(self):
        try:
            self.startup.set_result(self._store.open())
        except Exception:
            self.startup.set_exception(StoreProblem("保存先を開けません。場所・排他・DB形式/整合性を確認してください。空DBへの置換は行いません。"))
        while True:
            operation, args, future = self._queue.get()
            try:
                value = getattr(self._store, operation)(*args)
                future.set_result(value)
                if operation == "close" and value:
                    return
            except Exception:
                future.set_exception(StoreProblem("保存処理を確認できません。"))

    def submit(self, operation, *args):
        future = Future()
        with self._gate:
            if self._closing and operation != "close":
                future.set_exception(StoreProblem("保存担当は終了中です。"))
                return future
            if operation == "close":
                self._closing = True
            self._queue.put((operation, args, future))
        return future

    @property
    def physically_closed(self):
        self._thread.join(0)
        return not self._thread.is_alive() and self._store.connection is None and self._store.owner.handle is None
