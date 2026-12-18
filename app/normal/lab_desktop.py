"""PuellaLab's desktop identity and bundled, network-free illustration."""
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QIcon, QPainter, QPainterPath, QTransform
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QLabel, QWidget


ART = Path(__file__).with_name("lab_art")

_SHELL = """
QWidget#labShell { background: #f6f3f8; }
QLabel#labBrand { color: #402c50; font: bold 18px "Segoe UI"; margin-right: 10px; }
QWidget#labShell QPushButton[labTool="true"] {
    background: transparent; border: 1px solid transparent;
    color: #574664; border-radius: 7px; padding: 5px 8px;
}
QWidget#labShell QPushButton[labTool="true"]:hover { background: #e8deef; }
QWidget#labShell QPushButton[labTool="true"]:checked { background: #e6daef; color: #4c305d; }
QWidget#labShell QPushButton[labTool="true"]:focus { border-color: #825d98; }
QWidget#labShell QPushButton[labTool="true"]:disabled { color: #93879c; }
"""

LAB_STYLE = """
QWidget#characterChatPage { background: #f6f3f8; }
QWidget#characterChatHeader {
    background: qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #332849,stop:1 #63466b);
}
QLabel#characterChatAvatar { color: #533964; background: #ffdeca; }
QLabel#characterChatContext { color: #fbe9ff; }
QWidget#labTools { background: transparent; }
QWidget#labTools QLabel { color: #705f7c; }
QGroupBox#conversationPicker { color: #453453; border-color: #e1d7e8; }
QGroupBox#conversationPicker QLabel { color: #5b496a; }
QGroupBox#conversationPicker QComboBox { padding: 2px 5px; }
QGroupBox#conversationPicker QPushButton, QPushButton[labAction="true"] {
    background: white; color: #564463; border: 1px solid #ded4e6;
    padding: 4px 10px; border-radius: 7px;
}
QGroupBox#conversationPicker QPushButton:focus, QPushButton[labAction="true"]:focus,
QGroupBox#conversationPicker QPushButton:hover, QPushButton[labAction="true"]:hover {
    border-color: #906aa7;
}
QGroupBox#conversationPicker QPushButton:disabled, QPushButton[labAction="true"]:disabled {
    background: #f1edf5; color: #93889c;
}
QGroupBox#conversationPicker QPushButton#labMain:enabled, QPushButton#characterChatSend:enabled {
    color: white; background: #704c86; border-color: #704c86; font-weight: bold;
}
QGroupBox#conversationPicker QPushButton#labMain:focus, QPushButton#characterChatSend:focus {
    border: 2px solid #d7b5eb;
}
QPlainTextEdit#characterChatEditor, QTextBrowser#characterChatTranscript {
    background: white; color: #39283a; border: 1px solid #ded4e6; border-radius: 14px;
}
QPlainTextEdit#characterChatEditor:focus { border: 1px solid #885c9f; }
"""


def brand_navigation(window, container, bar, buttons):
    icon = QIcon(str(ART / "icon.svg"))
    window.setWindowIcon(icon)
    container.setObjectName("labShell")
    container.setStyleSheet(_SHELL)
    bar.setContentsMargins(12, 6, 10, 2)
    mark = QLabel()
    mark.setPixmap(icon.pixmap(32, 32))
    brand = QLabel("Puella Partner" if window._partner_edition else "PuellaLab")
    brand.setObjectName("labBrand")
    bar.insertWidget(0, mark)
    bar.insertWidget(1, brand)
    for button in buttons:
        button.setProperty("labTool", True)


class Starlight(QWidget):
    """The built-in artwork needs neither a local model nor a WebEngine view."""
    def __init__(self):
        super().__init__()
        self.setAccessibleName("星を抱くうさぎ")
        self.art = QSvgRenderer(str(ART / "starlight.svg"), self)
        self.art.setAspectRatioMode(Qt.IgnoreAspectRatio)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(self.rect()), 15, 15)
        painter.setClipPath(clip)
        # Extend the sky across a wide pane without stretching the character.
        width, height = self.width(), self.height()
        scale = min(height / 560, width / 475)
        for layer in ("skyline", "rabbit", "mist"):
            sx = scale if layer == "rabbit" else max(width / 800, height / 640)
            sy = scale if layer == "rabbit" else height / 600
            transform = QTransform().translate(width / 2, height / 2).scale(sx, sy).translate(-400, -320)
            self.art.render(painter, layer, transform.mapRect(self.art.boundsOnElement(layer)))
