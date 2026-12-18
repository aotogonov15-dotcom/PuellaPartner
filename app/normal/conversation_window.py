"""Character/main/sub navigation and session-local unsent drafts."""
from PySide6.QtWidgets import (QComboBox, QGroupBox, QHBoxLayout, QInputDialog,
    QLabel, QMessageBox, QPushButton, QVBoxLayout)


class ConversationNavigation:
    def _build_conversation_navigation(self, layout):
        group = QGroupBox("キャラクターと会話")
        self.conversation_picker = group
        group.setObjectName("conversationPicker")
        rows = QVBoxLayout(group)
        rows.setContentsMargins(6, 4, 6, 4)
        rows.setSpacing(2)
        top = QHBoxLayout()
        top.addWidget(QLabel("キャラクター"))
        self.character_box = QComboBox()
        self.character_box.setAccessibleName("キャラクター選択")
        self.character_box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.character_box.setMinimumContentsLength(12)
        self.character_box.currentIndexChanged.connect(self._select_character)
        top.addWidget(self.character_box, 1)
        self.main_button = QPushButton("メイン会話を作成")
        self.main_button.clicked.connect(self._main_action)
        top.addWidget(self.main_button)
        rows.addLayout(top)
        lower = QHBoxLayout()
        lower.addWidget(QLabel("会話"))
        layout.removeWidget(self.conversation_box)
        self.conversation_box.setAccessibleName("選択中キャラクターの会話")
        lower.addWidget(self.conversation_box, 1)
        self.sub_button = QPushButton("サブ会話を作成")
        self.sub_button.clicked.connect(self._new_sub)
        lower.addWidget(self.sub_button)
        self.adopt_button = QPushButton("この既存会話をメインにする")
        self.adopt_button.clicked.connect(self._adopt_main)
        lower.addWidget(self.adopt_button)
        self.manage_button = QPushButton("会話を整理")
        self.manage_button.clicked.connect(self.open_conversation_management)
        lower.addWidget(self.manage_button)
        rows.addLayout(lower)
        self.conversation_hint = QLabel()
        self.conversation_hint.setWordWrap(False)
        rows.addWidget(self.conversation_hint)
        layout.insertWidget(3, group)

    def _leave_character(self, character_id):
        if self._new_character_draft or character_id != self._selected_character_id():
            if not self._discard_character_draft():
                return False
            self._character_dirty = False
            self._new_character_draft = False
            self._loaded_character_id = None
        return True

    def _select_character(self, index):
        cid = self.character_box.itemData(index)
        if cid is None or (cid == self.controller.selected_character_id
                and self.controller._conversation_destination is None):
            return
        if (not self.controller.can_navigate_conversations or not self._leave_character(cid)
                or not self.controller.select_character(cid)):
            self.render()

    def _select_conversation(self, index):
        conversation_id = self.conversation_box.itemData(index)
        c = self.controller
        item = next((v for v in c.snapshot.conversations if v.id == conversation_id), None) if c.snapshot else None
        if item is None or conversation_id == c.snapshot.selected:
            return
        if (not c.can_navigate_conversations or not self._leave_character(item.character_id)
                or not c.switch(conversation_id)):
            self.render()

    def _main_action(self):
        c = self.controller
        if not self._new_character_draft:
            main = next((v for v in c.snapshot.conversations
                if v.character_id == c.selected_character_id and v.role == "MAIN"), None) if c.snapshot else None
            return c.open_main() if main else c.create_main()
        return False

    def _new_sub(self):
        c = self.controller
        if not c.can_manage_conversations or self._new_character_draft:
            return False
        title, ok = QInputDialog.getText(self, "サブ会話を作成",
            "このキャラクターの新しいサブ会話名（空欄なら既定名）")
        return c.create_sub(title) if ok else False

    def _adopt_main(self):
        if not self.controller.can_manage_conversations or self._new_character_draft:
            return False
        answer = QMessageBox.question(self, "既存会話をメインとして使う",
            "選択中の既存会話をこのキャラクターのメインにします。保存済み本文は変更しません。"
            "以後、この会話でキャラクター共通の記憶メモを管理します。続行しますか？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        return self.controller.adopt_main() if answer == QMessageBox.Yes else False

    def _draft_key(self):
        c = self.controller
        if c.snapshot is None:
            return None
        return c.snapshot.selected or ("character:" + c.selected_character_id)

    def _restore_conversation_draft(self):
        if not hasattr(self, "editor"):
            return
        key = self._draft_key()
        if key is None or key == self._draft_context:
            return
        if self._draft_context is not None:
            text = self.editor.toPlainText()
            if (self._draft_context == "character:" + self.controller.selected_character_id
                    and self.controller.selected_conversation is not None
                    and self.controller.selected_conversation.role == "MAIN"):
                self._drafts[key] = text
                self._drafts.pop(self._draft_context, None)
            else:
                self._drafts[self._draft_context] = text
        self._draft_context = key
        self.editor.setPlainText(self._drafts.get(key, ""))

    def _confirm_exit_drafts(self):
        text_drafts = (bool(self.editor.toPlainText()) or any(
            text for key, text in self._drafts.items() if key != self._draft_context))
        settings_draft = hasattr(self, "settings_group") and self._preferences_dirty()
        character_draft = self._character_dirty or self._new_character_draft
        names = [name for name, active in (
            ("未送信の入力（別の会話の入力も含む）", text_drafts),
            ("未保存のLLM設定", settings_draft),
            ("未保存のキャラクター設定", character_draft)) if active]
        if not names:
            return True
        return QMessageBox.question(self, "未保存の編集を確認",
            "、".join(names) + "があります。これらを破棄して終了しますか？"
            "保存済みの会話・記憶は残ります。",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes

    def _render_conversation_navigation(self):
        if not hasattr(self, "character_box"):
            return
        c = self.controller
        cid = c.selected_character_id
        self.character_box.blockSignals(True)
        character_items = [(name, character_id) for character_id, name, _ in c.characters]
        if [(self.character_box.itemText(i), self.character_box.itemData(i))
                for i in range(self.character_box.count())] != character_items:
            self.character_box.clear()
            for name, character_id in character_items:
                self.character_box.addItem(name, character_id)
        self.character_box.setCurrentIndex(self.character_box.findData(cid))
        self.character_box.blockSignals(False)
        available = (c.can_navigate_conversations and self._memory_dialog is None
                     and self._data_dialog is None and self._management_dialog is None
                     and not self._new_character_draft)
        self.character_box.setEnabled(available)
        self.manage_button.setEnabled(c.can_manage_conversations and not self._new_character_draft
            and self._memory_dialog is None and self._data_dialog is None)
        selected = c.selected_conversation
        conversations = tuple(v for v in c.snapshot.conversations if v.character_id == cid) if c.snapshot else ()
        main = next((v for v in conversations if v.role == "MAIN"), None)
        labels = {"MAIN": "メイン", "SUB": "サブ", "LEGACY": "未分類の既存会話"}
        self.conversation_box.blockSignals(True)
        names = {key: name for key, name, _ in c.characters}
        conversation_items = [(labels.get(item.role, "未確認") + " — " +
            names.get(cid, "") + " / " + item.title, item.id) for item in conversations]
        if [(self.conversation_box.itemText(i), self.conversation_box.itemData(i))
                for i in range(self.conversation_box.count())] != conversation_items:
            self.conversation_box.clear()
            for label, conversation_id in conversation_items:
                self.conversation_box.addItem(label, conversation_id)
        self.conversation_box.setCurrentIndex(self.conversation_box.findData(c.snapshot.selected if c.snapshot else ""))
        self.conversation_box.blockSignals(False)
        self.conversation_box.setEnabled(available)
        self.main_button.setText("メインの続きを開く" if main else "メイン会話を作成")
        self.main_button.setEnabled(available and (main is not None or c.can_manage_conversations))
        self.sub_button.setEnabled(available and main is not None and c.can_manage_conversations)
        self.adopt_button.setVisible(bool(main is None and selected and selected.role == "LEGACY"))
        self.adopt_button.setEnabled(available and c.can_manage_conversations)
        if main is None:
            hint = "メインは未作成です。明示作成するか、既存会話を選んでメインとして採用してください。"
        elif selected and selected.role == "SUB":
            hint = "サブ会話です。メインの記憶メモは参照専用です。サブの履歴はメインへ自動反映しません。"
        elif selected and selected.role == "LEGACY":
            hint = "未分類の既存会話です。本文は保持しています。記憶メモは参照専用です。"
        else:
            hint = "メイン会話です。保存済みの続きを開いています。"
        self.conversation_hint.setText(hint)
        self.conversation_hint.setToolTip(hint + " 未送信入力は会話ごとにこの起動中だけ保持します。")
        if c._conversation_unconfirmed:
            self.retry_button.setText("会話の保存状態を再確認")
            self.retry_button.setEnabled(c._conversation_job is None and c._pending is None)
