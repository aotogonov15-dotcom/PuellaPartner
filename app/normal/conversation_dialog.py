"""Explicit management of a fixed conversation; no DB or runtime ownership."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QPushButton, QVBoxLayout)


class ConversationManagementDialog(QDialog):
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.target = controller.selected_conversation
        self.setWindowTitle("会話を整理")
        self.setWindowModality(Qt.WindowModal)
        self.resize(560, 430)
        layout = QVBoxLayout(self)
        self.description = QLabel()
        self.description.setTextFormat(Qt.PlainText)
        self.description.setWordWrap(True)
        layout.addWidget(self.description)
        layout.addWidget(QLabel("会話名（1〜80文字、空白のみ・改行は不可）"))
        self.title_edit = QLineEdit(self.target.title if self.target else "")
        self.title_edit.setMaxLength(80)
        self.title_edit.setAccessibleName("新しい会話名")
        layout.addWidget(self.title_edit)
        self.rename_button = QPushButton("会話名を変更")
        self.rename_button.clicked.connect(self.rename)
        layout.addWidget(self.rename_button)
        self.delete_scope = QLabel(
            "サブ／未分類会話の本文全体（表示範囲外も含む）を削除できます。元には戻せません。"
            "必要な場合は先にバックアップを作成してください。\n"
            "独立した記憶メモ・他の会話・既存バックアップ・補助音声は残ります。完全消去の保証ではありません。"
            "メインの削除・交代は今回対応していません。")
        self.delete_scope.setWordWrap(True)
        self.delete_scope.setTextFormat(Qt.PlainText)
        layout.addWidget(self.delete_scope)
        self.delete_button = QPushButton("この会話を削除…")
        self.delete_button.clicked.connect(self.delete)
        layout.addWidget(self.delete_button)
        self.repair_button = QPushButton("選択設定を修復…")
        self.repair_button.clicked.connect(self.repair)
        layout.addWidget(self.repair_button)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        row = QHBoxLayout()
        self.retry_button = QPushButton("保存状態を再確認")
        self.retry_button.clicked.connect(controller.retry)
        row.addWidget(self.retry_button)
        self.close_button = QPushButton("閉じる")
        self.close_button.clicked.connect(self.reject)
        row.addWidget(self.close_button)
        layout.addLayout(row)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
        controller.changed.connect(self._refresh)
        controller.management_finished.connect(self._completed)
        self.finished.connect(self._disconnect)
        self._refresh()

    def _same_target(self):
        return self.target is not None and self.controller._management_target_matches(self.target)

    def _confirm(self, title, text):
        box = QMessageBox(QMessageBox.Warning, title, text, QMessageBox.Yes | QMessageBox.No, self)
        box.setTextFormat(Qt.PlainText)
        box.setDefaultButton(QMessageBox.No)
        box.setEscapeButton(QMessageBox.No)
        return box.exec() == QMessageBox.Yes

    def rename(self):
        if not self._same_target() or not self.controller.can_manage_conversations:
            self.status.setText("選択や保存内容が変わりました。画面を開き直してください。変更していません。")
            return False
        ok = self.controller.rename_conversation(self.title_edit.text(), expected=self.target)
        if not ok:
            self.status.setText("改名を開始できません。会話の選択と保存状態を確認してください。")
        return bool(ok)

    def delete(self):
        c = self.controller
        target = self.target
        if not self._same_target() or not c.can_delete_conversation:
            self.status.setText("削除できません。サブ／未分類会話を選び、生成・保存・音声の停止と終了状態を確認してください。")
            return False
        parent = self.parentWidget()
        draft = parent._draft_text_for(target.id) if hasattr(parent, "_draft_text_for") else ""
        text = ("「" + target.title + "」の保存済み本文を、表示範囲外も含めて削除します。元には戻せません。\n"
                + ("この会話の未送信入力も破棄します。\n" if draft else "")
                + "独立した記憶メモ・他の会話・既存バックアップ・補助音声は残ります。削除しますか？")
        if not self._confirm("会話削除の確認", text):
            return False
        if (not self._same_target() or not c.can_delete_conversation or
                (hasattr(parent, "_draft_text_for") and parent._draft_text_for(target.id) != draft)):
            self.status.setText("選択・入力・保存状態が変わりました。削除していません。もう一度確認してください。")
            return False
        return bool(c.delete_conversation(expected=target))

    def repair(self):
        if not self.controller.can_manage_conversations:
            return False
        if not self._confirm("選択設定の修復",
            "現在のDBで確認できた会話選択を使い、補助的な選択設定を保存し直します。"
            "会話がない場合は補助設定を取り除きます。保存済み本文・記憶は変更しません。続行しますか？"):
            return False
        return bool(self.controller.repair_selection())

    def _refresh(self, *_):
        c = self.controller
        target = self.target
        labels = {"MAIN": "メイン", "SUB": "サブ", "LEGACY": "未分類"}
        if target:
            name = next((name for cid, name, _ in c.characters if cid == target.character_id), target.character_id)
            self.description.setText("キャラクター：" + name + "\n会話：" + target.title + "\n種類：" + labels.get(target.role, "未確認"))
        else:
            self.description.setText("選択中の会話はありません。")
        same = self._same_target()
        idle = c.can_manage_conversations
        self.title_edit.setEnabled(same and idle)
        self.rename_button.setEnabled(same and idle)
        self.delete_button.setEnabled(same and c.can_delete_conversation)
        if target and target.role == "MAIN":
            self.delete_button.setToolTip("メイン削除は未対応です。子のサブ会話と記憶を保つ契約を維持しています。")
        else:
            self.delete_button.setToolTip("生成・保存・音声が動いている場合や終了未確認の場合は削除できません。")
        needed = bool(c.snapshot and getattr(c.snapshot, "selection_repair_needed", False))
        self.repair_button.setVisible(needed)
        self.repair_button.setEnabled(idle and needed)
        self.retry_button.setVisible(c._conversation_unconfirmed)
        self.retry_button.setEnabled(c._conversation_unconfirmed and c._conversation_job is None)
        self.close_button.setEnabled(c._conversation_job is None)
        if c._conversation_job is not None:
            self.status.setText("変更の確定結果を待っています。")
        elif c._conversation_unconfirmed:
            self.status.setText("変更結果は未確認です。再作成・再削除せず、保存状態を再確認してください。")
        elif target is not None and not same:
            self.status.setText("会話の選択または保存内容が変わりました。閉じてから開き直してください。")

    def _completed(self, operation, outcome, target):
        if operation == "repair_selection" or (self.target is not None and target is not None and target.id == self.target.id):
            if outcome == "committed" and operation == "delete_conversation":
                self.accept()
                return
            if outcome == "committed" and operation == "rename_conversation":
                self.target = self.controller.selected_conversation
                if self.target:
                    self.title_edit.setText(self.target.title)
            self.status.setText("変更を確認しました。" if outcome == "committed" else
                "変更は完了しませんでした。入力は保持しています。保存状態を確認してください。")
            self._refresh()

    def request_close(self):
        if self.controller._conversation_job is not None:
            self.status.setText("変更結果を待っています。完了してから閉じてください。")
            return False
        super().reject()
        return True

    def reject(self):
        self.request_close()

    def closeEvent(self, event):
        if self.controller._conversation_job is not None:
            event.ignore()
        else:
            super().closeEvent(event)

    def _disconnect(self, *_):
        try:
            self.controller.changed.disconnect(self._refresh)
            self.controller.management_finished.disconnect(self._completed)
        except RuntimeError:
            pass
