"""GUI-thread memory intents over the existing single StorageWorker."""
from dataclasses import dataclass

from .memory import MemorySnapshot, MemoryWriteResult, HistorySearchResult, MemoryContext
from .memory_context import query_prefix


@dataclass(frozen=True)
class _MemoryJob:
    operation: str
    future: object
    character_id: str
    conversation_id: str
    epoch: int
    note_id: str | None = None


class MemoryControls:
    def _memory_init(self):
        self.memory_enabled = True
        self.memory_auto_search = False
        self.memory_character_id = ""
        self.memory_conversation_id = ""
        self.memory_notice = ""
        self.memory_notes = ()
        self.memory_results = ()
        self.memory_selected_ids = ()
        self._memory_search_query = ""
        self._memory_selected_query = ""
        self.memory_last_context = ""
        self.memory_last_counts = (0, 0, 0)
        self._memory_pending = None
        self._memory_send = None
        self._memory_payload = None
        self._memory_epoch = 0
        self._memory_database_available = True
        self.memory_operation = ""

    @property
    def memory_busy(self):
        return self._memory_pending is not None or self._memory_send is not None

    @property
    def memory_preparing(self):
        return self._memory_send is not None

    def _memory_selection(self):
        if self.snapshot is None:
            return "", ""
        selected = next((c for c in self.snapshot.conversations if c.id == self.snapshot.selected), None)
        return ("", "") if selected is None else (selected.character_id, selected.id)

    @property
    def memory_can_edit(self):
        if self.snapshot is None:
            return False
        selected = next((c for c in self.snapshot.conversations if c.id == self.snapshot.selected), None)
        return selected is not None and getattr(selected, "role", "MAIN") == "MAIN"

    def _memory_allowed(self, character_id):
        return self.idle_boundary() and self._memory_selection()[0] == character_id

    def _memory_changed(self):
        self.memory_changed.emit()
        self.changed.emit()

    def _memory_submit(self, operation, character_id, *args, note_id=None):
        self._owner()
        if not self._memory_allowed(character_id):
            return False
        future = self.storage.submit(operation, character_id, *args, self._memory_selection()[1])
        self.memory_character_id = character_id
        self.memory_conversation_id = self._memory_selection()[1]
        self.memory_operation = {"list_memory":"list", "save_memory":"save",
            "delete_memory":"delete", "search_memory_history":"search"}[operation]
        self._memory_pending = _MemoryJob(self.memory_operation, future, character_id,
            self._memory_selection()[1], self._memory_epoch, note_id)
        self.memory_notice = "記憶を確認しています。"
        self._memory_changed()
        return True

    def memory_list(self, character_id):
        return self._memory_submit("list_memory", character_id)

    def memory_save(self, character_id, note_id=None, expected_revision=None,
                    title="", body="", enabled=True):
        if not self.memory_can_edit:
            self.memory_notice = "メモの編集はメイン会話で行ってください。サブ・旧会話では参照専用です。"
            self._memory_changed()
            return False
        return self._memory_submit("save_memory", character_id,
            note_id, expected_revision, title, body, enabled, note_id=note_id)

    def memory_delete(self, character_id, note_id, expected_revision):
        if not self.memory_can_edit:
            self.memory_notice = "メモの編集はメイン会話で行ってください。サブ・旧会話では参照専用です。"
            self._memory_changed()
            return False
        return self._memory_submit("delete_memory", character_id,
            note_id, expected_revision, note_id=note_id)

    def memory_search(self, character_id, query):
        if not self._memory_allowed(character_id):
            return False
        self.memory_results = ()
        self.memory_selected_ids = ()
        self._memory_search_query = self._memory_selected_query = ""
        return self._memory_submit("search_memory_history", character_id, query, 5)

    def memory_apply(self, character_id, turn_ids):
        self._owner()
        if (not self._memory_allowed(character_id) or self.memory_character_id != character_id
                or self.memory_conversation_id != self._memory_selection()[1]
                or type(turn_ids) not in (tuple, list) or len(turn_ids) > 5
                or any(type(t) is not str for t in turn_ids)
                or len(set(turn_ids)) != len(turn_ids)
                or not set(turn_ids).issubset({r.turn_id for r in self.memory_results})):
            return False
        self.memory_selected_ids = tuple(turn_ids)
        self._memory_selected_query = self._memory_search_query
        self.memory_notice = f"過去会話{len(turn_ids)}件を次の送信で参照します。メモには登録しません。"
        self._memory_changed()
        return True

    def memory_clear_references(self, character_id):
        self._owner()
        if not self._memory_allowed(character_id):
            return False
        self.memory_selected_ids = ()
        self._memory_selected_query = ""
        self.memory_notice = "次の送信で参照する過去会話を解除しました。"
        self._memory_changed()
        return True

    def set_memory_enabled(self, value):
        self._owner()
        if type(value) is not bool or not self.idle_boundary():
            return False
        self.memory_enabled = value
        self._memory_changed()
        return True

    def set_memory_auto_search(self, value):
        self._owner()
        if type(value) is not bool or not self.idle_boundary():
            return False
        self.memory_auto_search = value
        self._memory_changed()
        return True

    def _memory_cancel(self):
        if self._memory_send is not None:
            self._memory_send["cancelled"] = True

    def _memory_switch(self):
        self._memory_epoch += 1
        self._memory_cancel()
        self.memory_character_id = ""
        self.memory_conversation_id = ""
        self.memory_notes = self.memory_results = self.memory_selected_ids = ()
        self._memory_search_query = self._memory_selected_query = ""
        self.memory_last_context = ""
        self.memory_last_counts = (0, 0, 0)
        self.memory_notice = ""

    def send(self, text):
        self._owner()
        if not self.can_send or type(text) is not str or not text.strip():
            return False
        if not (self.memory_enabled or self.memory_auto_search or self.memory_selected_ids):
            self.memory_last_context = ""
            self.memory_last_counts = (0, 0, 0)
            return super().send(text)
        try:
            if len(text.encode("utf-8")) > 32768 or "\0" in text:
                return super().send(text)
            cid, conversation = self._memory_selection()
            excluded = tuple(t.id for t in self.snapshot.turns
                if t.status == "SUCCEEDED")[-len(self.snapshot.history):] if self.snapshot.history else ()
            # Explicit selections must reach the packer, even when also in
            # recent history: any dedup/budget omission is then visible.
            excluded = tuple(t for t in excluded if t not in self.memory_selected_ids)
            query = query_prefix(text) if self.memory_auto_search else ""
            future = self.storage.submit("memory_context", cid, query, self.memory_selected_ids,
                                         excluded, self._memory_selected_query, conversation)
        except Exception:
            self.memory_notice = "記憶を確認できません。記憶なしで会話を続けます。"
            return super().send(text)
        self._memory_send = dict(text=text, character=cid, conversation=conversation,
            epoch=self._memory_epoch, mode=self.mode, cancelled=False)
        self._memory_pending = _MemoryJob("context", future, cid, conversation, self._memory_epoch)
        self.memory_operation, self.memory_character_id = "context", cid
        self.memory_conversation_id = conversation
        self._announce("memory_loading", "送信する記憶を確認中です。まだ発言は受付していません。")
        self._memory_changed()
        return True

    def _poll_memory(self):
        job = self._memory_pending
        if job is None or not job.future.done():
            return
        self._memory_pending = None
        try:
            result = job.future.result()
        except Exception:
            result = (MemoryContext(MemorySnapshot(job.character_id, available=False, code="unavailable", database_available=False),
                        search_available=False, code="unavailable") if job.operation == "context"
                else MemorySnapshot(job.character_id, available=False, code="unavailable", database_available=False)
                    if job.operation == "list"
                else HistorySearchResult(job.character_id, "", available=False, code="unavailable")
                    if job.operation == "search"
                else MemoryWriteResult("unavailable", code="unavailable", database_available=False))
        current = self._memory_selection()
        matched = (not self.closing and job.epoch == self._memory_epoch
                   and current == (job.character_id, job.conversation_id))
        if job.operation == "context":
            pending, self._memory_send = self._memory_send, None
            database_available = (type(result) is MemoryContext
                                  and result.snapshot.database_available is True)
            if matched:
                self._memory_database_available = self._memory_database_available and database_available
            if (type(result) is MemoryContext and database_available
                    and (result.conversation_id != job.conversation_id
                         or result.snapshot.conversation_id != job.conversation_id
                         or result.snapshot.character_id != job.character_id)):
                result = MemoryContext(MemorySnapshot(job.character_id, available=False,
                    code="memory_scope_unavailable", conversation_id=job.conversation_id),
                    search_available=False, code="memory_scope_unavailable",
                    conversation_id=job.conversation_id)
            if (matched and not database_available and pending is not None):
                self.memory_notice = "保存担当の決着が未確認です。記憶を再読込して確認するか終了してください。発言は未受付です。"
                self._announce("idle", self.memory_notice)
            elif (matched and pending is not None and not pending["cancelled"]
                    and pending["mode"] == self.mode and self._pending is None
                    and self.active is None):
                self._memory_payload = result
                # No notification in this intermediate idle state: S1 installs
                # the initial write/Active before any signal can re-enter Stop.
                self.state = "idle"
                try:
                    super().send(pending["text"])
                finally:
                    self._memory_payload = None
            elif (not self.closing and self._pending is None and self.active is None
                    and self.state in ("memory_loading", "stopping")):
                self._announce("idle", "未受付：記憶の確認を中断しました。入力は保持しています。")
        elif matched:
            self.memory_character_id = job.character_id
            self.memory_conversation_id = job.conversation_id
            if job.operation == "list" and isinstance(result, MemorySnapshot):
                self._memory_database_available = result.database_available is True
                self.memory_notes = result.notes if result.available else ()
                self.memory_notice = "登録メモを読み込みました。" if result.available else "登録メモを利用できません。内容は置換しません。"
            elif job.operation in ("save", "delete") and isinstance(result, MemoryWriteResult):
                self._memory_database_available = (self._memory_database_available
                                                   and result.database_available is True)
                if result.outcome == "committed":
                    notes = [n for n in self.memory_notes if n.id != (result.note.id if result.note else job.note_id)]
                    if job.operation == "save" and result.note:
                        notes.insert(0, result.note)
                    self.memory_notes = tuple(notes)
                    self.memory_notice = "メモを保存しました。" if job.operation == "save" else "メモを削除しました。会話履歴は残ります。"
                else:
                    self.memory_notice = {
                        "conflict":"メモが更新されています。再読込して確認してください。",
                        "duplicate":"同じ内容のメモがあります。既存メモを編集してください。",
                        "invalid":"メモの内容・文字数を確認してください。",
                        "limit":"保存できるメモの上限です。",
                        "readonly":"メモの編集はメイン会話で行ってください。サブ・旧会話では参照専用です。",
                        "unknown":"保存結果が未確認です。再保存せず、再読込して確認してください。",
                    }.get(result.outcome, "記憶を保存できません。再読込して状態を確認してください。")
            elif job.operation == "search" and isinstance(result, HistorySearchResult):
                self.memory_results = result.references if result.available else ()
                self._memory_search_query = result.query if result.available else ""
                self.memory_notice = (f"保存済み成功会話から{len(self.memory_results)}件見つかりました。"
                    if result.available else "過去会話の検索を利用できません。")
        if matched and not self._memory_database_available:
            self.memory_notice = "保存担当の決着が未確認です。記憶を再読込して確認するか終了してください。新しい送信は保留しています。"
        if matched or job.operation == "context":
            self.memory_completed.emit(job.operation, result)
        self._memory_changed()
