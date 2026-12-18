"""One requested reading of the latest saved reply. Never writes a speech file."""
from PySide6.QtCore import QLocale
from PySide6.QtWidgets import QLabel, QPushButton


def _windows_voice(parent):
    from PySide6.QtTextToSpeech import QTextToSpeech
    engine = QTextToSpeech("sapi", parent)
    if engine.state() == QTextToSpeech.State.Ready:
        japanese = next((locale for locale in engine.availableLocales()
                         if locale.language() == QLocale.Japanese), None)
        if japanese is not None:
            engine.setLocale(japanese)
        engine.setVolume(0.35)
    return engine


class ReplyReader:
    def __init__(self, window, factory=_windows_voice):
        self.window = window
        self.factory = factory
        self.engine = None
        self.owner = None
        self.button = QPushButton("返答を読む")
        self.button.setToolTip("保存済みの最新の返答全文を、この PC の Windows 音声で一度だけ読み上げます。")
        self.button.setProperty("labAction", True)
        self.button.clicked.connect(self.toggle)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.hide()

    def _target(self):
        c = self.window.controller
        if (self.window.page != "conversation" or c.closing or not c.idle_boundary()
                or c.selected_conversation is None or not c.snapshot.turns):
            return None
        last = c.snapshot.turns[-1]
        if last.status == "SUCCEEDED" and last.assistant:
            return c.snapshot.selected, last.id
        return None

    def refresh(self):
        target = self._target()
        if self.owner is not None and target != self.owner:
            self.stop()
        self.button.setEnabled(target is not None)
        self.button.setText("読み上げを停止" if self.owner is not None else "返答を読む")

    def stop(self):
        if self.owner is not None:
            self.owner = None
            self.engine.stop()
        self.status.hide()
        self.button.setText("返答を読む")

    def _state_changed(self, state):
        if state == self.engine.State.Error:
            self._unavailable()
        elif state == self.engine.State.Ready:
            self.owner = None
            self.refresh()

    def _unavailable(self):
        self.owner = None
        self.status.setText("Windows の読み上げ音声を確認できません。テキストで会話を続けられます。")
        self.status.show()
        self.refresh()

    def toggle(self):
        if self.owner is not None:
            self.stop()
            return
        target = self._target()
        if target is None:
            return
        self.status.hide()
        try:
            if self.engine is None:
                self.engine = self.factory(self.window)
                self.engine.stateChanged.connect(self._state_changed)
            if self.engine.state() != self.engine.State.Ready:
                self._unavailable()
                return
            if self._target() != target:
                return
            text = self.window.controller.snapshot.turns[-1].assistant
            # SAPI can auto-detect markup. Treat even model-generated tags as text.
            plain = text.translate(str.maketrans({"<": "＜", ">": "＞", "&": "＆", "\0": " "}))
            self.owner = target
            self.button.setText("読み上げを停止")
            self.engine.say(plain)
        except (ImportError, OSError, RuntimeError, ValueError):
            self._unavailable()
