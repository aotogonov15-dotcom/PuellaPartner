"""The GUI-thread owner serializes user intents and accepts results in event order."""
from dataclasses import asdict, dataclass, replace
from queue import Empty
from threading import Event
from time import monotonic

from PySide6.QtCore import QObject, QThread, QTimer, Signal

from .fake import FakeGeneration, GenerationEvent
from .model import (CHARACTERS, InitialWrite, MAX_TEXT_BYTES, Request, TerminalWrite,
                    Turn, digest, identifier, now_us)
from .storage import StorageWorker
from app.models.llm_settings import LLMSettings


@dataclass
class Active:
    request: Request
    initial: InitialWrite
    initial_cancel: Event
    accepted: bool = False
    cancelled: bool = False
    cancel_reason: str = "user_cancelled"
    worker: object = None
    terminal: TerminalWrite | None = None
    terminal_saved: bool = False
    completed_text: str | None = None
    result: object = None


class ConversationController(QObject):
    changed = Signal()
    accepted = Signal(str)
    closed = Signal()

    def __init__(self, target, *, storage=None, generation_factory=FakeGeneration, close_timeout=2.0,
                 provider="fake", llm_settings=None, character_source=None, request_preparer=None, characters=CHARACTERS, parent=None):
        super().__init__(parent)
        if provider not in ("fake", "openai-offline", "openai-http-offline", "openai"):
            raise ValueError("provider")
        if llm_settings is not None and type(llm_settings) is not LLMSettings:
            raise ValueError("llm_settings")
        self.storage = storage or StorageWorker(target)
        self.generation_factory = generation_factory
        self.provider = provider
        self.llm_settings = llm_settings or LLMSettings()
        self.characters = tuple(characters)
        self.character_source = character_source
        self.request_preparer = request_preparer
        self.notice = ""
        self._stop_started = None
        self.snapshot = None
        self.active = None
        self.state = "starting"
        self.message = "試験保存先を確認しています。"
        self.partial = ""
        self.closing = False
        self.shutdown_unconfirmed = False
        self._close_started = None
        self._close_timeout = close_timeout
        self._pending = ("startup", self.storage.startup, None)
        self._next_selection = None
        self._last_poll = monotonic()
        self.timer = QTimer(self)
        self.timer.setInterval(10)
        self.timer.timeout.connect(self.poll)
        self.timer.start()

    def _owner(self):
        if QThread.currentThread() != self.thread():
            raise RuntimeError("conversation intents require the GUI thread")

    @property
    def provider_label(self):
        return {"fake": "Fake / Offline", "openai-offline": "OpenAI Responses / Offline 模擬応答",
                "openai-http-offline": "OpenAI HTTP / Offline 模擬応答",
                "openai": "OpenAI / 実通信未承認"}[self.provider]

    @property
    def can_retry_cleanup(self):
        return bool(self.active and self.active.worker and self._pending is None
                    and getattr(self.active.worker, "cleanup_retry_supported", False))

    @property
    def can_send(self):
        return (self.state == "idle" and not self.closing and self.snapshot is not None
                and any(c.id == self.snapshot.selected and c.character_id in {item[0] for item in self.characters}
                        for c in self.snapshot.conversations))

    @property
    def unsaved_text(self):
        return self.active.completed_text if self.active and not self.active.terminal_saved else None

    @property
    def can_discard(self):
        return bool(self.active and self.active.completed_text is not None and self.active.result
                    and self.active.result.outcome == "absent" and self._pending is None)

    def _announce(self, state, message):
        if self.shutdown_unconfirmed and state != "closed":
            message = "終了未確認：" + message
        if (self.state, self.message) != (state, message):
            self.state, self.message = state, message
            self.changed.emit()

    def send(self, text):
        self._owner()
        if not self.can_send or not text.strip():
            return False
        try:
            if len(text.encode("utf-8")) > MAX_TEXT_BYTES or "\x00" in text:
                raise ValueError()
        except (UnicodeError, ValueError):
            self._announce("idle", "入力はUTF-8で32KiB以内・NULなしにしてください。")
            return False
        conversation = next(c for c in self.snapshot.conversations if c.id == self.snapshot.selected)
        character = next(c for c in self.characters if c[0] == conversation.character_id)
        self.notice = ""
        self._stop_started = None
        try:
            name, persona = self.character_source(character[0]) if self.character_source else character[1:]
            if type(name) is not str or type(persona) is not str:
                raise ValueError()
            request = Request(identifier(), conversation.id, character[0], name, persona, text,
                              self.snapshot.history, self.provider, llm_settings=self.llm_settings)
            if self.request_preparer is not None:
                request = self.request_preparer(request)
        except Exception:
            self._announce("idle", "要求設定または入力を確認できません。入力は未受付のまま保持します。")
            return False
        context = (request.provider, request.max_output_bytes, asdict(request.llm_settings), request.history, text)
        if request.memory_context:
            context += (request.memory_context,)
        if request.structured_reply:
            context += ({"structured_reply": True},)
        initial = InitialWrite(self.storage.target.store_id, conversation.id, character[0], identifier(),
                               conversation.next_seq, text, now_us(), digest(request.persona), digest(context))
        self.active = Active(request, initial, Event())
        self.partial = ""
        self._pending = ("initial", self.storage.submit("write", initial, self.active.initial_cancel), initial)
        self._announce("initial", "ユーザー発言を保存中です。まだ受付完了ではありません。")
        return True

    def _save_terminal(self, status, text=None, reason=None):
        active = self.active
        if active.terminal is not None:
            return
        command = TerminalWrite(active.initial, identifier(), status, text, reason,
                                max(now_us(), active.initial.accepted_at))
        active.terminal = command
        active.completed_text = text
        active.result = None
        self._pending = ("terminal", self.storage.submit("write", command), command)
        self._announce("saving", "完成返答を保存中です。" if text is not None else "中断結果を保存中です。")

    def stop(self, reason="user_cancelled"):
        self._owner()
        active = self.active
        if active is None:
            return
        # A previously accepted final owns its save obligation. Later stop cannot
        # replace it, even when persistence has failed or is still uncertain.
        if active.terminal is not None:
            if active.worker is not None:
                active.worker.stop()
            return
        if self._stop_started is None:
            self._stop_started = monotonic()
        active.cancelled = True
        active.cancel_reason = reason
        active.initial_cancel.set()
        self.partial = ""
        if active.worker is not None:
            active.worker.stop()
        if active.accepted and self._pending is None:
            self._save_terminal("CANCELLED", reason=reason)
        else:
            self._announce("stopping", "停止要求を受け付けました。保存と処理の決着を待っています。")

    def switch(self, conversation_id):
        self._owner()
        if self.closing or self.snapshot is None or self.state in ("unsaved", "pending", "failed"):
            return False
        if conversation_id not in {c.id for c in self.snapshot.conversations}:
            return False
        if conversation_id == self.snapshot.selected:
            return True
        self._next_selection = conversation_id
        if self.active:
            self.stop("conversation_switched")
        elif self._pending is None:
            self._load()
        return True

    def _load(self):
        selected = self._next_selection or (self.snapshot.selected if self.snapshot else None)
        self._next_selection = None
        self._pending = ("snapshot", self.storage.submit("snapshot", selected), None)
        self._announce("loading", "会話を読み込んでいます。")

    def retry(self):
        self._owner()
        if self._pending is not None:
            return False
        if self.can_retry_cleanup:
            self.active.worker.retry_cleanup()
            if self.active.terminal_saved:
                self._announce("stopping", "通信資源の終了確認を再試行しています。LLMは再実行しません。")
                return True
        if self.active and self.active.result:
            command = self.active.terminal or self.active.initial
            operation = "write" if self.active.result.outcome == "absent" else "reconcile"
            purpose = "terminal" if self.active.terminal else "initial"
            self._pending = (purpose, self.storage.submit(operation, command), command)
            self._announce("saving", "同じ操作を照合・保存しています。LLMは再実行しません。")
            return True
        if self.closing:
            self._begin_storage_close()
            return True
        return False

    def discard(self):
        self._owner()
        if not self.can_discard:
            return False
        self.active.completed_text = None
        self.active.terminal = None
        self._save_terminal("CANCELLED", reason="user_cancelled")
        return True

    def begin_close(self):
        self._owner()
        if self.state == "closed":
            return
        self.closing = True
        if self._close_started is None:
            self._close_started = monotonic()
        self.stop("activation_revoked")
        self._advance()
        self.changed.emit()

    def interrupt_resume(self):
        self._owner()
        self.stop("activation_revoked")

    def _begin_storage_close(self):
        self._pending = ("close", self.storage.submit("close"), None)
        self._announce("closing", "DB接続と保存担当の終了を待っています。")

    def _advance(self):
        if self._pending is not None:
            return
        active = self.active
        if active is not None:
            if not active.terminal_saved:
                return
            if active.worker is not None and not active.worker.physically_finished:
                if getattr(active.worker, "cleanup_unconfirmed", False):
                    message = ("通信資源の終了未確認：終了確認を再試行できます。" if self.can_retry_cleanup else
                               "通信資源の終了未確認：安全な再試行境界がなく、正常終了を保留しています。")
                    self._announce("cleanup_unconfirmed", message)
                elif self._stop_started is not None and monotonic() - self._stop_started >= self._close_timeout:
                    self._announce("stopping", "停止未確認：生成・通信処理の帰還を待っています。")
                else:
                    self._announce("stopping", "生成処理の終了を確認しています。")
                return
            self.active = None
            self.partial = ""
            if not self.closing:
                self._load()
                return
        if not self.closing and self.active is None and self._next_selection is not None:
            self._load()
            return
        if self.closing and self.state not in ("closed", "closing", "closing_unconfirmed"):
            self._begin_storage_close()

    def _write_result(self, purpose, result):
        active = self.active
        active.result = result
        if result.outcome != "committed":
            if purpose == "initial" and result.outcome == "absent":
                self.active = None
                self._announce("idle", "未受付：ユーザー発言は保存されていません。入力を保持しました。")
                return
            if purpose == "terminal" and result.outcome == "absent" and active.completed_text is not None:
                self._announce("unsaved", "完成返答を保存できません。コピー・再保存、または明示破棄が必要です。")
            else:
                self._announce("pending", "保存結果が未確認または競合しています。次の送信・切替を保留します。照合してください。")
            return
        if purpose == "initial":
            if active.accepted:
                return
            active.accepted = True
            conversations = tuple(replace(c, next_seq=c.next_seq + 1) if c.id == active.initial.conversation_id else c
                                  for c in self.snapshot.conversations)
            self.snapshot = replace(self.snapshot, conversations=conversations,
                                    turns=(*self.snapshot.turns, Turn(active.initial.turn_id, active.initial.seq, "PENDING", active.request.user, None)))
            # All state is installed before observers and user-visible acceptance.
            self._request_committed(active.request)
            if active.cancelled or self.closing:
                self._save_terminal("CANCELLED", reason=active.cancel_reason)
            else:
                try:
                    active.worker = self.generation_factory(active.request)
                    self._announce("generating", "受付完了。" + self.provider_label + "の返答を生成しています。")
                except Exception:
                    self._save_terminal("FAILED", reason="provider_error")
            self.accepted.emit(active.request.user)
        else:
            active.terminal_saved = True
            self._announce("settling", "返答を保存しました。" if active.completed_text is not None else "保存済み発言を残して中断しました。")

    def _request_committed(self, request):
        """Optional observer after initial commit, before producer start."""

    def _delta_received(self, request, text):
        """Optional observer for a validated, current producer delta."""

    def _generation_error(self, code):
        from app.llm.responses import ERROR_MESSAGES
        self.notice = ERROR_MESSAGES.get(code, ERROR_MESSAGES["provider"])

    def _generation_final(self, event):
        self.partial = ""
        self._save_terminal("SUCCEEDED", event.text)

    def _generation_failed(self, code):
        self._generation_error(code)
        self._save_terminal("FAILED", reason="provider_error")

    def _drain_generation(self):
        active = self.active
        if active is None or active.worker is None:
            return
        worker = active.worker
        for _ in range(256):
            try:
                event = worker.events.get_nowait()
            except Empty:
                break
            if not isinstance(event, GenerationEvent):
                worker.stop()
                if active.terminal is None and not active.cancelled:
                    self._save_terminal("FAILED", reason="provider_result_invalid")
                continue
            if (event.generation != active.request.generation or active.cancelled
                    or active.terminal is not None or self.closing):
                continue
            if event.kind in ("delta", "final") and not isinstance(event.text, str):
                worker.stop()
                self._save_terminal("FAILED", reason="provider_result_invalid")
                continue
            if event.kind == "delta":
                if active.request.structured_reply:
                    worker.stop()
                    self._generation_failed("invalid_response")
                    continue
                try:
                    if len((self.partial + event.text).encode("utf-8")) > MAX_TEXT_BYTES:
                        raise ValueError()
                    self.partial += event.text
                    self._delta_received(active.request, event.text)
                    self.changed.emit()
                except (ValueError, UnicodeError):
                    worker.stop()
                    self._save_terminal("FAILED", reason="provider_result_invalid")
            elif event.kind == "final":
                try:
                    valid = bool(event.text) and len(event.text.encode("utf-8")) <= MAX_TEXT_BYTES
                except UnicodeError:
                    valid = False
                if valid:
                    self._generation_final(event)
                else:
                    self._save_terminal("FAILED", reason="provider_result_invalid")
            elif event.kind == "failed":
                self._generation_failed(event.code)
        if (worker.physically_finished and worker.events.empty()
                and active.terminal is None and self._pending is None):
            self._save_terminal("CANCELLED", reason=active.cancel_reason) if active.cancelled else self._save_terminal("FAILED", reason="worker_finished_without_result")

    def poll(self):
        self._owner()
        tick = monotonic()
        if tick - self._last_poll > 30:
            self.interrupt_resume()
        self._last_poll = tick
        if self._pending is not None and self._pending[1].done():
            purpose, future, command = self._pending
            self._pending = None
            try:
                result = future.result()
                if purpose in ("startup", "snapshot"):
                    self.snapshot = result
                    self._announce("idle", self.notice or result.warning or (self.provider_label + "・テキスト専用。合成データ用の試験保存先です。"))
                elif purpose == "close":
                    if not result:
                        self._announce("closing_unconfirmed", "終了未確認：保存担当が接続または排他を保持しています。終了確認を再試行できます。")
                else:
                    self._write_result(purpose, result)
            except Exception:
                if command is not None and self.active:
                    from .model import WriteResult
                    self._write_result(purpose, WriteResult("pending", "worker_result_unconfirmed"))
                else:
                    self._announce("failed", "保存先を利用できません。場所・排他・DB形式/整合性を確認してください。データは置換しません。")
        self._drain_generation()
        if self.closing and self.state == "closing" and self._pending is None and self.storage.physically_closed:
            self.timer.stop()
            self._announce("closed", "正常終了：生成・DB接続・保存担当の終了を確認しました。")
            self.closed.emit()
            return
        self._advance()
        if self.closing and self._close_started is not None and tick - self._close_started >= self._close_timeout and self.state != "closed":
            if not self.shutdown_unconfirmed:
                self.shutdown_unconfirmed = True
                self.message = "終了未確認：未保存返答・保存・生成・接続の決着を待っています。強制終了は異常終了として扱われます。"
                self.changed.emit()
