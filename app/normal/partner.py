"""Puella Partner for Windows. No developer profile or model discovery."""
import sys

from PySide6.QtWidgets import QApplication, QMessageBox

from app.s1.fake import FakeGeneration
from app.s1.window import SleepFilter
from .fixed_store import check_destination, prepare_partner_target
from .startup import default_startup_path
from .controller import NormalController
from .session_runtime import SessionRuntime
from .window import NormalWindow


class DemoReply(FakeGeneration):
    """A handful of offline responses so the first conversation needs no account."""
    def _reply(self):
        text = self.request.user.strip().casefold()
        for hints, reply in (
            (("おはよ", "朝だ"), "おはよう。今日はどんな一日にしたい？"),
            (("おやすみ", "寝る"), "おやすみなさい。明日もここで待ってるね。"),
            (("ただいま", "帰った"), "おかえり。ひと息つこうか。今日はどんな日だった？"),
            (("疲れ", "つかれ", "しんど"), "おつかれさま。今はゆっくり話を聞こうか。"),
            (("ありがと", "thank"), "どういたしまして。またいつでも話しかけてね。"),
            (("うさぎ", "ウサギ", "星"), "あの星、両手でぎゅっと抱えてるね。どんな願いを込めようか？"),
            (("はじめまして", "名前", "自己紹介"), f"こんにちは、{self.request.character_name}です。よろしくね。"),
            (("こんにちは", "こんばんは", "hello"), "来てくれてうれしいな。今日は何を話そうか？"),
        ):
            if any(hint in text for hint in hints):
                return f"「{reply}」"
        return "「うん、聞いてるよ。もう少し詳しく聞かせてくれる？」"


class PartnerController(NormalController):
    @property
    def provider_label(self):
        return "体験モード（定型応答）" if self.mode == "fake" else super().provider_label

    def _generation(self, request):
        return DemoReply(request) if self.mode == "fake" else super()._generation(request)


def check_partner_destination(path):
    ordinary = default_startup_path().parent
    for directory in (ordinary, ordinary.with_name("PuellaPartnerLab"), ordinary.with_name("PuellaPartnerDesktop")):
        check_destination(path, directory)


def main():
    app = QApplication(sys.argv[:1])
    app.setApplicationName("Puella Partner")
    app.setQuitOnLastWindowClosed(False)
    try:
        target = prepare_partner_target()
    except (OSError, ValueError, RuntimeError):
        QMessageBox.warning(None, "Puella Partner", "専用の保存先を開けません。ほかの起動中のウィンドウと保存先を確認してください。")
        return 2
    controller = PartnerController(target, runtime=SessionRuntime(), character_lab=True, parent=app)
    sleep_filter = SleepFilter(controller)
    app.installNativeEventFilter(sleep_filter)
    controller.closed.connect(app.quit)
    window = NormalWindow(controller, data_destination_guard=check_partner_destination,
                          character_lab=True, partner_edition=True)
    window.show()
    try:
        return app.exec()
    finally:
        app.removeNativeEventFilter(sleep_filter)


if __name__ == "__main__":
    raise SystemExit(main())
