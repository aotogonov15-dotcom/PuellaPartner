"""Offline tests with real Qt controls, a temporary database and no speech device."""
import os
import socket
from time import monotonic, sleep

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from app.llm.lab_local_chat import MODE as LOCAL_MODE
from app.normal import fixed_store, partner


class SilentVoice(QObject):
    stateChanged = Signal(int)

    class State:
        Ready, Speaking, Error = range(3)

    def __init__(self, parent):
        super().__init__(parent)
        self.spoken = []
        self.stops = 0

    def state(self):
        return self.State.Ready

    def say(self, text):
        self.spoken.append(text)
        self.stateChanged.emit(self.State.Speaking)

    def stop(self):
        self.stops += 1
        self.stateChanged.emit(self.State.Ready)


def wait(predicate):
    deadline = monotonic() + 6
    while not predicate() and monotonic() < deadline:
        QApplication.processEvents()
        sleep(.005)
    assert predicate()


def close_window(window):
    if window.controller.state != "closed":
        window.close()
        wait(lambda: window.controller.state == "closed")
        window.deleteLater()


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    def deny(*args, **kwargs):
        raise AssertionError("unrequested network or credential access")

    for obj, name in ((socket.socket, "connect"), (socket.socket, "connect_ex"),
                      (socket, "getaddrinfo"), (socket, "create_connection")):
        monkeypatch.setattr(obj, name, deny)
    for module in (fixed_store, partner):
        monkeypatch.setattr(module, "default_startup_path", lambda: tmp_path / "ordinary/startup.json")
    app = QApplication.instance() or QApplication([])
    windows = []

    def create():
        target = fixed_store.prepare_partner_target()
        runtime = partner.SessionRuntime(registry_factory=deny, backend_factory=deny)
        controller = partner.PartnerController(target, runtime=runtime, character_lab=True, parent=app)
        window = partner.NormalWindow(controller, character_lab=True, partner_edition=True,
                                      data_destination_guard=partner.check_partner_destination)
        windows.append(window)
        window._reader.factory = SilentVoice
        window.show()
        wait(lambda: controller.idle_boundary() and not window.navigation_pending)
        return window

    yield create
    for window in windows:
        close_window(window)


def send(window, text="星"):
    c = window.controller
    if c.selected_conversation is None:
        window.main_button.click()
        wait(lambda: c.idle_boundary() and c.selected_conversation is not None)
    count = len(c.snapshot.turns)
    window.editor.setPlainText(text)
    window.send_button.click()
    wait(lambda: c.idle_boundary() and len(c.snapshot.turns) == count + 1)
    assert c.snapshot.turns[-1].status == "SUCCEEDED"
    return c.snapshot.turns[-1]


def test_isolated_offline_start_and_reopen(desktop, tmp_path):
    w = desktop()
    assert not (tmp_path / "ordinary").exists() and not (tmp_path / "PuellaPartnerLab").exists()
    assert not w.controller.api_enabled and not w.controller.audio.enabled
    assert w._lab_avatar is w._lab_voice_input is None
    assert not w.audio_toggle_button.isVisible()
    assert w._character_chat.stage.widget(0).art.isValid()
    saved = send(w)
    close_window(w)
    reopened = desktop()
    assert reopened.controller.snapshot.turns[-1].id == saved.id
    assert saved.assistant in reopened._character_chat.transcript.toPlainText()
    assert reopened._reader.engine is None


def test_selecting_a_provider_is_not_consent(desktop):
    w = desktop()
    send(w)
    for mode in ("openai", LOCAL_MODE):
        w.provider_box.setCurrentIndex(w.provider_box.findData(mode))
        assert w.controller.mode == mode
        assert not w.controller.api_enabled and not w.api_consent.isChecked()
        assert not w.api_button.isEnabled() and not w.send_button.isEnabled()


def test_wrong_store_marker_is_refused(desktop):
    w = desktop()
    path = w.controller.storage.target.root / "partner-desktop.id"
    close_window(w)
    path.write_text("invalid", encoding="ascii")
    with pytest.raises(ValueError):
        fixed_store.prepare_partner_target()
    assert path.read_text("ascii") == "invalid"


def test_backup_cannot_target_an_application_store(desktop, tmp_path):
    for directory in ("ordinary", "PuellaPartnerLab", "PuellaPartnerDesktop"):
        with pytest.raises(ValueError):
            partner.check_partner_destination(tmp_path / directory / "backup")
    partner.check_partner_destination(tmp_path / "separate")


def test_reading_is_manual_and_stops_when_leaving(desktop):
    w = desktop()
    reader = w._reader
    assert not reader.button.isEnabled()
    saved = send(w)
    assert reader.engine is None
    reader.button.click()
    assert reader.engine.spoken == [saved.assistant]
    reader.button.click()
    assert reader.engine.stops == 1
    reader.button.click()
    w.home_button.click()
    assert reader.engine.stops == 2 and reader.owner is None


def test_missing_voice_keeps_saved_text(desktop):
    def missing(parent):
        raise ImportError()
    w = desktop()
    reader = w._reader
    reader.factory = missing
    send(w)
    reader.button.click()
    assert reader.status.isVisible() and reader.owner is None
    send(w)
    assert len(w.controller.snapshot.turns) == 2


def test_sub_conversation_does_not_overwrite_main(desktop):
    w = desktop()
    c = w.controller
    first = send(w)
    main_id = c.snapshot.selected
    assert c.create_sub("test")
    wait(lambda: c.idle_boundary() and c.snapshot.selected != main_id)
    assert not c.snapshot.turns
    second = send(w)
    assert second.id != first.id and len(c.snapshot.turns) == 1
    assert c.switch(main_id)
    wait(lambda: c.idle_boundary() and c.snapshot.selected == main_id)
    assert [t.id for t in c.snapshot.turns] == [first.id]


def test_backup_can_be_verified_and_never_overwrites_existing_data(desktop, tmp_path):
    w = desktop()
    c = w.controller
    send(w)
    archive = tmp_path / "backup"
    for operation in ("create_backup", "verify_backup"):
        assert c.protect_data(operation, archive)
        wait(lambda: c.idle_boundary())
        assert c.protection_result.outcome == "complete"
    destination = tmp_path / "restore"
    assert c.protect_data("restore_backup", archive, destination)
    wait(lambda: c.idle_boundary())
    assert c.protection_result.outcome == "complete"
    assert c.protect_data("restore_backup", archive, destination)
    wait(lambda: c.idle_boundary())
    assert c.protection_result.outcome == "rejected"
