"""Explicit user memory editing over NormalController's asynchronous DB commands."""
from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QDialog, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
    QPlainTextEdit, QPushButton, QSplitter, QTabWidget, QVBoxLayout, QWidget)


class MemoryDialog(QDialog):
    """Keep one character and its draft fixed until the dialog is dismissed."""

    def __init__(self, controller, character_id, character_name, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.character_id = character_id
        self.conversation_id = controller.snapshot.selected if controller.snapshot is not None else ""
        self._notes = ()
        self._results = ()
        self._editing_note = None
        self._original = ("", "", True)
        self._pending_operation = None
        self._pending_note_id = None
        self._filling = False
        self._connected = True
        self._search_valid = False
        self.setWindowTitle("記憶・過去の会話 — " + character_name)
        self.setWindowModality(Qt.WindowModal)
        available = self.screen().availableGeometry()
        self.resize(min(900, max(320, available.width()-40)),
                    min(780, max(400, available.height()-60)))
        layout = QVBoxLayout(self)
        selected = next((item for item in controller.snapshot.conversations
            if item.id == self.conversation_id), None) if controller.snapshot is not None else None
        self.character_label = QLabel("対象キャラクター：" + character_name +
            (" ／ " + getattr(selected, "title", "") if selected is not None else ""))
        self.character_label.setTextFormat(Qt.PlainText)
        self.character_label.setWordWrap(True)
        layout.addWidget(self.character_label)
        self.memory_enabled = QCheckBox("登録メモを会話で使う")
        self.memory_enabled.setAccessibleName("登録メモを会話で使う")
        self.memory_auto_search = QCheckBox("関連する過去会話を自動検索")
        self.memory_auto_search.setAccessibleName("関連する過去会話を自動検索")
        self.memory_enabled.toggled.connect(self._set_enabled)
        self.memory_auto_search.toggled.connect(self._set_auto_search)
        layout.addWidget(self.memory_enabled)
        layout.addWidget(self.memory_auto_search)
        self.scope_label = QLabel()
        self.scope_label.setWordWrap(True)
        self.scope_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.scope_label)
        policy = QLabel("会話からメモを自動登録しません。メモの変更は「メモを保存」で保存します。"
            "利用・自動検索のチェックと選択した過去会話は、この起動中の設定です。")
        policy.setWordWrap(True)
        layout.addWidget(policy)
        self.tabs = QTabWidget()
        self.tabs.setAccessibleName("記憶の編集と過去会話検索")
        self._build_notes_tab()
        self._build_history_tab()
        layout.addWidget(self.tabs, 1)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        self.status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.status.setAccessibleName("記憶の処理状態")
        layout.addWidget(self.status)
        self.close_button = QPushButton("閉じる")
        self.close_button.clicked.connect(self.reject)
        layout.addWidget(self.close_button)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
        controller.memory_completed.connect(self._memory_completed)
        controller.memory_changed.connect(self._refresh_state)
        controller.changed.connect(self._refresh_state)
        self.finished.connect(self._disconnect)
        self._refresh_state()
        self._submit("list", lambda: controller.memory_list(character_id))

    def _build_notes_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        self.notes_hint = QLabel("このキャラクター専用のメモです。最大64件、件名256 bytes・本文4,096 bytes（UTF-8）。"
                      "有効にして保存したメモを会話で使います。")
        self.notes_hint.setWordWrap(True)
        layout.addWidget(self.notes_hint)
        split = QSplitter(Qt.Horizontal)
        self.notes_list = QListWidget()
        self.notes_list.setAccessibleName("登録メモ一覧")
        self.notes_list.currentRowChanged.connect(self._select_note)
        split.addWidget(self.notes_list)
        editor = QWidget()
        form = QFormLayout(editor)
        self.note_title = QLineEdit()
        self.note_title.setAccessibleName("メモの件名")
        self.note_body = QPlainTextEdit()
        self.note_body.setAccessibleName("メモの本文")
        self.note_body.setPlaceholderText("このキャラクターとの会話で覚えておいてほしい内容を入力します。")
        self.note_enabled = QCheckBox("このメモを有効にする")
        self.note_enabled.setChecked(True)
        self.note_enabled.setAccessibleName("このメモを有効にする")
        self.note_title.textChanged.connect(self._draft_changed)
        self.note_body.textChanged.connect(self._draft_changed)
        self.note_enabled.toggled.connect(self._draft_changed)
        self.note_details = QLabel("新しいメモ")
        self.note_details.setWordWrap(True)
        self.draft_label = QLabel()
        self.draft_label.setWordWrap(True)
        form.addRow("件名（任意）", self.note_title)
        form.addRow("本文", self.note_body)
        form.addRow(self.note_enabled)
        form.addRow(self.note_details)
        form.addRow(self.draft_label)
        self.revert_note_button = QPushButton("編集中の変更を取り消す")
        self.revert_note_button.clicked.connect(self.revert_note)
        form.addRow(self.revert_note_button)
        split.addWidget(editor)
        split.setStretchFactor(1, 2)
        layout.addWidget(split, 1)
        buttons = QHBoxLayout()
        self.new_note_button = QPushButton("新しいメモ")
        self.save_note_button = QPushButton("メモを保存")
        self.delete_note_button = QPushButton("メモを削除")
        self.refresh_notes_button = QPushButton("一覧を再読込")
        self.new_note_button.clicked.connect(self.new_note)
        self.save_note_button.clicked.connect(self.save_note)
        self.delete_note_button.clicked.connect(self.delete_note)
        self.refresh_notes_button.clicked.connect(self.refresh_notes)
        for button in (self.new_note_button, self.save_note_button,
                       self.delete_note_button, self.refresh_notes_button):
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self.tabs.addTab(tab, "登録メモ")

    def _build_history_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        hint = QLabel("このキャラクターのメイン・サブ・旧会話から保存済み成功往復を明示検索します。"
                      "直近200往復から最大5件、入力・返答それぞれ最大2,048 bytesの抜粋です。"
                      "検索だけでは送信しません。選択した参照は今の会話の次の送信1回だけに使います。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        search = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setAccessibleName("過去会話の検索語")
        self.search_edit.setPlaceholderText("検索語を入力（UTF-8で256 bytesまで）")
        self.search_button = QPushButton("保存済み会話を検索")
        self.search_button.clicked.connect(self.search_history)
        self.search_edit.returnPressed.connect(self.search_history)
        search.addWidget(self.search_edit, 1)
        search.addWidget(self.search_button)
        layout.addLayout(search)
        self.search_label = QLabel("検索はまだ行っていません。")
        self.search_label.setWordWrap(True)
        self.search_label.setTextFormat(Qt.PlainText)
        layout.addWidget(self.search_label)
        split = QSplitter(Qt.Horizontal)
        self.results_list = QListWidget()
        self.results_list.setAccessibleName("保存済み成功会話の検索結果")
        self.results_list.currentRowChanged.connect(self._show_reference)
        self.results_list.itemChanged.connect(self._reference_checked)
        split.addWidget(self.results_list)
        preview = QWidget()
        column = QVBoxLayout(preview)
        self.reference_source = QLabel("結果を選ぶと会話の抜粋を表示します。")
        self.reference_source.setTextFormat(Qt.PlainText)
        self.reference_source.setWordWrap(True)
        self.reference_source.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.reference_preview = QPlainTextEdit()
        self.reference_preview.setReadOnly(True)
        self.reference_preview.setAccessibleName("選択した過去会話の出典と抜粋")
        column.addWidget(self.reference_source)
        column.addWidget(self.reference_preview, 1)
        split.addWidget(preview)
        split.setStretchFactor(1, 2)
        layout.addWidget(split, 1)
        self.selection_label = QLabel()
        self.selection_label.setWordWrap(True)
        layout.addWidget(self.selection_label)
        actions = QHBoxLayout()
        self.apply_references_button = QPushButton("選択した会話を次の会話で参照")
        self.apply_references_button.clicked.connect(self.apply_references)
        self.clear_references_button = QPushButton("次の会話の参照を解除")
        self.clear_references_button.clicked.connect(self.clear_references)
        actions.addWidget(self.apply_references_button)
        actions.addWidget(self.clear_references_button)
        layout.addLayout(actions)
        self.tabs.addTab(tab, "過去の会話")

    @staticmethod
    def _date(value):
        try:
            return datetime.fromtimestamp(value / 1_000_000).strftime("%Y-%m-%d %H:%M")
        except (TypeError, ValueError, OSError, OverflowError):
            return "日時不明"

    def _same_character(self):
        snapshot = self.controller.snapshot
        return bool(snapshot is not None and any(item.id == snapshot.selected == self.conversation_id
            and item.character_id == self.character_id for item in snapshot.conversations))

    def _editable(self):
        return self._allowed() and bool(getattr(self.controller, "memory_can_edit", True))

    def _allowed(self):
        c = self.controller
        return bool(self._same_character() and c.idle_boundary()
                    and not c.shutdown_unconfirmed and not c.memory_busy
                    and self._pending_operation is None)

    def _values(self):
        return self.note_title.text(), self.note_body.toPlainText(), self.note_enabled.isChecked()

    @property
    def dirty(self):
        return self._values() != self._original

    def _draft_changed(self, *_):
        if not self._filling:
            self._refresh_state()

    def _confirm_discard(self):
        return not self.dirty or QMessageBox.question(self, "未保存のメモ",
            "編集中のメモは保存されていません。変更を破棄して続行しますか？") == QMessageBox.Yes

    def _fill_note(self, note):
        self._filling = True
        self._editing_note = note
        self._original = (note.title, note.body, note.enabled) if note is not None else ("", "", True)
        self.note_title.setText(self._original[0])
        self.note_body.setPlainText(self._original[1])
        self.note_enabled.setChecked(self._original[2])
        self.note_details.setText("更新日時：" + self._date(note.updated_at_us)
                                  if note is not None else "新しいメモ")
        self._filling = False
        self._refresh_state()

    def _fill_notes_list(self):
        selected_id = self._editing_note.id if self._editing_note is not None else None
        self.notes_list.blockSignals(True)
        self.notes_list.clear()
        selected_row = -1
        for row, note in enumerate(self._notes):
            title = note.title or note.body.splitlines()[0]
            item = QListWidgetItem(("有効" if note.enabled else "無効") + " — " + title)
            item.setData(Qt.UserRole, note.id)
            self.notes_list.addItem(item)
            if note.id == selected_id:
                selected_row = row
        self.notes_list.setCurrentRow(selected_row)
        self.notes_list.blockSignals(False)

    def _select_note(self, row):
        if self._filling:
            return
        note = self._notes[row] if 0 <= row < len(self._notes) else None
        if note is self._editing_note:
            return
        if not self._allowed() or not self._confirm_discard():
            self._fill_notes_list()
            return
        self._fill_note(note)

    def new_note(self):
        if not self._editable() or not self._confirm_discard():
            return False
        self._fill_note(None)
        self._fill_notes_list()
        self.note_body.setFocus()
        return True

    def revert_note(self):
        if not self._editable() or not self.dirty or not self._confirm_discard():
            return False
        note_id = self._editing_note.id if self._editing_note is not None else None
        latest = next((note for note in self._notes if note.id == note_id), None)
        self._fill_note(latest)
        self._fill_notes_list()
        return True

    def _submit(self, operation, action):
        if not self._allowed():
            return False
        self._pending_operation = operation
        self._pending_note_id = self._editing_note.id if self._editing_note is not None else None
        self.status.setText("保存結果を確認しています。" if operation in ("save", "delete") else "読み込んでいます。")
        self._refresh_state()
        if action():
            return True
        self._pending_operation = None
        self._pending_note_id = None
        self.status.setText(self.controller.memory_notice or "処理を開始できません。保存・会話の状態を確認してください。")
        self._refresh_state()
        return False

    def refresh_notes(self):
        return self._submit("list", lambda: self.controller.memory_list(self.character_id))

    def save_note(self):
        if not self._editable() or not self.dirty:
            return False
        title, body, enabled = self._values()
        try:
            valid = bool(body.strip()) and len(title.encode("utf-8")) <= 256 and len(body.encode("utf-8")) <= 4096
        except UnicodeError:
            valid = False
        if not valid:
            self.status.setText("本文を入力し、件名256 bytes・本文4,096 bytes（UTF-8）の上限内にしてください。入力は保持しています。")
            return False
        note = self._editing_note
        return self._submit("save", lambda: self.controller.memory_save(self.character_id,
            note_id=note.id if note is not None else None,
            expected_revision=note.revision if note is not None else None,
            title=title, body=body, enabled=enabled))

    def delete_note(self):
        if not self._editable() or self._editing_note is None:
            return False
        if QMessageBox.question(self, "メモの削除",
                "このメモを削除します。編集中の変更も破棄されます。削除しますか？") != QMessageBox.Yes:
            return False
        note = self._editing_note
        return self._submit("delete", lambda: self.controller.memory_delete(
            self.character_id, note.id, note.revision))

    def search_history(self):
        if not self._allowed():
            return False
        query = self.search_edit.text()
        try:
            valid = bool(query.strip()) and len(query.encode("utf-8")) <= 256
        except UnicodeError:
            valid = False
        if not valid:
            self.status.setText("検索語を入力し、256 bytes（UTF-8）以内にしてください。")
            return False
        self._search_valid = False
        return self._submit("search", lambda: self.controller.memory_search(self.character_id, query))

    def _fill_results(self, result):
        self._results = tuple(result.references)
        self._search_valid = True
        self.results_list.blockSignals(True)
        self.results_list.clear()
        for reference in self._results:
            item = QListWidgetItem(self._date(reference.accepted_at_us) + " — " + reference.conversation_title)
            item.setData(Qt.UserRole, reference.turn_id)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Unchecked)
            self.results_list.addItem(item)
        self.results_list.blockSignals(False)
        self.search_label.setText("検索結果：" + result.query + " ／ " + str(len(self._results)) +
                                  "件（調べた成功会話 " + str(result.scanned) + "往復）")
        self.reference_preview.clear()
        self.reference_source.setText("結果を選ぶと会話の抜粋を表示します。")
        if self._results:
            self.results_list.setCurrentRow(0)
        self._refresh_state()

    def _show_reference(self, row):
        if not 0 <= row < len(self._results):
            return
        item = self._results[row]
        self.reference_source.setText("出典：" + item.conversation_title + " ／ " +
            self._date(item.accepted_at_us) + " ／ " + str(item.seq) + "往復目" +
            ("\n長い会話のため一部を抜粋しています。" if item.truncated else "") +
            ("\n一致語：" + "、".join(item.matched_terms) if getattr(item, "matched_terms", ()) else ""))
        self.reference_preview.setPlainText("あなた\n" + item.user + "\n\nキャラクター\n" + item.assistant)

    def _checked_ids(self):
        return tuple(self.results_list.item(row).data(Qt.UserRole)
            for row in range(self.results_list.count())
            if self.results_list.item(row).checkState() == Qt.Checked)

    def _reference_checked(self, *_):
        self._refresh_state()

    def apply_references(self):
        ids = self._checked_ids()
        if not self._allowed() or not self._search_valid or not ids:
            return False
        ok = self.controller.memory_apply(self.character_id, ids)
        self.status.setText("選択した会話を次の1回の送信で参照します。メモには登録されません。" if ok else
                            self.controller.memory_notice or "参照を適用できません。もう一度検索してください。")
        self._refresh_state()
        return bool(ok)

    def clear_references(self):
        if not self._allowed():
            return False
        ok = self.controller.memory_clear_references(self.character_id)
        self.status.setText("次の会話の手動参照を解除しました。" if ok else
                            self.controller.memory_notice or "参照を解除できません。")
        self._refresh_state()
        return bool(ok)

    def _set_enabled(self, enabled):
        if self._filling:
            return
        if self._allowed():
            self.controller.set_memory_enabled(enabled)
        self._refresh_state()

    def _set_auto_search(self, enabled):
        if self._filling:
            return
        if self._allowed():
            self.controller.set_memory_auto_search(enabled)
        self._refresh_state()

    def _memory_completed(self, operation, result):
        if operation != self._pending_operation:
            return
        if (not self._same_character() or self.controller.memory_character_id != self.character_id
                or getattr(self.controller, "memory_conversation_id", self.conversation_id) != self.conversation_id
                or (getattr(result, "conversation_id", "") not in ("", self.conversation_id))):
            self._pending_operation = None
            self._pending_note_id = None
            self.status.setText("対象の異なる読込結果は反映しません。入力を保持しています。一覧を再読込してください。")
            self._refresh_state()
            return
        self._pending_operation = None
        if operation == "list":
            if result.available and result.character_id == self.character_id:
                self._notes = tuple(result.notes)
                if not self.dirty and self._editing_note is not None:
                    latest = next((note for note in self._notes if note.id == self._editing_note.id), None)
                    self._fill_note(latest)
                self._fill_notes_list()
                self.status.setText("登録メモを読み込みました。" +
                    ("編集中の入力は保持しています。戻す場合は「編集中の変更を取り消す」を選びます。" if self.dirty else ""))
            else:
                self.status.setText("登録メモを読み込めません。編集中の入力は保持しています。")
        elif operation in ("save", "delete"):
            if result.outcome == "committed":
                if (operation == "save" and result.note is not None
                        and result.note.character_id == self.character_id):
                    exists = any(note.id == result.note.id for note in self._notes)
                    self._notes = tuple(result.note if note.id == result.note.id else note for note in self._notes)
                    if not exists:
                        self._notes += (result.note,)
                    self._fill_note(result.note)
                    self.status.setText("メモを保存しました。次の会話から設定に従って使います。")
                elif operation == "delete":
                    self._notes = tuple(note for note in self._notes if note.id != self._pending_note_id)
                    self._fill_note(None)
                    self.status.setText("メモを削除しました。")
                else:
                    self.status.setText("保存結果を確認できません。入力を保持しています。一覧を再読込してください。")
                self._fill_notes_list()
            else:
                messages = {
                    "conflict": "別の変更があるため保存・削除できません。一覧を再読込して内容を確認してください。",
                    "unknown": "保存結果を確認できません。入力を保持しています。一覧を再読込し、結果を確認してください。",
                    "duplicate": "同じ内容のメモが登録されています。入力を保持しています。",
                    "limit": "メモの件数または容量の上限を超えています。入力を保持しています。",
                    "invalid": "メモの内容を保存できません。入力と容量の上限を確認してください。",
                }
                self.status.setText(messages.get(result.outcome,
                    "保存・削除できません。入力を保持しています。保存先の状態を確認してください。"))
        elif operation == "search":
            if result.available and result.character_id == self.character_id:
                self._fill_results(result)
                self.status.setText("参照する会話にチェックを付け、「次の会話で参照」で適用します。")
            else:
                self.status.setText("過去会話を検索できません。前回の結果は新たに適用できません。")
        self._pending_note_id = None
        self._refresh_state()

    def _refresh_state(self, *_):
        allowed = self._allowed()
        editable = self._editable()
        self.notes_hint.setText(
            "メイン会話で管理する記憶メモです。最大64件、件名256 bytes・本文4,096 bytes（UTF-8）。"
            "有効にして保存したメモを会話で使います。"
            if bool(getattr(self.controller, "memory_can_edit", True)) else
            "メインの記憶メモを参照しています。この会話では編集できません。"
            "編集する場合はこの画面を閉じ、メイン会話を開いて記憶を編集してください。"
            "サブ・旧会話だけの独自メモは今回未対応です。")
        self.memory_enabled.blockSignals(True)
        self.memory_auto_search.blockSignals(True)
        self.memory_enabled.setChecked(self.controller.memory_enabled)
        self.memory_auto_search.setChecked(self.controller.memory_auto_search)
        self.memory_enabled.blockSignals(False)
        self.memory_auto_search.blockSignals(False)
        self.memory_enabled.setEnabled(allowed)
        self.memory_auto_search.setEnabled(allowed)
        self.note_title.setReadOnly(not editable)
        self.note_body.setReadOnly(not editable)
        self.note_enabled.setEnabled(editable)
        self.notes_list.setEnabled(allowed)
        self.new_note_button.setEnabled(editable)
        self.save_note_button.setEnabled(editable and self.dirty)
        self.revert_note_button.setEnabled(editable and self.dirty)
        self.delete_note_button.setEnabled(editable and self._editing_note is not None)
        self.refresh_notes_button.setEnabled(allowed)
        self.search_edit.setReadOnly(not allowed)
        self.search_button.setEnabled(allowed)
        self.results_list.setEnabled(allowed)
        checked = len(self._checked_ids())
        applied = len(self.controller.memory_selected_ids) if self._same_character() else 0
        self.apply_references_button.setEnabled(allowed and self._search_valid and bool(checked))
        self.clear_references_button.setEnabled(allowed and bool(applied))
        self.selection_label.setText("結果のチェック：" + str(checked) + "件 ／ 次の1回に適用済み：" + str(applied) +
                                    "件。チェックだけでは適用されません。")
        self.draft_label.setText("未保存の変更があります。" if self.dirty else "保存済みの内容と一致しています。" if self._editing_note else "新しいメモを入力できます。")
        self.scope_label.setText("会話に渡す内容：" +
            ("有効な登録メモ" if self.controller.memory_enabled else "登録メモは使わない") +
            " ／ 選択済み過去会話 " + str(applied) + "件（次の1回だけ）" +
            (" ／ 保存済み成功会話を自動検索して追加（メインは自身、サブは自身とメイン、旧会話は自身だけ）"
             if self.controller.memory_auto_search else " ／ 自動検索なし") +
            "。記憶と過去会話は出典を含め合計8,192 bytes（UTF-8）まで、過去会話は最大5件です。"
            "LLM設定の入力上限によりさらに減る場合があります。OpenAI接続では外部送信され、使用量や料金が不明でも、無料とは限りません。")
        if not self._same_character():
            self.status.setText("選択中のキャラクターが変わりました。編集中の入力は保持しています。閉じて対象を確認してください。")
        elif self.controller.closing:
            self.status.setText("終了処理中です。編集中の入力は保持しています。")
        self.close_button.setEnabled(self._pending_operation is None and not self.controller.memory_busy)

    def _can_close(self):
        if self._pending_operation is not None or self.controller.memory_busy:
            self.status.setText("保存・読込結果の確認中です。完了するまでお待ちください。")
            return False
        return self._confirm_discard()

    def request_close(self):
        if not self._can_close():
            return False
        super().reject()
        return True

    def reject(self):
        self.request_close()

    def closeEvent(self, event):
        if self.request_close():
            event.accept()
        else:
            event.ignore()

    def _disconnect(self, *_):
        if not self._connected:
            return
        self._connected = False
        self.controller.memory_completed.disconnect(self._memory_completed)
        self.controller.memory_changed.disconnect(self._refresh_state)
        self.controller.changed.disconnect(self._refresh_state)
