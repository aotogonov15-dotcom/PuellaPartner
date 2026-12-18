"""Optional character-chat presentation for the normal conversation page."""

from html import escape

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QTextCursor, QTextOption
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSplitter,
                              QTextBrowser, QVBoxLayout, QWidget)


CHARACTER_CHAT_STYLE = """
QWidget#characterChatPage { background-color: #f6f1f5; color: #39283a; }
QWidget#characterChatHeader {
    background-color: #3b2944;
    border-radius: 16px;
}
QLabel#characterChatAvatar {
    background-color: #efd9e8;
    border-radius: 23px;
    color: #4d2d47;
    font-size: 23px;
    font-weight: bold;
}
QLabel#characterChatName { color: #fff7fc; font-size: 23px; font-weight: bold; }
QLabel#characterChatContext { color: #efdfeb; font-size: 12px; }
QGroupBox#conversationPicker {
    border: 1px solid #e3d7e1;
    border-radius: 9px;
    margin-top: 8px;
    padding-top: 5px;
}
QGroupBox#conversationPicker::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 4px;
    color: #674c64;
}
QLabel#characterChatWarning {
    background-color: #f9e8da;
    border-radius: 6px;
    color: #523227;
    padding: 4px 8px;
}
QPushButton#characterChatDetails {
    background-color: #594465;
    border: 1px solid #9b7c9a;
    border-radius: 8px;
    color: #fff7fc;
    padding: 7px 12px;
}
QPushButton#characterChatDetails:hover, QPushButton#characterChatDetails:checked {
    background-color: #715473;
}
QTextBrowser#characterChatTranscript {
    background-color: #fcf8fa;
    border: 1px solid #e6dbe5;
    border-radius: 12px;
    color: #39283a;
    selection-background-color: #704968;
    selection-color: #ffffff;
}
QPlainTextEdit#characterChatEditor {
    background-color: #fffdfd;
    border: 1px solid #c7b5c5;
    border-radius: 9px;
    color: #39283a;
    font-size: 14px;
    padding: 5px;
}
QPlainTextEdit#characterChatEditor:focus { border-color: #815579; }
QPushButton#characterChatSend {
    background-color: #68435f;
    border: 1px solid #68435f;
    border-radius: 8px;
    color: #fff9fe;
    font-weight: bold;
    padding: 6px 16px;
}
QPushButton#characterChatSend:hover { background-color: #835877; }
QPushButton#characterChatSend:disabled {
    background-color: #e6dce5;
    border-color: #ded2dd;
    color: #625565;
}
QPushButton#characterChatSend:focus, QPushButton#characterChatDetails:focus { border: 2px solid #c396bc; }
"""

_TURN_STATUS = {
    "PENDING": "返答待ち", "SUCCEEDED": "", "CANCELLED": "中断", "INTERRUPTED": "中断",
    "FAILED": "失敗", "REJECTED": "未受付",
}


def _bubble(label, text, *, own=False, pending=False):
    align, width, background = ("right", 67, "#ecdcea") if own else ("left", 76, "#ffffff")
    if pending:
        background = "#f6eef4"
    return (
        f'<table align="{align}" width="{width}%" cellspacing="0" cellpadding="9" '
        f'bgcolor="{background}"><tr><td>'
        f'<p style="margin:0; font-size:10pt; font-weight:bold; color:#674c64;">{escape(label)}</p>'
        f'<p style="margin:5px 0 0; white-space:pre-wrap;">{escape(text)}</p>'
        '</td></tr></table><p style="font-size:5pt; margin:0;">&nbsp;</p>'
    )


def _scene_message(label, text, *, own=False, pending=False):
    name_color = "#f1bac8" if own else "#ffd9ae"
    body_color = "#e7d7e2" if pending else "#fff4f0"
    return (
        '<table align="left" width="100%" cellspacing="0" cellpadding="4"><tr><td>'
        f'<p style="margin:0; font-size:10pt; font-weight:bold; color:{name_color};">{escape(label)}</p>'
        f'<p style="margin:4px 0 0; white-space:pre-wrap; color:{body_color};">{escape(text)}</p>'
        '</td></tr></table><p style="font-size:6pt; margin:0;">&nbsp;</p>'
    )


class CharacterChatView:
    """Renders the existing snapshot. The normal window owns all controls and actions."""

    def __init__(self, *, incremental=False):
        self.header = QWidget()
        self.header.setObjectName("characterChatHeader")
        row = QHBoxLayout(self.header)
        row.setContentsMargins(14, 10, 14, 10)
        row.setSpacing(12)
        self.avatar = QLabel()
        self.avatar.setObjectName("characterChatAvatar")
        self.avatar.setTextFormat(Qt.PlainText)
        self.avatar.setAlignment(Qt.AlignCenter)
        self.avatar.setFixedSize(46, 46)
        row.addWidget(self.avatar)
        identity = QVBoxLayout()
        identity.setSpacing(0)
        self.name = QLabel()
        self.name.setObjectName("characterChatName")
        self.name.setTextFormat(Qt.PlainText)
        self.name.setWordWrap(True)
        identity.addWidget(self.name)
        self.context = QLabel()
        self.context.setObjectName("characterChatContext")
        self.context.setTextFormat(Qt.PlainText)
        self.context.setWordWrap(True)
        identity.addWidget(self.context)
        row.addLayout(identity, 1)
        self.details_button = QPushButton("接続・音声")
        self.details_button.setObjectName("characterChatDetails")
        self.details_button.setCheckable(True)
        self.details_button.setAccessibleDescription("接続先・音声・保存場所の詳細を表示します。")
        row.addWidget(self.details_button)

        self.details_area = QScrollArea()
        self.details_area.setWidgetResizable(True)
        self.details_area.setFrameShape(QFrame.NoFrame)
        self.details_area.setMaximumHeight(180)
        self.details_area.setAccessibleName("接続・音声の詳細")

        self.transcript = _LabTranscript() if incremental else QTextBrowser()
        self.transcript.setObjectName("characterChatTranscript")
        self.transcript.setAccessibleName("会話履歴・キャラビュー")
        self.transcript.setOpenLinks(False)
        self.transcript.setOpenExternalLinks(False)
        self.transcript.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.transcript.document().setDocumentMargin(14)
        self.stage = None
        self._rendered = None
        self._incremental = incremental
        self._scene = False
        self._rows = []
        self._row_offsets = [0]

    def attach_avatar(self, avatar):
        self.stage = _AvatarStage(avatar, self.transcript)
        return self.stage

    def set_scene(self, enabled):
        self._scene = enabled
        if self._rows:
            self._update_tail(self._rows, True, restyle=True)

    def update(self, *, character, context, snapshot, partial, saving=False):
        self.avatar.setText(character[:1])
        self.name.setText(character)
        self.context.setText(context)
        current = (character, snapshot.selected if snapshot else None,
                   snapshot.turns if snapshot else (), partial, saving)
        if self._rendered == current:
            return
        same_owner = self._rendered is not None and current[:2] == self._rendered[:2]
        self._rendered = current
        self._has_conversation = bool(snapshot and snapshot.selected)
        messages = []
        if snapshot:
            for turn in snapshot.turns:
                status = _TURN_STATUS.get(turn.status, turn.status)
                label = ("あなた ／ " + status) if status else "あなた"
                messages.append((label, turn.user, True, False))
                if turn.assistant is not None:
                    messages.append((character, turn.assistant, False, False))
        if partial:
            progress = "保存中・未保存" if saving else "生成中・未保存"
            messages.append((character + " ／ " + progress, partial, False, True))
        if not messages:
            messages.append(None)
        if self._incremental:
            self._update_tail(messages, same_owner)
            return
        self.transcript.setHtml('<body style="font-size:11pt; color:#39283a;">' +
                                "".join(self._row_html(row) for row in messages) + "</body>")
        bar = self.transcript.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _row_html(self, row):
        if row is None:
            color = "#eee1e6" if self._scene else "#685668"
            if self._incremental:
                if self._has_conversation:
                    title = "最初のひとこと"
                    detail = "下の入力欄にメッセージを書いて、Enter で送信します。"
                else:
                    title = "会話を始めよう"
                    detail = "キャラクターを選んで「メイン会話を作成」を押してください。"
                return (f'<p style="font-size:14pt; font-weight:bold; color:{color}">{title}</p>'
                        f'<p style="font-size:10pt; color:{color}">{detail}</p>')
            return f'<p style="color:{color};">まだメッセージはありません。</p>'
        label, text, own, pending = row
        format_row = _scene_message if self._scene else _bubble
        return format_row(label, text, own=own, pending=pending)

    def _update_tail(self, messages, same_owner, *, restyle=False):
        first = 0
        if same_owner and not restyle:
            for previous, current in zip(self._rows, messages):
                if previous != current:
                    break
                first += 1
        if first == len(self._rows) == len(messages):
            return
        bar = self.transcript.verticalScrollBar()
        at_bottom = not same_owner or self.transcript.following_latest
        position = bar.value()
        cursor = QTextCursor(self.transcript.document())
        cursor.beginEditBlock()
        cursor.setPosition(self._row_offsets[first])
        cursor.movePosition(QTextCursor.End, QTextCursor.KeepAnchor)
        cursor.removeSelectedText()
        del self._row_offsets[first + 1:]
        for row in messages[first:]:
            cursor.insertHtml('<body style="font-size:11pt; color:#39283a;">' + self._row_html(row) + "</body>")
            self._row_offsets.append(cursor.position())
        cursor.endEditBlock()
        self._rows = messages
        if at_bottom:
            self.transcript.show_latest()
        else:
            self.transcript.restore_position(position)


class _LabTranscript(QTextBrowser):
    """Follow a changing text layout until the reader scrolls away."""

    def __init__(self):
        super().__init__()
        self.following_latest = True
        self._scroll_timer = QTimer(self, singleShot=True)
        self._scroll_timer.timeout.connect(self._scroll_to_end)
        bar = self.verticalScrollBar()
        self._last_value = bar.value()
        bar.rangeChanged.connect(self._layout_changed)
        bar.valueChanged.connect(self._value_changed)
        bar.actionTriggered.connect(self._scroll_action)

    def showEvent(self, event):
        super().showEvent(event)
        if not event.spontaneous():
            self.show_latest()

    def resizeEvent(self, event):
        follow = self.following_latest
        super().resizeEvent(event)
        if follow:
            self.show_latest()

    def show_latest(self):
        self.following_latest = True
        self._scroll_timer.start(0)
        self._scroll_to_end()

    def restore_position(self, position):
        self._scroll_timer.stop()
        self.verticalScrollBar().setValue(position)
        self._value_changed(self.verticalScrollBar().value())

    def _scroll_to_end(self):
        bar = self.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _layout_changed(self):
        if self.following_latest:
            self._scroll_timer.start(0)

    def _value_changed(self, value):
        previous, self._last_value = self._last_value, value
        at_end = value >= self.verticalScrollBar().maximum() - 1
        if self._scroll_timer.isActive() and not at_end:
            # Touch scrolling and accessibility can move the value directly,
            # without triggering a scrollbar action.
            if value >= previous:
                return
            self._scroll_timer.stop()
        self.following_latest = at_end

    def _scroll_action(self):
        # A scrollbar action precedes valueChanged. A reader's action takes
        # priority over a queued scroll for a document resize.
        self._scroll_timer.stop()
        bar = self.verticalScrollBar()
        self.following_latest = bar.sliderPosition() >= bar.maximum() - 1


class _AvatarStage(QSplitter):
    """Use the available area for the avatar and keep the history readable."""

    def __init__(self, avatar, transcript):
        super().__init__(Qt.Vertical)
        self.setChildrenCollapsible(False)
        self.setAccessibleName("キャラクターと会話履歴")
        self.setHandleWidth(9)
        self._arranged = False
        transcript.setMinimumSize(180, 112)
        self.addWidget(avatar)
        self.addWidget(transcript)
        self.setStretchFactor(0, 2)
        self.setStretchFactor(1, 1)

    def resizeEvent(self, event):
        size = event.size()
        orientation = Qt.Horizontal if size.width() >= 720 else Qt.Vertical
        if not self._arranged or orientation != self.orientation():
            self._arranged = True
            self.setOrientation(orientation)
            extent = size.width() if orientation == Qt.Horizontal else size.height()
            panel = extent // 3
            self.setSizes([extent - panel, panel])
        super().resizeEvent(event)
