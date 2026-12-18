"""Exercise the ZIP's launcher twice in a temporary copy, without speech or network."""
import os
from pathlib import Path
import subprocess
import tempfile
from zipfile import ZipFile


OUT = Path(__file__).resolve().parents[1] / "outputs/partner-dist"

# Only the temporary test copy gets an isolated store and a driver for the event loop.
DRIVER = r'''
import socket
import traceback
from pathlib import Path
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTextToSpeech import QTextToSpeech
from . import fixed_store

root = Path.cwd().parent.parent
fixed_store.default_startup_path = lambda: root / "test-user" / "ordinary" / "startup.json"
def refused(*args, **kwargs):
    raise AssertionError("unexpected external access")
socket.socket.connect = socket.socket.connect_ex = socket.getaddrinfo = refused
assert sys.argv[1:] == []
assert all(Path(p).is_relative_to(Path.cwd()) for p in sys.path)
show = NormalWindow.show

def run(window):
    window.setAttribute(Qt.WA_DontShowOnScreen)
    window._reader.factory = refused
    show(window)
    c = window.controller
    stage = 0
    def step():
        nonlocal stage
        try:
            if not c.idle_boundary() or window.navigation_pending:
                QTimer.singleShot(20, step)
                return
            assert c.mode == "fake" and not c.api_enabled and not c.audio.enabled
            assert window._lab_avatar is None and window._lab_voice_input is None
            assert not window.audio_toggle_button.isVisible() and window._reader.engine is None
            assert not window.windowIcon().pixmap(32, 32).isNull()
            assert "sapi" in QTextToSpeech.availableEngines()
            if stage == 0 and c.storage.target.new:
                assert not c.snapshot.conversations and window.main_button.isEnabled()
                window.main_button.click()
                stage = 1
            elif stage == 1:
                assert not c.snapshot.turns and not window._reader.button.isEnabled()
                assert window.grab().save(str(root / "preview.png"))
                window.editor.setPlainText("星")
                assert window.send_button.isEnabled()
                window.send_button.click()
                stage = 2
            else:
                assert len(c.snapshot.turns) == 1 and c.snapshot.turns[-1].status == "SUCCEEDED"
                assert window._reader.button.isEnabled() and window._reader.engine is None
                assert c.snapshot.turns[-1].assistant in window._character_chat.transcript.toPlainText()
                (root / "result").write_text("saved" if stage == 2 else "reopened")
                window.close()
                return
            QTimer.singleShot(50, step)
        except BaseException as error:
            frames = [Path(f.filename).name + ":" + str(f.lineno) for f in traceback.extract_tb(error.__traceback__)]
            (root / "result").write_text(type(error).__name__ + " " + " ".join(frames))
            c.begin_close()
    QTimer.singleShot(60, step)
NormalWindow.show = run
'''


def verify(archive):
    with tempfile.TemporaryDirectory(prefix="Puella 展開 ") as temp:
        root = Path(temp)
        with ZipFile(archive) as package:
            for path in package.namelist():
                if (not path.startswith("PuellaPartner/") or ".." in Path(path).parts or
                        path.lower().endswith((".wav", ".mp3", ".moc3", ".sqlite3", ".env", ".safetensors"))
                        or any(s in path.lower() for s in ("/private/", "/outputs/", "lab_avatar", "webengine"))):
                    raise ValueError(path)
            package.extractall(root)
        app = root / "PuellaPartner"
        entry = app / "runtime/app/normal/partner.py"
        before, last = entry.read_text("utf8").split('if __name__ == "__main__":')
        entry.write_text(before + DRIVER + '\nif __name__ == "__main__":' + last, "utf8")
        env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP")}
        env["PATH"] = env["SYSTEMROOT"] + "\\System32"
        for expected in ("saved", "reopened"):
            subprocess.run([str(app / "PuellaPartner.exe")], cwd=root, env=env, check=True, timeout=25)
            result = (root / "result").read_text()
            if result != expected:
                raise RuntimeError(result)
            print(result)
        (OUT / "preview.png").write_bytes((root / "preview.png").read_bytes())


if __name__ == "__main__":
    verify(OUT / "PuellaPartner-v0.1.0-windows-x64.zip")
