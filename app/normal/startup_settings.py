"""Global startup preferences editor; saving never navigates the current view."""
from PySide6.QtWidgets import QComboBox, QLabel, QPushButton, QVBoxLayout, QWidget
from PySide6.QtCore import Qt

from .startup import DESTINATIONS


class StartupSettingsPanel(QWidget):
    def __init__(self, preferences=None, parent=None):
        super().__init__(parent)
        self.preferences = preferences
        self._unconfirmed = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(QLabel("アプリ全体の起動先"))
        self.destination_box = QComboBox()
        self.destination_box.setAccessibleName("アプリ全体の起動先")
        for key, label in DESTINATIONS.items():
            self.destination_box.addItem(label, key)
        layout.addWidget(self.destination_box)
        self.save_button = QPushButton("起動先を保存（次回から）")
        self.save_button.setAutoDefault(False)
        self.save_button.clicked.connect(self.save)
        layout.addWidget(self.save_button)
        self.reload_button = QPushButton("保存済みの起動設定を再読込")
        self.reload_button.setAutoDefault(False)
        self.reload_button.setToolTip("未保存の起動先の選択を破棄し、保存済みの設定を確認します。")
        self.reload_button.clicked.connect(self.reload)
        layout.addWidget(self.reload_button)
        self.message = QLabel()
        self.message.setTextFormat(Qt.PlainText)
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self.note = QLabel("変更は次回起動から適用します。現在のキャラクター・会話は切り替えません。"
                           "有料接続と音声は毎回無効で起動します。")
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        self.refresh()

    def refresh(self):
        p = self.preferences
        destination = p.destination if p is not None else "home"
        self.destination_box.setCurrentIndex(self.destination_box.findData(destination))
        editable = bool(p is not None and p.available and not p.warning)
        self.destination_box.setEnabled(editable)
        self.save_button.setEnabled(editable and not self._unconfirmed)
        self.reload_button.setEnabled(p is not None)
        if p is None:
            self.message.setText("この起動ではアプリ全体の設定を読み書きしません。")
        elif p.warning:
            self.message.setText("起動設定を確認できません。元のファイルは保持しています。"
                                 "手動で会話を開くことはできます。")
        elif not self._unconfirmed:
            self.message.setText("")

    def save(self):
        p = self.preferences
        if p is None or self._unconfirmed:
            return False
        try:
            p.set_destination(self.destination_box.currentData())
        except Exception:
            self._unconfirmed = True
            self.save_button.setEnabled(False)
            self.message.setText("起動先の保存結果を確認できませんでした。選択は保持しています。"
                                 "「保存済みの起動設定を再読込」で確認してください。現在の会話は変更しません。")
            return False
        self.message.setText("起動先を保存しました。次回起動から適用します。現在の会話は変更していません。")
        return True

    def reload(self):
        if self.preferences is None:
            return False
        try:
            self.preferences.reload()
        except Exception:
            self._unconfirmed = True
            self.save_button.setEnabled(False)
            self.message.setText("保存済みの起動設定を確認できませんでした。現在の会話は変更しません。")
            return False
        self._unconfirmed = False
        self.refresh()
        if not self.preferences.warning:
            self.message.setText("保存済みの起動設定を確認しました。現在の会話は変更していません。")
        return not bool(self.preferences.warning)
