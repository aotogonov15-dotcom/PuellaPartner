"""Small normal-GUI pages; the existing controller retains every resource owner."""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QComboBox, QDialog, QHBoxLayout, QLabel, QPushButton,
    QStackedWidget, QVBoxLayout, QWidget)


class WindowNavigation:
    def _build_navigation(self, preferences, destination):
        self.startup_preferences = preferences
        self._startup_dialog = None
        self._navigation_epoch = 0
        self._route = None
        self._routing = False
        self._navigation_timer = QTimer(self)
        self._navigation_timer.setSingleShot(True)
        self._navigation_timer.setInterval(0)
        self._navigation_timer.timeout.connect(self.render)
        self.controller.closed.connect(self._navigation_timer.stop)
        self._page = "conversation"
        self.navigation_notice = ""
        self._record_key = None
        self._last_presented = None
        # Capture startup intent, never derive it from the DB's fallback selection.
        self._startup_last = preferences.last if preferences is not None else None
        self._startup_recent = preferences.recent if preferences is not None else None
        conversation = self.takeCentralWidget()
        conversation.layout().setSpacing(4)
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        bar = QHBoxLayout()
        self.home_button = QPushButton("ホーム")
        self.home_button.setToolTip("現在の未送信入力、生成・保存・音声処理、未確認の状態を解消してから移動できます。")
        self.home_button.clicked.connect(self.go_home)
        bar.addWidget(self.home_button)
        self.characters_button = QPushButton("キャラクター・会話を選ぶ")
        self.characters_button.setToolTip("現在の未送信入力と処理を保持します。未決着の間は会話画面に留まります。")
        self.characters_button.clicked.connect(self.show_character_selection)
        bar.addWidget(self.characters_button)
        self.startup_settings_button = QPushButton("起動先設定")
        self.startup_settings_button.clicked.connect(self.open_startup_settings)
        bar.addWidget(self.startup_settings_button)
        self.character_view_button = QPushButton("キャラビュー")
        self.character_view_button.setCheckable(True)
        self.character_view_button.toggled.connect(self._toggle_character_view)
        bar.addWidget(self.character_view_button)
        if self._character_lab:
            self.lab_scene_button = QPushButton("会話シーン")
            self.lab_scene_button.setCheckable(True)
            self.lab_scene_button.setStyleSheet(
                "QPushButton { color: #593949; background-color: #f4e6e5; "
                "border: 1px solid #cfafb9; padding: 3px 10px; border-radius: 5px; }"
                "QPushButton:checked { color: #fff7f0; background-color: #5e4055; }"
                "QPushButton:focus { border: 1px solid #986477; }")
            self.lab_scene_button.setToolTip("キャラクターとチャットを同じ背景に表示します。")
            self.lab_scene_button.toggled.connect(self._toggle_lab_scene)
            self.lab_scene_button.hide()
            bar.addWidget(self.lab_scene_button)
        bar.addStretch()
        exit_button = QPushButton("終了")
        exit_button.clicked.connect(self.close)
        bar.addWidget(exit_button)
        if self._character_lab:
            from .lab_desktop import brand_navigation
            self.characters_button.setText("会話を選ぶ")
            # Lab always reopens its dedicated store and has no startup preferences.
            self.startup_settings_button.hide()
            brand_navigation(self, container, bar, (self.home_button, self.characters_button,
                                                    self.character_view_button, exit_button))
        layout.addLayout(bar)
        self.navigation_status = QLabel()
        self.navigation_status.setTextFormat(Qt.PlainText)
        self.navigation_status.setWordWrap(True)
        layout.addWidget(self.navigation_status)
        self.navigation_stack = QStackedWidget()
        self.conversation_page = conversation
        self.navigation_stack.addWidget(conversation)
        self.home_page = QWidget()
        home = QVBoxLayout(self.home_page)
        title = QLabel("ホーム")
        home.addWidget(title)
        note = QLabel("キャラクターと会話を選んで始めます。有料接続・音声は起動時に無効です。")
        note.setWordWrap(True)
        home.addWidget(note)
        self.home_resume_button = QPushButton("最後に表示した会話を開く")
        self.home_resume_button.clicked.connect(self._resume_presented)
        home.addWidget(self.home_resume_button)
        choose = QPushButton("キャラクター・会話を選ぶ")
        choose.clicked.connect(self.show_character_selection)
        home.addWidget(choose)
        self.navigation_retry_button = QPushButton("保存・終了状態を再確認")
        self.navigation_retry_button.clicked.connect(self.controller.retry)
        home.addWidget(self.navigation_retry_button)
        self.navigation_detail_button = QPushButton("会話・保存・終了状態の詳細")
        self.navigation_detail_button.clicked.connect(self._show_diagnostics)
        bar.addWidget(self.navigation_detail_button)
        home.addStretch()
        self.navigation_stack.addWidget(self.home_page)
        self.character_page = QWidget()
        selection = QVBoxLayout(self.character_page)
        selection.addWidget(QLabel("キャラクターと既存会話を選ぶ"))
        self.character_picker = QComboBox()
        self.character_picker.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.character_picker.setMinimumContentsLength(12)
        self.character_picker.setAccessibleName("開くキャラクター")
        self.character_picker.setPlaceholderText("キャラクターを選択")
        self.character_picker.currentIndexChanged.connect(self._refresh_picker)
        selection.addWidget(self.character_picker)
        self.open_main_button = QPushButton("このキャラクターのメインを開く")
        self.open_main_button.clicked.connect(lambda: self.open_character_main(self.character_picker.currentData()))
        selection.addWidget(self.open_main_button)
        self.create_main_button = QPushButton("初回のメイン会話を作成")
        self.create_main_button.clicked.connect(lambda: self.create_character_main(self.character_picker.currentData()))
        selection.addWidget(self.create_main_button)
        self.picker_hint = QLabel()
        self.picker_hint.setWordWrap(True)
        self.picker_hint.setTextFormat(Qt.PlainText)
        selection.addWidget(self.picker_hint)
        self.existing_picker = QComboBox()
        self.existing_picker.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.existing_picker.setMinimumContentsLength(12)
        self.existing_picker.setAccessibleName("開く既存会話")
        self.existing_picker.setPlaceholderText("既存会話を選択")
        self.existing_picker.currentIndexChanged.connect(self._refresh_picker_buttons)
        selection.addWidget(self.existing_picker)
        self.open_conversation_button = QPushButton("選んだ既存会話を開く")
        self.open_conversation_button.clicked.connect(
            lambda: self.open_selected_conversation(self.existing_picker.currentData()))
        selection.addWidget(self.open_conversation_button)
        selection.addStretch()
        self.navigation_stack.addWidget(self.character_page)
        layout.addWidget(self.navigation_stack, 1)
        self.setCentralWidget(container)
        self._refresh_picker()
        self._start_route("initial", destination=destination)

    @property
    def page(self):
        return self._page

    @property
    def navigation_pending(self):
        return self._route is not None

    def _safe_page_change(self, *, draft=True):
        c = self.controller
        return bool(c.can_manage_conversations and not c._jobs
            and not c.native_construction_unconfirmed and not c.audio_cleanup_unconfirmed
            and (c.audio is None or not c.audio.busy)
            and self._memory_dialog is None and self._data_dialog is None
            and self._management_dialog is None and self._startup_dialog is None
            and (not draft or not self.editor.toPlainText()))

    def _new_navigation(self):
        self._navigation_epoch += 1
        self._route = None
        self.controller.presentation_ready = False
        return self._navigation_epoch

    def _current_navigation(self, epoch):
        return epoch == self._navigation_epoch and not self.controller.closing

    def _set_page(self, page, epoch):
        if not self._current_navigation(epoch):
            return False
        self.controller.presentation_ready = False
        self._page = page
        widget = (self.conversation_page if page == "conversation" else
                  self.character_page if page == "character_selection" else self.home_page)
        self.navigation_stack.setCurrentWidget(widget)
        return self._current_navigation(epoch) and self._page == page

    def _leave_page(self, page):
        if not self._safe_page_change():
            self.navigation_notice = "未送信入力、処理中の生成・保存・音声、または未確認の状態があります。会話画面で確認してください。入力は保持しています。"
            self._render_navigation_status()
            return False
        epoch = self._new_navigation()
        self.navigation_notice = ""
        if page == "character_selection":
            self.character_picker.setCurrentIndex(-1)
        if not self._set_page(page, epoch):
            return False
        self.render()
        return self._current_navigation(epoch)

    def go_home(self):
        return self._leave_page("home")

    def show_character_selection(self):
        return self._leave_page("character_selection")

    def _start_route(self, kind, **values):
        epoch = self._new_navigation()
        self._route = {"kind": kind, "stage": "start", "epoch": epoch, **values}
        if not self._set_page("loading", epoch):
            return False
        if self._routing:
            # A newer synchronous navigation can replace a route while its tick
            # is on the stack. Give it one owner-thread continuation after return.
            self._navigation_timer.start()
        self.render()
        return self._current_navigation(epoch)

    def _main_for(self, cid):
        snapshot = self.controller.snapshot
        return next((v for v in snapshot.conversations if v.character_id == cid and v.role == "MAIN"), None) if snapshot else None

    def _choose_route(self, cid, conversation_id=None, *, create=False):
        c = self.controller
        if not self._safe_page_change(draft=False) or cid not in {v[0] for v in c.characters}:
            return False
        epoch = self._navigation_epoch
        if not self._leave_character(cid) or not self._current_navigation(epoch) or not self._safe_page_change(draft=False):
            return False
        return self._start_route("create" if create else "open", character=cid, conversation=conversation_id)

    def open_character_main(self, character_id):
        main = self._main_for(character_id)
        if main is None:
            self.navigation_notice = "メイン会話は未作成です。キャラクターを確認し、初回作成を明示してください。"
            self._render_navigation_status()
            return False
        return self._choose_route(character_id, main.id)

    def create_character_main(self, character_id):
        if self._main_for(character_id) is not None:
            return False
        return self._choose_route(character_id, create=True)

    def open_selected_conversation(self, conversation_id):
        snapshot = self.controller.snapshot
        target = next((v for v in snapshot.conversations if v.id == conversation_id), None) if snapshot else None
        return False if target is None else self._choose_route(target.character_id, target.id)

    def _resume_presented(self):
        ref = self._last_presented or self._startup_last
        if ref is None:
            return False
        cid, conversation = ref if isinstance(ref, tuple) else (ref.character_id, ref.conversation_id)
        target = next((v for v in self.controller.snapshot.conversations
            if v.id == conversation and v.character_id == cid), None) if self.controller.snapshot else None
        if target is None:
            self._route_failed("最後に表示した会話を確認できません。キャラクターと会話を選び直してください。", character=cid)
            return False
        return self.open_selected_conversation(target.id)

    def _route_failed(self, message, *, character=None, error=False):
        epoch = self._new_navigation()
        self.navigation_notice = message
        if self._set_page("error" if error else "character_selection", epoch):
            self.character_picker.setCurrentIndex(self.character_picker.findData(character) if character else -1)

    def _complete_route(self, route, *, allow_empty=False):
        c = self.controller
        epoch = route["epoch"]
        if not self._current_navigation(epoch) or not c.idle_boundary():
            return
        if not allow_empty and (c.selected_character_id != route.get("character")
                or c.snapshot.selected != route.get("conversation")):
            self._route_failed("指定した会話のロードを確認できません。別の会話へは移動していません。")
            return
        expected = (c.selected_character_id, c.snapshot.selected)
        self._route = None
        self.navigation_notice = ""
        if not self._set_page("conversation", epoch):
            return
        # Render history before recording or opening input. Qt callbacks may have
        # chosen another page, begun close, or invalidated this exact route.
        self.render()
        if not self._current_navigation(epoch) or self.page != "conversation" or not c.idle_boundary():
            return
        if (c.selected_character_id, c.snapshot.selected) != expected:
            self._route_failed("表示中に会話の選択が変わりました。会話を選び直してください。")
            return
        self._record_key = None
        self._record_presented(epoch)
        if self._current_navigation(epoch) and self.page == "conversation" and c.idle_boundary():
            c.presentation_ready = True
            self._refresh_send_availability()

    def _tick_navigation(self):
        if self._routing:
            return
        c, route = self.controller, self._route
        if route is None:
            if self.page == "conversation" and c.presentation_ready and c.idle_boundary():
                self._record_presented(self._navigation_epoch)
            return
        if c.closing:
            self._new_navigation()
            return
        if c._conversation_unconfirmed or c.state in ("failed", "conversation_pending"):
            self._route_failed("ロード・保存の結果を確認できません。再確認または安全な終了を行ってください。", error=True)
            return
        if not c.idle_boundary():
            return
        self._routing = True
        try:
            if route["kind"] == "initial":
                destination = route["destination"]
                if destination not in ("conversation", "home", "character_selection", "last_character_main", "last_conversation"):
                    self._route_failed("起動先設定を確認できません。会話を明示選択してください。")
                    return
                if destination == "conversation":
                    self._complete_route(route, allow_empty=True)
                    return
                if destination in ("home", "character_selection"):
                    epoch = self._new_navigation()
                    self._set_page(destination, epoch)
                    return
                ref, recent = self._startup_last, self._startup_recent
                target = c.storage.target
                p = self.startup_preferences
                if (p is None or p.warning or recent is None or recent.store_id != target.store_id
                        or recent.root != str(target.root) or ref is None):
                    self._route_failed("前回の会話情報を確認できません。キャラクターと会話を明示選択してください。")
                    return
                cid = ref.character_id
                if cid not in {v[0] for v in c.characters} or c.snapshot.selection_repair_needed:
                    self._route_failed("前回のキャラクターまたは選択設定を確認できません。原本を保持し、会話の明示選択を待っています。")
                    return
                previous = next((v for v in c.snapshot.conversations if v.id == ref.conversation_id), None)
                if previous is not None and previous.character_id != cid:
                    self._route_failed("前回のキャラクターと会話の対応が一致しません。会話を明示選択してください。")
                    return
                item = self._main_for(cid) if destination == "last_character_main" else next(
                    (v for v in c.snapshot.conversations if v.character_id == cid and v.id == ref.conversation_id), None)
                if item is None:
                    self._route_failed("前回の会話が不在・削除済み、またはメインが未作成です。別会話へ自動移動しません。", character=cid)
                    return
                route.update(kind="open", character=cid, conversation=item.id)
            if route["kind"] == "open":
                if c.selected_character_id == route["character"] and c.snapshot.selected == route["conversation"]:
                    self._complete_route(route)
                elif route["stage"] == "start":
                    route["stage"] = "waiting"
                    if not c.switch(route["conversation"]):
                        self._route_failed("会話を開けません。保存・選択状態を確認してください。")
                else:
                    self._route_failed("指定した会話のロードが完了しませんでした。会話を選び直してください。")
            elif route["kind"] == "create":
                cid = route["character"]
                if route["stage"] == "start":
                    route["stage"] = "selected"
                    if cid != c.selected_character_id and not c.select_character(cid):
                        self._route_failed("キャラクターを選択できません。保存状態を確認してください。")
                        return
                    if not c.idle_boundary():
                        return
                if route["stage"] == "selected":
                    route["stage"] = "creating"
                    if not c.create_main():
                        self._route_failed("メインを作成できません。再作成せず、保存状態を確認してください。")
                elif route["stage"] == "creating":
                    main = self._main_for(cid)
                    if main is None or c.snapshot.selected != main.id or c.selected_character_id != cid:
                        self._route_failed("メインの作成完了を確認できません。再作成せず、保存状態を確認してください。")
                    else:
                        route["conversation"] = main.id
                        self._complete_route(route)
        finally:
            self._routing = False

    def _record_presented(self, epoch):
        c = self.controller
        selected = c.selected_conversation
        if (not self._current_navigation(epoch) or self.page != "conversation" or selected is None
                or not c.idle_boundary()):
            return
        key = (selected.character_id, selected.id)
        self._last_presented = key
        if key == self._record_key:
            return
        self._record_key = key
        if self.startup_preferences is not None:
            try:
                self.startup_preferences.remember_conversation(c.storage.target, *key)
            except Exception:
                self.navigation_notice = "次回起動用の会話情報を記録できませんでした。会話データと入力は保持しています。次回は明示選択してください。"

    def _refresh_picker(self, *_):
        if not hasattr(self, "existing_picker"):
            return
        c = self.controller
        items = [(name, cid) for cid, name, _ in c.characters]
        current = self.character_picker.currentData()
        if [(self.character_picker.itemText(i), self.character_picker.itemData(i))
                for i in range(self.character_picker.count())] != items:
            self.character_picker.blockSignals(True)
            self.character_picker.clear()
            for name, cid in items:
                self.character_picker.addItem(name, cid)
            self.character_picker.setCurrentIndex(self.character_picker.findData(current))
            self.character_picker.blockSignals(False)
        cid = self.character_picker.currentData()
        snapshot = c.snapshot
        rows = [(v.role + " — " + v.title, v.id) for v in snapshot.conversations if v.character_id == cid] if snapshot else []
        selected = self.existing_picker.currentData()
        if [(self.existing_picker.itemText(i), self.existing_picker.itemData(i))
                for i in range(self.existing_picker.count())] != rows:
            self.existing_picker.blockSignals(True)
            self.existing_picker.clear()
            for title, conversation in rows:
                self.existing_picker.addItem(title, conversation)
            self.existing_picker.setCurrentIndex(self.existing_picker.findData(selected))
            self.existing_picker.blockSignals(False)
        self.picker_hint.setText("" if cid is None else
            ("メインを開くか、既存のサブ／未分類会話を選べます。" if self._main_for(cid) else
             "メインは未作成です。初回の作成は本人の操作で行います。既存会話は残ります。"))
        self._refresh_picker_buttons()

    def _refresh_picker_buttons(self, *_):
        if not hasattr(self, "open_conversation_button"):
            return
        ready = self._safe_page_change(draft=False) and not self.navigation_pending
        cid = self.character_picker.currentData()
        main = self._main_for(cid)
        self.character_picker.setEnabled(ready)
        self.existing_picker.setEnabled(ready)
        self.open_main_button.setEnabled(ready and main is not None)
        self.create_main_button.setEnabled(ready and cid is not None and main is None)
        self.open_conversation_button.setEnabled(ready and self.existing_picker.currentData() is not None)

    def _show_diagnostics(self):
        # Read-only presentation remains available during closing. This does not
        # reopen admission or route work; the existing retry/force-close UI must
        # remain reachable even when shutdown stalls from a non-chat page.
        epoch = self._new_navigation()
        self._page = "conversation"
        self.navigation_stack.setCurrentWidget(self.conversation_page)
        if epoch != self._navigation_epoch or self.page != "conversation":
            return False
        self.navigation_notice = "状態確認用の表示です。保存・終了の未確認を決着し、キャラクター・会話を明示選択してください。"
        self.render()
        return True

    def _render_navigation_status(self):
        c = self.controller
        parts = [self.navigation_notice]
        # Lab already shows this changing status by the composer. Duplicating it at the top
        # moves the WebEngine surface each time a normal turn starts or ends.
        lab_chat = self._character_lab and self.page == "conversation" and self.character_view_button.isChecked()
        if self.navigation_pending or (not c.idle_boundary() and not lab_chat):
            parts.append(c.message)
        if c.audio_cleanup_unconfirmed:
            parts.append(c.audio_message)
        self.navigation_status.setText("\n".join(p for p in parts if p))
        self.navigation_status.setVisible(bool(self.navigation_status.text()))

    def _render_navigation(self):
        if not hasattr(self, "navigation_stack"):
            return
        self._tick_navigation()
        self._refresh_picker()
        available = self._safe_page_change() and not self.navigation_pending
        self.home_button.setEnabled(available)
        self.characters_button.setEnabled(available)
        self.startup_settings_button.setEnabled(self._safe_page_change(draft=False) and not self.navigation_pending)
        self.home_resume_button.setEnabled(self._safe_page_change(draft=False) and not self.navigation_pending
            and (self._last_presented is not None or self._startup_last is not None))
        problem = (self.controller.closing or self.controller._conversation_unconfirmed
            or self.controller.audio_cleanup_unconfirmed or self.controller.state == "failed")
        self.navigation_detail_button.setVisible(problem)
        self.navigation_retry_button.setVisible(self.controller._conversation_unconfirmed)
        self.navigation_retry_button.setEnabled(self.controller._conversation_unconfirmed
            and self.controller._conversation_job is None)
        self._render_navigation_status()

    def open_startup_settings(self):
        if not self._safe_page_change(draft=False):
            return False
        from .startup_settings import StartupSettingsPanel
        dialog = QDialog(self)
        dialog.setWindowTitle("アプリ全体の起動先設定")
        dialog.setWindowModality(Qt.WindowModal)
        box = QVBoxLayout(dialog)
        dialog.panel = StartupSettingsPanel(self.startup_preferences, dialog)
        box.addWidget(dialog.panel)
        close = QPushButton("閉じる")
        close.clicked.connect(dialog.reject)
        box.addWidget(close)
        self._startup_dialog = dialog
        def finished(*_):
            self._startup_dialog = None
            dialog.deleteLater()
            self.render()
        dialog.finished.connect(finished)
        dialog.open()
        return True
