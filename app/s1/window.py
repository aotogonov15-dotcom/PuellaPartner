"""Minimal GUI for the isolated S1 path; Enter always edits multiline text."""
import ctypes
import os

from PySide6.QtCore import QAbstractNativeEventFilter, Qt
from PySide6.QtWidgets import (QApplication, QComboBox, QHBoxLayout, QLabel, QMainWindow,
                               QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget)


class SleepFilter(QAbstractNativeEventFilter):
    def __init__(self, controller):
        super().__init__()
        self.controller = controller

    def nativeEventFilter(self, event_type, message):
        if os.name == "nt":
            from ctypes.wintypes import MSG
            native = MSG.from_address(int(message))
            if native.message == 0x0218 and native.wParam in (4, 6, 7, 18):
                # WM_POWERBROADCAST suspend/resume invalidates the old request.
                # This never resends, and is independent of final/stop arbitration.
                self.controller.interrupt_resume()
        return False, 0


class ConversationWindow(QMainWindow):
    def __init__(self, controller):
        super().__init__()
        self.controller = controller
        self.setWindowTitle("Puella Partner — S1 Fake テキスト会話")
        self.resize(780, 760)
        body = QWidget(self)
        layout = QVBoxLayout(body)
        layout.addWidget(QLabel(controller.provider_label + " • テキスト専用 • 合成キャラクター"))
        destination = QLabel("保存場所：" + str(controller.storage.target.database))
        destination.setWordWrap(True)
        destination.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(destination)
        self.conversation_box = QComboBox()
        self.conversation_box.setAccessibleName("会話・キャラクター選択")
        self.conversation_box.currentIndexChanged.connect(self._select)
        layout.addWidget(self.conversation_box)
        self.history = QPlainTextEdit()
        self.history.setReadOnly(True)
        self.history.setAccessibleName("保存済み会話と生成中の返答")
        layout.addWidget(self.history, 4)
        self.unsaved_label = QLabel("未保存の完成返答（異常終了後の保持は保証されません）")
        self.unsaved = QPlainTextEdit()
        self.unsaved.setReadOnly(True)
        self.unsaved.setAccessibleName("未保存の完成返答")
        self.unsaved.setMaximumHeight(140)
        layout.addWidget(self.unsaved_label)
        layout.addWidget(self.unsaved)
        actions = QHBoxLayout()
        self._recovery_actions = actions
        self.copy_button = QPushButton("完成返答をコピー")
        self.copy_button.clicked.connect(self.copy_unsaved)
        self.retry_button = QPushButton("保存し直す / 結果を照合")
        self.retry_button.clicked.connect(controller.retry)
        self.discard_button = QPushButton("未保存の完成返答を破棄")
        self.discard_button.clicked.connect(self._discard)
        for button in (self.copy_button, self.retry_button, self.discard_button):
            actions.addWidget(button)
        layout.addLayout(actions)
        self.editor = QPlainTextEdit()
        self.editor.setAccessibleName("メッセージ入力")
        self.editor.setAccessibleDescription("Enterで改行し、「送信」ボタンで送信します。")
        self.editor.setMaximumHeight(150)
        layout.addWidget(self.editor, 1)
        buttons = QHBoxLayout()
        self._message_actions = buttons
        # Qt paints an empty-document placeholder over uncommitted IME text.
        self.editor_hint = QLabel("Enterで改行")
        self.editor_hint.setBuddy(self.editor)
        buttons.addWidget(self.editor_hint)
        self.send_button = QPushButton("送信")
        self.send_button.clicked.connect(self._send_message)
        self.stop_button = QPushButton("停止")
        self.stop_button.clicked.connect(lambda: controller.stop())
        self.close_button = QPushButton("終了")
        self.close_button.clicked.connect(self.close)
        self.force_button = QPushButton("強制終了（異常終了）")
        self.force_button.clicked.connect(self._force)
        for button in (self.send_button, self.stop_button, self.close_button, self.force_button):
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setAccessibleName("処理状態")
        layout.addWidget(self.status)
        self.setCentralWidget(body)
        controller.changed.connect(self.render)
        controller.accepted.connect(self._accepted)
        controller.closed.connect(self.close)
        self.render()

    def _send_message(self):
        return self.controller.send(self.editor.toPlainText())

    def _accepted(self, text):
        # Edits made while initial persistence was pending remain the next draft.
        if self.editor.toPlainText() == text:
            self.editor.clear()

    def _select(self, index):
        selected = self.conversation_box.itemData(index)
        if selected is not None and not self.controller.switch(selected):
            self.render()

    def copy_unsaved(self):
        if self.controller.unsaved_text is not None:
            QApplication.clipboard().setText(self.controller.unsaved_text)

    def _discard(self):
        if QMessageBox.question(self, "未保存返答の破棄", "完成返答をコピーしたか確認してください。未保存の完成返答だけを破棄します。保存済みユーザー発言は残ります。") == QMessageBox.Yes:
            self.controller.discard()

    def _force(self):
        if self.controller.shutdown_unconfirmed and QMessageBox.question(
                self, "異常終了", "未完了の処理があります。これは正常終了ではありません。未保存の文章を失う可能性があります。強制終了しますか？") == QMessageBox.Yes:
            os._exit(2)

    def _render_conversation_selection(self, snapshot):
        controller = self.controller
        if snapshot:
            self.conversation_box.blockSignals(True)
            self.conversation_box.clear()
            for conversation in snapshot.conversations:
                self.conversation_box.addItem(conversation.title + " [" + conversation.character_id + "]", conversation.id)
            self.conversation_box.setCurrentIndex(self.conversation_box.findData(snapshot.selected))
            self.conversation_box.blockSignals(False)
        self.conversation_box.setEnabled(snapshot is not None and not controller.closing
                                         and controller.state not in ("unsaved", "pending", "failed", "loading"))

    def _stop_available(self):
        return self.controller.active is not None

    def _show_retained_panel(self, retained):
        return retained is not None

    def render(self):
        controller = self.controller
        snapshot = controller.snapshot
        self._render_conversation_selection(snapshot)
        parts = []
        if snapshot:
            labels = {"PENDING": "返答待ち", "SUCCEEDED": "保存済み", "CANCELLED": "中断", "INTERRUPTED": "中断", "FAILED": "失敗", "REJECTED": "未受付"}
            for turn in snapshot.turns:
                parts.append("あなた [" + labels.get(turn.status, turn.status) + "]\n" + turn.user)
                if turn.assistant is not None:
                    parts.append("キャラクター\n" + turn.assistant)
        if controller.partial:
            parts.append("キャラクター [生成中・未保存]\n" + controller.partial)
        text = "\n\n".join(parts)
        if self.history.toPlainText() != text:
            self.history.setPlainText(text)
            self.history.verticalScrollBar().setValue(self.history.verticalScrollBar().maximum())
        retained = controller.unsaved_text
        if self.unsaved.toPlainText() != (retained or ""):
            self.unsaved.setPlainText(retained or "")
        show_retained = self._show_retained_panel(retained)
        self.unsaved.setVisible(show_retained)
        self.unsaved_label.setVisible(show_retained)
        self.copy_button.setEnabled(retained is not None)
        self.discard_button.setEnabled(controller.can_discard)
        self.retry_button.setEnabled(controller._pending is None and (controller.state in ("unsaved", "pending", "closing_unconfirmed") or controller.can_retry_cleanup))
        self.send_button.setEnabled(controller.can_send)
        self.stop_button.setEnabled(self._stop_available())
        self.editor.setReadOnly(controller.closing)
        self.force_button.setVisible(controller.shutdown_unconfirmed)
        self.status.setText(controller.message)

    def closeEvent(self, event):
        if self.controller.state == "closed":
            event.accept()
        else:
            event.ignore()
            self.controller.begin_close()
