"""Lab-only input handling for sending, composition, and the first use of IME."""

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QGuiApplication, QKeySequence


def has_preedit(editor):
    layout = editor.textCursor().block().layout()
    return bool(layout and layout.preeditAreaText())


class LabComposerInput(QObject):
    def __init__(self, editor, send, draft_key, activity=None):
        super().__init__(editor)
        self._editor = editor
        self._send = send
        self._draft_key = draft_key
        self._activity = activity
        self._pending_clear = None
        self._ime_commit = QTimer(self, singleShot=True, interval=40)
        self._after_edit = QTimer(self, singleShot=True)
        self._after_edit.timeout.connect(self._clear_accepted_draft)
        editor.textChanged.connect(self._check_after_edit)
        editor.installEventFilter(self)

    def accepted(self, text):
        self._pending_clear = self._draft_key(), text
        self._clear_accepted_draft()

    def prepare_submit(self):
        self._clear_accepted_draft()
        return not has_preedit(self._editor)

    def _check_after_edit(self):
        if self._pending_clear is not None:
            self._after_edit.start(0)

    def _clear_accepted_draft(self):
        if self._pending_clear is None:
            return
        key, text = self._pending_clear
        if self._draft_key() != key or self._editor.toPlainText() != text:
            self._pending_clear = None
        elif not has_preedit(self._editor):
            self._pending_clear = None
            self._editor.clear()

    def eventFilter(self, editor, event):
        if event.type() == QEvent.Type.InputMethod:
            self._check_after_edit()  # Preedit cancellation may leave the document unchanged.
        if not editor.hasFocus() or editor.isReadOnly():
            return False
        if event.type() == QEvent.Type.InputMethod:
            if event.commitString():
                # A platform IME may commit and deliver the confirmation key
                # separately. Never interpret it as a paid send.
                self._ime_commit.start()
            if self._activity and (event.preeditString() or event.commitString()):
                self._activity()
        elif event.type() == QEvent.Type.KeyPress:
            modifiers = event.modifiers()
            if (event.key() in (Qt.Key_Return, Qt.Key_Enter)
                    and modifiers in (Qt.NoModifier, Qt.KeypadModifier)):
                if has_preedit(editor):
                    QGuiApplication.inputMethod().commit()
                elif not self._ime_commit.isActive() and not event.isAutoRepeat():
                    if editor.toPlainText().strip():
                        self._send()
                return True
            command = Qt.ControlModifier | Qt.MetaModifier
            if self._activity and ((not modifiers & command and (event.text().isprintable() or
                    event.key() in (Qt.Key_Backspace, Qt.Key_Delete, Qt.Key_Return, Qt.Key_Enter)))
                    or event.matches(QKeySequence.StandardKey.Paste)):
                self._activity()
        return False


def _open_japanese_ime():
    import ctypes
    from ctypes import wintypes

    user = ctypes.WinDLL("user32")
    user.GetFocus.restype = wintypes.HWND
    user.GetKeyboardLayout.argtypes = (wintypes.DWORD,)
    user.GetKeyboardLayout.restype = wintypes.HKL
    hwnd = user.GetFocus()
    if not hwnd:
        return False
    japanese = 0x0411
    layout = user.GetKeyboardLayout(0)
    if not layout or layout & 0xFFFF != japanese:
        # Select an already loaded input locale on the Lab's GUI thread.
        # Do not load/install layouts or reorder the Windows language list.
        user.GetKeyboardLayoutList.argtypes = (ctypes.c_int, ctypes.POINTER(wintypes.HKL))
        user.GetKeyboardLayoutList.restype = ctypes.c_int
        user.ActivateKeyboardLayout.argtypes = (wintypes.HKL, wintypes.UINT)
        user.ActivateKeyboardLayout.restype = wintypes.HKL
        layouts = (wintypes.HKL * user.GetKeyboardLayoutList(0, None))()
        count = user.GetKeyboardLayoutList(len(layouts), layouts)
        selected = next((item for item in layouts[:count] if item and item & 0xFFFF == japanese), None)
        if selected is None or not user.ActivateKeyboardLayout(selected, 0):
            return False
        layout = user.GetKeyboardLayout(0)
        if not layout or layout & 0xFFFF != japanese or user.GetFocus() != hwnd:
            return False

    imm = ctypes.WinDLL("imm32")
    context_type = wintypes.HANDLE
    imm.ImmGetContext.argtypes = (wintypes.HWND,)
    imm.ImmGetContext.restype = context_type
    imm.ImmReleaseContext.argtypes = (wintypes.HWND, context_type)
    imm.ImmGetOpenStatus.argtypes = (context_type,)
    imm.ImmSetOpenStatus.argtypes = (context_type, wintypes.BOOL)
    imm.ImmGetConversionStatus.argtypes = (
        context_type, ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD))
    imm.ImmSetConversionStatus.argtypes = (context_type, wintypes.DWORD, wintypes.DWORD)
    context = imm.ImmGetContext(hwnd)
    if not context:
        return False
    try:
        if not imm.ImmGetOpenStatus(context):
            imm.ImmSetOpenStatus(context, True)
        if not imm.ImmGetOpenStatus(context):
            return False
        native, katakana, fullshape = 0x0001, 0x0002, 0x0008
        mode, sentence = wintypes.DWORD(), wintypes.DWORD()
        if not imm.ImmGetConversionStatus(context, ctypes.byref(mode), ctypes.byref(sentence)):
            return False
        if mode.value & (native | katakana) != native:
            imm.ImmSetConversionStatus(context, (mode.value | native | fullshape) & ~katakana, sentence.value)
            if not imm.ImmGetConversionStatus(context, ctypes.byref(mode), ctypes.byref(sentence)):
                return False
        return mode.value & (native | katakana) == native
    finally:
        imm.ImmReleaseContext(hwnd, context)


class LabJapaneseInput(QObject):
    def __init__(self, editor):
        super().__init__(editor)
        self._editor = editor
        self._viewport = editor.viewport()
        self._started = False
        self._retrying = False
        self._timer = QTimer(self, singleShot=True)
        self._timer.timeout.connect(self._on_editor_ready)
        editor.installEventFilter(self)
        self._viewport.installEventFilter(self)

    def eventFilter(self, watched, event):
        if not self._started:
            click = (watched is self._viewport and event.type() == QEvent.MouseButtonPress
                     and event.button() == Qt.LeftButton)
            enter = (watched is self._editor and event.type() == QEvent.FocusIn
                     and event.reason() in (Qt.MouseFocusReason, Qt.TabFocusReason, Qt.BacktabFocusReason))
            if click or enter:
                self._retrying = False
                self._timer.start(0)
            if watched is self._editor and self._timer.isActive() and (
                    (event.type() == QEvent.InputMethod and (event.preeditString() or event.commitString()))
                    or (event.type() == QEvent.KeyPress and event.text().isprintable())):
                # Never change the input mode after the user has begun typing.
                self._timer.stop()
                self._started = True
        return False

    def _on_editor_ready(self):
        editor = self._editor
        if (editor.hasFocus() and editor.isActiveWindow() and editor.isVisible()
                and editor.isEnabled() and not editor.isReadOnly()):
            if has_preedit(editor):
                self._started = True
                return
            try:
                if _open_japanese_ime() or self._retrying:
                    self._started = True
                else:
                    # A reparented editor can get Qt focus before its native
                    # input context is ready, especially in the scene layout.
                    self._retrying = True
                    self._timer.start(80)
            except OSError:
                # Missing or unavailable Windows IME support leaves editing intact.
                self._started = True
