"""Manual whole-store backup/restore, without replacing an existing target."""
from concurrent.futures import Future
from pathlib import Path
from threading import Thread
from time import monotonic

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QCheckBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QVBoxLayout)

from .backup import BackupResult, verify_backup, restore_backup
from .data_protection import _MESSAGES, _REASONS


class DataProtectionDialog(QDialog):
    def __init__(self, controller=None, parent=None, *, destination_guard=None):
        super().__init__(parent)
        self.controller = controller
        self._destination_guard = destination_guard
        self.last_result = None
        self._worker = None
        self._future = None
        self._started = None
        self.setWindowTitle("データのバックアップ・復元")
        self.setWindowModality(Qt.WindowModal)
        available = self.screen().availableGeometry()
        self.resize(min(660, max(320, available.width()-40)), 490)
        layout = QVBoxLayout(self)
        text = QLabel(
            "保存済みの会話履歴・キャラクター設定・記憶メモ・設定・使用量記録を一式で保管します。\n"
            "復元は未作成の新しいフォルダーだけに行います。現在のデータは上書きしません。\n"
            "保存の画面では「ファイル名」欄にフォルダー名を入力し、「保存」を押します。拡張子は不要です。\n"
            "バックアップは暗号化されません。信頼できる別の保存媒体にも保管してください。")
        text.setWordWrap(True)
        layout.addWidget(text)
        scope = QLabel(
            "未送信入力・未保存の設定、APIキー、有料接続の同意、モデル・外部の参照音声、音声キャッシュは含めません。\n"
            "登録した参照音源入りのバックアップを復元すると、その音源も復元先にコピーされます。\n"
            "このアプリの通常会話と、記憶機能追加前の通常データに対応します。"
            "旧経路・未知の形式・破損したデータは自動変換や初期化をしません。")
        scope.setWordWrap(True)
        layout.addWidget(scope)
        self.include_references = QCheckBox("登録した参照音源も含める（WAVをそのまま保存）")
        self.include_references.setVisible(controller is not None)
        layout.addWidget(self.include_references)
        actions = QHBoxLayout()
        self.backup_button = QPushButton("新しくバックアップ")
        self.verify_button = QPushButton("バックアップを検証")
        self.restore_button = QPushButton("新しい保存先に復元")
        for button in (self.backup_button, self.verify_button, self.restore_button):
            actions.addWidget(button)
            button.setAutoDefault(False)
        layout.addLayout(actions)
        self.status = QLabel("会話・保存・音声処理を終了してから操作してください。")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        self.status.setAccessibleName("データ保護の処理状態")
        layout.addWidget(self.status)
        paths = QFormLayout()
        if controller is not None:
            self.current_path = QLineEdit(str(controller.storage.target.root))
            self.current_path.setReadOnly(True)
            self.current_path.end(False)
            self.current_path.setAccessibleName("現在開いている保存先")
            paths.addRow("現在開いている保存先", self.current_path)
        self.result_path_label = QLabel("処理対象の場所")
        self.result_path = QLineEdit()
        self.result_path.setReadOnly(True)
        self.result_path_label.setBuddy(self.result_path)
        paths.addRow(self.result_path_label, self.result_path)
        layout.addLayout(paths)
        self.next_step = QLabel()
        self.next_step.setWordWrap(True)
        layout.addWidget(self.next_step)
        self.copy_restored_button = QPushButton("復元先のパスをコピー")
        self.copy_restored_button.setAutoDefault(False)
        self.copy_restored_button.clicked.connect(self._copy_restored_path)
        layout.addWidget(self.copy_restored_button)
        self.open_button = QPushButton("復元した保存先を開く")
        self.open_button.setAutoDefault(False)
        self.open_button.setVisible(controller is None)
        self.open_button.setEnabled(False)
        self.open_button.clicked.connect(self.accept)
        layout.addWidget(self.open_button)
        self.close_button = QPushButton("閉じる")
        self.close_button.setAutoDefault(False)
        self.close_button.clicked.connect(self.reject)
        layout.addWidget(self.close_button)
        self.backup_button.clicked.connect(self._choose_backup)
        self.verify_button.clicked.connect(self._choose_verify)
        self.restore_button.clicked.connect(self._choose_restore)
        self.timer = QTimer(self)
        self.timer.setInterval(25)
        self.timer.timeout.connect(self._poll)
        if controller is not None:
            controller.protection_completed.connect(self._completed)
            controller.changed.connect(self._refresh)
        self.finished.connect(self._disconnect)
        self._refresh()

    @property
    def busy(self):
        if self.controller is not None:
            return self.controller.protection_busy
        return self._worker is not None

    def _refresh(self):
        allowed = not self.busy and (self.controller is None or self.controller.can_protect_data)
        self.backup_button.setEnabled(allowed and self.controller is not None)
        self.include_references.setEnabled(allowed and self.controller is not None)
        self.verify_button.setEnabled(allowed)
        self.restore_button.setEnabled(allowed)
        self.close_button.setEnabled(not self.busy)
        restored = (allowed and self.last_result is not None and self.last_result.path is not None
            and self.last_result.outcome == "complete" and self.last_result.code == "restore_complete")
        self.copy_restored_button.setVisible(restored)
        self.copy_restored_button.setEnabled(restored)
        self.open_button.setEnabled(restored and self.controller is None)

    def _copy_restored_path(self):
        if self.copy_restored_button.isEnabled():
            self.result_path.selectAll()
            self.result_path.copy()

    def _new_destination(self, title, suggested_path=""):
        path, _ = QFileDialog.getSaveFileName(self, title, suggested_path, "",
            options=QFileDialog.DontConfirmOverwrite)
        return path

    def _choose_backup(self):
        path = self._new_destination("「ファイル名」欄に新しいバックアップフォルダー名を入力（拡張子不要）")
        if path:
            option = (True,) if self.include_references.isChecked() else ()
            self.start("create_backup", path, *option)

    def _choose_verify(self):
        source = QFileDialog.getExistingDirectory(self, "バックアップフォルダーを選択")
        if source:
            self.start("verify_backup", source)

    def _choose_restore(self):
        source = QFileDialog.getExistingDirectory(self, "復元するバックアップフォルダーを選択")
        if not source:
            return
        suggested_path = str(Path(source).parent / "復元した会話")
        destination = self._new_destination(
            "「ファイル名」欄に新しい復元先フォルダー名を入力（拡張子不要）", suggested_path)
        if destination:
            self.start("restore_backup", source, destination)

    def start(self, operation, *paths):
        if self.busy or operation not in ("create_backup", "verify_backup", "restore_backup"):
            return False
        if self.controller is None and operation == "create_backup":
            return False
        if operation in ("create_backup", "restore_backup") and self._destination_guard is not None:
            try:
                self._destination_guard(paths[1] if operation == "restore_backup" else paths[0])
            except Exception:
                self._completed(BackupResult("rejected", "backup_destination_related", None))
                return False
        if self.controller is not None:
            if not self.controller.protect_data(operation, *paths):
                return False
        else:
            future = Future()
            action = verify_backup if operation == "verify_backup" else restore_backup
            def run():
                try:
                    future.set_result(action(*paths))
                except Exception:
                    future.set_result(BackupResult("unknown", "operation_unknown", None))
            self._future = future
            worker = Thread(target=run, name="puella-restore", daemon=False)
            try:
                worker.start()
            except RuntimeError:
                self._future = None
                self._completed(BackupResult("rejected", "backup_worker_unavailable", None))
                return False
            self._worker = worker
        self.last_result = None
        self.result_path_label.setText("処理対象の場所")
        self.result_path.clear()
        self.next_step.clear()
        self.status.setText("データを検証・処理しています。完了まで待ってください。")
        self._started = monotonic()
        self.timer.start()
        self._refresh()
        return True

    def _poll(self):
        if self.controller is None and self._worker is not None:
            if self._future.done() and not self._worker.is_alive():
                self._worker.join(0)
                result = self._future.result()
                self._worker = self._future = None
                self._completed(result)
        if self.busy and self._started is not None and monotonic()-self._started > 10:
            self.status.setText("処理の終了はまだ確認できません。処理担当の帰還を待っています。"
                                "強制終了した場合は出力を成功扱いにしないでください。")

    def _completed(self, result):
        self.timer.stop()
        self.last_result = result
        self.result_path_label.setText("処理対象の場所")
        self.result_path.clear()
        self.next_step.clear()
        if result.path is not None:
            self.result_path.setText(str(result.path))
            self.result_path.end(False)
        if result.outcome == "complete":
            self.status.setText(_MESSAGES.get(result.code, "検証が完了しました。"))
            if result.code in _MESSAGES:
                self.status.setText(self.status.text() + f"\n参照音源 {result.reference_count}件")
            if result.code == "restore_complete":
                self.result_path_label.setText("新しい復元先")
                if self.controller is None:
                    self.next_step.setText("上の復元先を確認し、「復元した保存先を開く」を押します。")
                else:
                    self.next_step.setText(
                        "この画面を閉じ、会話画面の「終了」を押します。再起動時のホームで"
                        "「別の保存先を開く」を選び、上の新しい復元先を指定します。\n"
                        "「前回の会話を再開」は起動履歴の保存先を開きます。起動先が「ホーム」以外の場合は、"
                        "終了前に「起動先設定」で「ホーム」を保存してください。")
        else:
            self.status.setText({
                "rejected": "処理を拒否しました。破損・非対応の形式や、既に存在する保存先を確認してください。",
                "partial": "処理は完了していません。新しい出力先に途中のファイルが残る場合があります。",
                "unknown": "処理結果を確認できません。出力を成功扱いにしないでください。",
            }.get(result.outcome, "処理結果を確認できません。"))
            if result.code in _REASONS:
                self.status.setText(self.status.text() + "\n" + _REASONS[result.code])
            self.next_step.setText("既存データは上書きしていません。出力先を確認し、自動的に再実行しないでください。")
        self._refresh()

    def request_close(self):
        if self.busy:
            self.status.setText("処理の終了を待っています。完了するまで閉じられません。")
            return False
        super().reject()
        return True

    def reject(self):
        self.request_close()

    def closeEvent(self, event):
        if self.busy:
            event.ignore()
            self.status.setText("処理の終了は未確認です。完了まで待ってください。")
        else:
            super().closeEvent(event)

    def _disconnect(self, *_):
        self.timer.stop()
        if self.controller is not None:
            for signal, slot in ((self.controller.protection_completed, self._completed),
                                 (self.controller.changed, self._refresh)):
                try:
                    signal.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass
