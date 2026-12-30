"""The S4TS window. The instrument is always on the left: the plate, the voice, the talk key
and where sound comes from and goes to. History, voices and settings share the right."""

import contextlib
import logging
import sys
import time
from pathlib import Path

from PySide6.QtCore import (
    QEvent,
    QIODevice,
    QPoint,
    QPointF,
    QSaveFile,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QKeySequence,
    QPainter,
    QShortcut,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QMainWindow,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QSystemTrayIcon,
    QWidget,
)

from . import audio, local, placement
from .cables import is_cable
from .catalog import BUILT_IN, split_name
from .controller import Controller, Tasks
from .glass import EDGE, GAP, INSET, SHELL, Drop, Glass, Panel, Shell, Tabs
from .history import HistoryView
from .plate import LOOSE, RULED, Overlay, Plate, figure
from .preferences import CALLS, PROVIDERS, RECOGNITION, SHORTCUT, TEXT, VOICE, Settings
from .shortcuts import Shortcuts, copy_text, restore_clipboard, shortcut_name
from .storage import ENV_VARS
from .style import (
    TALLY,
    TALLY_LOW,
    Button,
    Elided,
    Menu,
    box,
    confirm,
    finish,
    glyph,
    label,
    row,
    tray_icon,
)
from .voices import VoicesPanel

COLUMN = 304  # The width everything on the instrument shares.
PLATE_TOP = 50  # Below the window buttons.
PAGE = (14, 0, 6, 0)
HISTORY, VOICES, SETTINGS = range(3)
NO_VOICE = "No voice yet"
MODES = {
    "record": "record",
    "capture": "seek",
    "transcribe": "seek",
    "synthesize": "form",
    "play": "play",
    "copy": "idle",
    "paste": "idle",
}
FADE_MS = 4000
SLOW_MS = 7000
UNFINISHED = "The last line isn't finished. Esc cancels it."


class TalkKey(Drop):
    """One press lasts until release, wherever the pointer goes."""

    MARGIN = 17
    SPACE = 10  # At least, between the words and the shortcut.

    def __init__(self):
        super().__init__("Hold to talk")
        self.setObjectName("talk")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.live = False
        self.quiet = False
        self.keys = ""
        self._small = 0  # The size of the shortcut, or 0 if there is no room for it.

    def show_state(self, text, *, live=False, quiet=False, keys=""):
        self.setText(text)
        self.setAccessibleName(text)
        self.setAccessibleDescription(f"Shortcut: {keys}" if keys else "")
        self.live, self.quiet, self.keys = live, quiet, keys
        self._fit()
        self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()

    def _font(self, size, weight):
        font = QFont(self.font())
        font.setPixelSize(size)
        font.setWeight(weight)
        return font

    def _fit(self):
        """Make a long shortcut smaller, and leave one that is still too long to the tooltip."""

        def width(text, *font):
            return QFontMetricsF(self._font(*font)).horizontalAdvance(text)

        words = width(self.text(), 16, QFont.Weight.DemiBold)
        room = self.width() - 1 - 2 * self.MARGIN - words - self.SPACE
        sizes = (13, 12, 11) if self.keys else ()
        fits = (size for size in sizes if width(self.keys, size, QFont.Weight.Medium) <= room)
        self._small = next(fits, 0)
        self.setToolTip(f"Shortcut: {self.keys}" if self.keys and not self._small else "")

    def mouseMoveEvent(self, event):
        if self.isDown() and event.buttons() & Qt.MouseButton.LeftButton:
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if (
            self.isDown()
            and event.button() == Qt.MouseButton.LeftButton
            and not self.hitButton(event.position().toPoint())
        ):
            self.setDown(False)
            self.released.emit()
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def paintEvent(self, _):
        look = finish()
        over = self.underMouse() and self.isEnabled()
        face, alpha, ink, bloom = look.key, 1.0 if over else 0.93, look.key_ink, look.key_low
        if self.live:
            # White is only just clear enough on the red, so that never gets lighter.
            face, alpha, ink, bloom = TALLY, 1.0, "#FFFFFF", TALLY_LOW
        elif self.quiet:
            face, alpha, ink, bloom = look.ink, 0.17 if over else 0.11, look.ink, look.ink
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        area = self._glass(p, face, alpha, bloom)
        p.setFont(self._font(16, QFont.Weight.DemiBold))
        p.setPen(QColor(ink))
        inner = area.adjusted(self.MARGIN, 0, -self.MARGIN, 0)
        middle = Qt.AlignmentFlag.AlignVCenter
        p.drawText(inner, middle | Qt.AlignmentFlag.AlignLeft, self.text())
        if self._small:
            p.setFont(self._font(self._small, QFont.Weight.Medium))
            if not self.quiet:  # On the glass, fainter words would be too hard to read.
                p.setOpacity(0.72)
            p.drawText(inner, middle | Qt.AlignmentFlag.AlignRight, self.keys)
        p.end()


class SoundKey(Drop):
    """Which microphone S4TS listens to, and where it plays."""

    RADIUS = 26

    def __init__(self):
        super().__init__()
        self.setObjectName("sound")
        self.input = self.output = ""

    def show_devices(self, source, target):
        self.input, self.output = source, target
        self.setToolTip(f"Microphone: {source}\nPlays on: {target}")
        self.setAccessibleName(f"Sound. Microphone: {source}. Plays on: {target}")
        self.update()

    def paintEvent(self, _):
        look = finish()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        over = self.underMouse() and self.isEnabled()
        area = self._glass(p, look.ink, 0.17 if over else 0.11, look.ink)
        icon = "call" if is_cable(self.output) else "sound"
        ink = look.lit_ink if self.isEnabled() else look.faint
        p.drawPixmap(area.center() - QPointF(11, 11), glyph(icon, ink, 22))
        p.end()


class Composer(QPlainTextEdit):
    """Enter speaks. Shift and Enter starts a new line."""

    submitted = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("lines")
        self.setAccessibleName("Text to speak")
        self.setTabChangesFocus(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.document().setDocumentMargin(3)
        self.textChanged.connect(self._fit)
        self._fit()

    def _fit(self):
        lines = max(1, min(5, round(self.document().size().height())))
        self.setFixedHeight(lines * self.fontMetrics().lineSpacing() + 10)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()

    def replace(self, text):
        """Unlike setPlainText(), this can be undone."""
        cursor = QTextCursor(self.document())
        cursor.select(QTextCursor.SelectionType.Document)
        cursor.insertText(text)
        self.setTextCursor(cursor)

    def keyPressEvent(self, event):
        enter = event.key() in {Qt.Key.Key_Return, Qt.Key.Key_Enter}
        if enter and not event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self.submitted.emit()
            return
        super().keyPressEvent(event)

    def _mark(self, focused):
        frame = self.parentWidget()
        frame.setProperty("focused", focused)
        frame.style().unpolish(frame)
        frame.style().polish(frame)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self._mark(True)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self._mark(False)


class Window(QMainWindow):
    def __init__(self, engine, store, *, integrations=True):
        super().__init__()
        self.setWindowTitle("S4TS")
        if sys.platform == "darwin" and hasattr(Qt.WindowType, "ExpandedClientAreaHint"):
            # One continuous surface, with the window buttons on it.
            self.setWindowFlag(Qt.WindowType.ExpandedClientAreaHint)
            self.setWindowFlag(Qt.WindowType.NoTitleBarBackgroundHint)
        self.glass = Glass(self, SHELL)
        self.setMinimumSize(placement.SMALLEST)
        self.engine, self.store = engine, store
        self._place = store.root / "window.json"
        self._picked = store.root / "picked-voice"
        # The voice that S4TS picked. Empty if you have chosen one, None if that isn't known.
        self._auto = None
        with contextlib.suppress(OSError, ValueError):
            self._auto = self._picked.read_text("utf-8")
        self.integrations = integrations
        self._quitting = False
        self._started = None
        self._shortcut_error = ""
        self._binding = False
        self._overlay_active = False
        self._heard = ""  # The voice of this job, by the name that History gives it.
        self._replaying = False
        self._doing = self._origin = ""
        self._sent = None  # The text in the box when it was sent from there.
        self._new_key = ""  # Connected during a job, and saved when that ends.
        self._leads_to = SHORTCUT  # The section that the link under the advice opens.
        self._unsaved = ""  # Why the line that just ended is not in the saved history.
        self._hex = True  # Whether Hex is installed, as far as that matters.
        self._ordered = []
        self._asked = None  # The latest request for the devices, while someone waits for it.
        startup_error = ""
        try:
            self.cfg = engine.configure(store.read_settings())
        except (RuntimeError, ValueError) as exc:
            store.reject_settings()
            self.cfg = engine.configure({"speak": False})
            startup_error = f"{exc} S4TS is using text only for now. Your old settings are kept."
        self.keys = {provider: store.key(provider) for provider in ENV_VARS}
        self.tasks = Tasks(self)
        self.session = Controller(engine, self.cfg, self.keys, self)
        self.session.changed.connect(self._stage)
        self.session.changed.connect(lambda _: self._settle())
        self.session.recording_started.connect(self._listening)
        self.session.refused.connect(self._refuse)
        self.hotkeys = Shortcuts(self)
        self.hotkeys.pressed.connect(self._press_shortcut)
        self.hotkeys.released.connect(lambda: self.session.send("release", origin="shortcut"))
        self.hotkeys.cancelled.connect(self._cancel)
        self.hotkeys.failed.connect(self._binding_failed)
        self.overlay = Overlay()
        self.overlay.plate.source = lambda: self.session.level
        self.timer = QTimer(self, interval=100)
        self.timer.timeout.connect(self._tick)
        self.fade = QTimer(self, singleShot=True, interval=FADE_MS)
        self.fade.timeout.connect(lambda: self.notify(""))
        self.slow = QTimer(self, singleShot=True, interval=SLOW_MS)
        self.slow.timeout.connect(
            lambda: self._explain_wait("Still working. A long recording can take a while.")
        )
        self._build()
        self.session.restarted.connect(self.history.restore)
        self._build_tray()
        self._refresh()
        self.history.load()
        self.expiry = QTimer(self, interval=60 * 60 * 1000)
        self.expiry.timeout.connect(self._expire)
        self.expiry.start()
        self._bind()
        if integrations:
            output = self.cfg["output_id"]
            self.tasks.run(lambda: audio.restore_cable(output), lambda *_: self._check_cable())
        if startup_error:
            self.notify(startup_error, error=True)
        elif missing := not self.history.entries and self._missing():
            self.show_side(VOICES)
            if missing[0] == "key":
                self.voices.key.setFocus()
        placement.place(self, self._place)
        self.glass.lay()
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, activated=self._escape)
        QShortcut(QKeySequence.StandardKey.Preferences, self, activated=self.preferences)
        QShortcut(QKeySequence.StandardKey.Open, self, activated=self._open)
        QShortcut(QKeySequence.StandardKey.Quit, self, activated=self.quit)
        QApplication.instance().aboutToQuit.connect(self.shutdown)

    # Layout

    def _build(self):
        root = Shell(self.glass)
        root.setObjectName("instrument")
        # The window buttons float over the instrument's empty top margin.
        for widget in (self, root):
            widget.setAttribute(Qt.WidgetAttribute.WA_ContentsMarginsRespectsSafeArea, False)
        # Clicking an empty area leaves a field, and nothing looks selected at the start.
        root.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setCentralWidget(root)
        root.setFocus()
        whole = box(root, horizontal=True, gap=0, padding=(0, GAP, GAP, GAP))
        whole.addWidget(self._build_instrument())
        root.panel = self._build_side()
        whole.addWidget(root.panel, 1)

    def _build_instrument(self):
        side = QWidget()
        side.setObjectName("column")
        side.setFixedWidth(COLUMN + 2 * EDGE)
        # Level with the box to type in, which has the same distance to the shell's edge.
        whole = box(side, gap=0)
        column = box(padding=(EDGE, 0, EDGE, EDGE - GAP), gap=0)
        self.plate = Plate(EDGE)
        self.plate.setFixedSize(COLUMN + 2 * EDGE, COLUMN + 2 * EDGE)
        self.plate.source = lambda: self.session.level if self.session.busy else self.voices.level
        whole.addSpacing(PLATE_TOP - GAP - EDGE)
        whole.addWidget(self.plate)
        whole.addLayout(column, 1)
        self.voice = Elided("voice")
        self.change = Button("Change", role="chip", tip="Choose another voice")
        self.change.setAccessibleName("Change voice")
        self.change.clicked.connect(lambda: self.show_side(VOICES))
        policy = self.change.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.change.setSizePolicy(policy)
        name = box(horizontal=True, gap=10, padding=(4, 0, 0, 0))
        name.addWidget(self.voice, 1)
        name.addWidget(self.change)
        column.addLayout(name)
        column.addSpacing(1)
        self.about = Elided("hint")
        # An empty label is not as tall, and nothing below it may move.
        self.about.ensurePolished()
        self.about.setFixedHeight(self.about.fontMetrics().height())
        about = box(padding=(4, 0, 4, 0))
        about.addWidget(self.about)
        column.addLayout(about)
        column.addSpacing(10)

        self.status = label("", "hint", wrap=True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.status.setAlignment(Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignLeft)
        self.fix = Button("", role="link")
        self.fix.clicked.connect(lambda: self.preferences(self._leads_to))
        self.fix.hide()
        self.again = Button("Try again", role="link", tip="Recognize the last recording again")
        self.again.clicked.connect(self._try_again)
        self.again.hide()
        # Both stand on the talk key and grow upwards, so what is next to it stays in place.
        idle = QWidget()
        lines = box(idle, gap=3, padding=(4, 0, 4, 0))
        lines.addStretch()
        lines.addWidget(self.status)
        lines.addLayout(row(self.again, self.fix, None))
        busy = QWidget()
        self.stage = Elided("title")
        self.elapsed = label("", "hint")
        self.cancel = Button("Cancel", role="link", tip="Cancel (Esc)")
        self.cancel.clicked.connect(self._cancel)
        self.wait = label("", "hint", wrap=True)
        doing = box(busy, gap=3, padding=(4, 0, 4, 0))
        now = box(horizontal=True, gap=12)
        now.addWidget(self.stage, 1)
        now.addWidget(self.elapsed)
        now.addWidget(self.cancel)
        doing.addStretch()
        doing.addWidget(self.wait)
        doing.addLayout(now)
        self.below = QStackedWidget()
        self.below.addWidget(idle)
        self.below.addWidget(busy)
        self.below.setMinimumHeight(38)
        column.addWidget(self.below, 1)
        column.addSpacing(12)

        self.sound = SoundKey()
        self.sound.clicked.connect(self._choose_devices)
        self.record = TalkKey()
        self.record.pressed.connect(self._press)
        self.record.released.connect(lambda: self.session.send("release"))
        keys = box(horizontal=True, gap=10)
        keys.addWidget(self.sound)
        keys.addWidget(self.record, 1)
        column.addLayout(keys)
        return side

    def _build_side(self):
        side = Panel()
        # macOS keeps clicks on its title bar, even where the window shows through it.
        top = 32 if sys.platform == "darwin" else 14
        # Its words all start at the same line, those in the box to type in too.
        column = box(side, padding=(INSET, top, INSET, INSET), gap=14)
        side.tabs = Tabs(("History", "Voices", "Settings"), "tab")
        self.nav = side.tabs.group
        self.stack = QStackedWidget()
        self.nav.idClicked.connect(self.show_side)
        column.addWidget(side.tabs)
        column.addWidget(self.stack, 1)

        said = QWidget()
        page = box(said, gap=12)
        self.history = HistoryView(self.engine, self.store.root, self.cfg["history_days"])
        self.history.problem.connect(self._history_problem)
        self.history.copied.connect(self._copy)
        self.history.use.connect(self._use_text)
        self.history.say.connect(self._say)
        self.history.replay.connect(self._replay)
        self.history.save.connect(self._save_audio)
        self.history.settings.connect(lambda: self.preferences(TEXT))
        self.history.calls.connect(lambda: self.preferences(CALLS))
        self.history.removed.connect(self._removed)
        self.history.setContentsMargins(*PAGE)
        page.addWidget(self.history, 1)
        self.composer = QFrame()
        self.composer.setObjectName("composer")
        line = box(self.composer, horizontal=True, gap=6, padding=(10, 8, 8, 8))
        self.editor = Composer()
        self.editor.submitted.connect(self._speak_text)
        self.editor.textChanged.connect(self._actions)
        line.addWidget(self.editor, 1, Qt.AlignmentFlag.AlignVCenter)
        self.open_file = Button(icon="file", role="icon", tip="Use a recording (WAV or MP3)")
        self.open_file.clicked.connect(self._open)
        self.speak = Button("Say it", role="primary")
        self.speak.clicked.connect(self._speak_text)
        line.addWidget(self.open_file, 0, Qt.AlignmentFlag.AlignBottom)
        line.addWidget(self.speak, 0, Qt.AlignmentFlag.AlignBottom)
        page.addWidget(self.composer)
        # All that is left of it in Text only, where nothing is said.
        self.use_file = Button("Use a recording…", icon="file", tip="Open a WAV or MP3 file")
        self.use_file.clicked.connect(self._open)
        self.only = QWidget()  # Hidden as a whole, or it would still take up room.
        only = box(self.only, horizontal=True, padding=(PAGE[0], 0, 0, 4))
        only.addWidget(self.use_file)
        only.addStretch()
        page.addWidget(self.only)
        self.stack.addWidget(said)

        self.voices = VoicesPanel()
        self.voices.setContentsMargins(*PAGE)
        self.voices.chosen.connect(self._choose_voice)
        self.voices.text_only.connect(lambda on: self._save({"speak": not on}))
        self.voices.connected.connect(self._connected)
        self.voices.sixtydb.connect(
            lambda voice: self._save({"sixtydb_voice_id": voice, "speak": True})
        )
        self.voices.problem.connect(lambda text: self.notify(text, error=True))
        self.voices.settings.connect(lambda: self.preferences(VOICE))
        self.voices.sampling.connect(self._sampling)
        self.voices.loaded.connect(self._voices_loaded)
        self.stack.addWidget(self.voices)

        self.settings = Settings(self._commit, self.session.configure, self._expiring)
        self.settings.setContentsMargins(0, *PAGE[1:])  # Its sections need the room on the left.
        self.settings.binding.connect(self._hold_binding)
        self.settings.unsaved.connect(lambda text: self.notify(text, error=True))
        self.settings.looked.connect(self._advise)
        self.stack.addWidget(self.settings)
        self.show_side(HISTORY)
        return side

    def _build_tray(self):
        self.tray = QSystemTrayIcon(tray_icon(self.windowIcon()), self)
        self.tray.setToolTip("S4TS")
        menu = QMenu(self)
        menu.aboutToShow.connect(self._actions)
        menu.addAction("Open S4TS", self.show_window)
        self.tray_record = menu.addAction("Start talking", lambda: self._tray_action("toggle"))
        self.tray_cancel = menu.addAction("Cancel", self._cancel)
        self.tray_replay = menu.addAction(
            "Play last line again", lambda: self._tray_action("replay")
        )
        menu.addSeparator()
        menu.addAction("Settings…", lambda: self.preferences())
        menu.addAction("Quit S4TS", self.quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._tray_click)

    def _tray_click(self, reason):
        if sys.platform == "darwin" and reason == QSystemTrayIcon.ActivationReason.Trigger:
            return
        if reason in {
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        }:
            self.show_window()

    def _tray_action(self, kind):
        if QApplication.activeModalWidget():
            return
        self._quieten()
        if kind == "replay":
            if latest := self.history.latest():
                self._replay(*latest)
        elif not self.session.busy and self._guide():
            self.show_window()
        else:
            self.session.send(kind, origin="tray")

    def _explain_tray(self):
        """Say once, ever, that closing the window didn't quit S4TS."""
        told = self.store.root / "tray-explained"
        if told.exists() or not self.tray.supportsMessages():
            return
        place = {"darwin": "menu bar", "win32": "notification area"}.get(sys.platform, "tray")
        keys = self._shortcut_text()
        self.tray.showMessage(
            "S4TS is still running",
            (f"You can still talk with {keys}. " if keys else "")
            + f"To quit, open the menu of its icon in the {place} and choose Quit S4TS.",
            self.windowIcon(),
        )
        self._note(told)

    def _note(self, path, text=""):
        """Remember something small. Nothing depends on it."""
        with contextlib.suppress(OSError):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, "utf-8")

    def show_side(self, index):
        for tab in self.nav.buttons():
            tab.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        # Tab goes to the open page's tab, and the arrow keys go from there to the others.
        self.nav.button(index).setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.nav.button(index).setChecked(True)
        self.stack.setCurrentIndex(index)
        if not self.session.busy:
            self._show_key()

    def preferences(self, section=None):
        self.show_window()
        self.show_side(SETTINGS)
        if section is not None:
            self.settings.open(section)

    # The global shortcut

    def _bind(self):
        self._shortcut_error = ""
        if self.integrations:
            self.hotkeys.start(self.cfg["shortcut"])
        self.settings.show_access(self._shortcut_error)
        self._idle()
        self._advise()

    def _hold_binding(self, held):
        """Keep the shortcut quiet while its field is waiting for new keys."""
        self._binding = held
        if held:
            self.hotkeys.stop()
        elif not self._quitting:
            self._bind()

    def _binding_failed(self, message):
        self._shortcut_error = message
        self.settings.show_access(message)
        self._idle()
        self._advise()

    def _shortcut_text(self):
        if self._shortcut_error:
            return ""
        return shortcut_name(self.cfg["shortcut"])

    # What still has to be set up

    def _missing(self, *, typed=False):
        """The next thing to set up before S4TS can work, as (kind, reason)."""
        c = self.cfg
        speaks = c["speak"] or typed
        scribe = c["recognizer"] == "elevenlabs" and not typed
        if speaks:
            if not self.keys[c["provider"]]:
                name = PROVIDERS[c["provider"]]
                return "key", f"Paste your {name} API key to give your words a voice."
            if not c["voice_id" if c["provider"] == "elevenlabs" else "sixtydb_voice_id"]:
                return "voice", "Choose the voice that will say your words."
            if self._voiceless() and self.voices.empty:
                return "voice", (
                    "Your account has no voices yet. Add one on elevenlabs.io, or paste a voice ID."
                )
            if self._voiceless() and self.voices.failed:
                return "voice", "S4TS couldn't load your voices. Choose the one to speak with."
        if scribe and not self.keys["elevenlabs"]:
            return "scribe", "Speech recognition is set to ElevenLabs, which needs an API key."
        if self.voices.refused and (scribe or (speaks and c["provider"] == "elevenlabs")):
            if self.store.key_source("elevenlabs") == "environment":
                name = ENV_VARS["elevenlabs"]
                return "fixed", (
                    f"ElevenLabs didn't accept the API key in {name}. Change it there, then start "
                    "S4TS again."
                )
            return "refused", "ElevenLabs didn't accept your API key. Use one that works."
        if c["recognizer"] == "hex" and not typed and not self._hex:
            return "hex", "Hex isn't installed. Install it, or let something else recognize speech."
        return None

    def _find_hex(self):
        """Look on disk only now and then: `_missing` is asked far too often for that."""
        self._hex = self.cfg["recognizer"] != "hex" or bool(local.find_hex())

    def _show_key(self):
        """Say on the talk key what it does now: talk, or lead to what is missing."""
        missing = self._missing()
        if not missing:
            hold = self.cfg["activation"] == "hold"
            self.record.show_state(
                "Hold to talk" if hold else "Start talking",
                quiet=self.session.busy,
                keys=self._shortcut_text(),
            )
            return
        kind = missing[0]
        text = {
            "key": f"Connect {PROVIDERS[self.cfg['provider']]}",
            "voice": "Choose a voice",
            "scribe": "Connect ElevenLabs",
            "refused": "Replace your API key",
            "fixed": "Check your API key",
            "hex": "Set up Hex",
        }[kind]
        # The Connect page has its own main button.
        connecting = kind == "key" and self.voices.key.isVisibleTo(self)
        self.record.show_state(text, quiet=connecting or self.session.busy)

    def _guide(self, *, typed=False):
        """Lead to the missing step instead of failing. True if something is missing."""
        missing = self._missing(typed=typed)
        if missing and missing[0] == "hex":
            self._find_hex()  # It may have been installed just now.
            missing = self._missing(typed=typed)
        elif missing and missing[0] == "refused":
            self.settings.leave()  # A better key may already be in its field.
            missing = self._missing(typed=typed)
        if not missing:
            return False
        kind = missing[0]
        sixty = self.cfg["provider"] == "sixtydb"
        if kind == "hex":
            self.preferences(RECOGNITION)
            self.settings.recognizer.setFocus()
        elif kind == "scribe" or (sixty and kind != "voice"):
            # Then the Voices page has no field for that key.
            self.preferences(VOICE)
            self.settings.secret["sixtydb" if kind == "key" else "elevenlabs"].setFocus()
        else:
            self.show_side(VOICES)
            if kind == "refused":
                self.voices.change_key()
            elif kind == "key":
                self.voices.key.setFocus()
            elif kind == "voice":
                self.voices.load_once(again=True)  # The connection may be back.
                (self.voices.sixty if sixty else self.voices.search).setFocus()
        self.notify("")  # The advice is what is missing, for as long as it is.
        return True

    # Showing the settings

    def _voice_name(self, *, whole=False):
        """The voice in use, short enough for a sentence unless it is wanted whole."""
        c = self.cfg
        # Nothing has been chosen before a service is connected and its voices are known.
        if not self.keys[c["provider"]] or self._voiceless():
            return NO_VOICE
        if c["provider"] == "sixtydb":
            return "60dB voice" if c["sixtydb_voice_id"] else NO_VOICE
        name = split_name(c["voice_name"])[0] or c["voice_id"] or NO_VOICE
        return name if whole or len(name) <= 24 else name[:23].rstrip() + "…"

    def _figure(self):
        c = self.cfg
        if not c["speak"]:
            return RULED
        if self._voice_name() == NO_VOICE:
            return LOOSE
        # History only knows a 60dB voice by its service.
        return figure("60dB" if c["provider"] == "sixtydb" else c["voice_name"] or c["voice_id"])

    def _refresh(self, *, keep_message=False):
        c = self.cfg
        self.voices.show_settings(c, self.keys)
        eleven = c["speak"] and c["provider"] == "elevenlabs" and self.keys["elevenlabs"]
        if eleven and self._unchosen():
            self.voices.load_once()  # The account may not have that voice.
        sources = {provider: self.store.key_source(provider) for provider in ENV_VARS}
        self.settings.show_settings(c, self.keys, sources)
        self._find_hex()
        self._describe()
        self._show_figure(self._figure())
        self.sound.show_devices(self._device("input"), self._device("output"))
        self.tray.setVisible(
            self.integrations and c["tray"] and QSystemTrayIcon.isSystemTrayAvailable()
        )
        if not self.session.busy:
            self._idle()
            if not keep_message or self._advising:
                self.notify("")

    def _describe(self):
        c = self.cfg
        name = self._voice_name(whole=True) if c["speak"] else "Text only"
        about = "" if c["speak"] else "Your words are written down, not spoken."
        if c["speak"] and c["provider"] == "elevenlabs" and name != NO_VOICE:
            about = self.voices.about()
        self.voice.show_text(name)
        self.about.show_text(about)
        self.change.setVisible(name != NO_VOICE)
        voice, hint = self._voice_name(), "Type something to say"
        if voice != NO_VOICE and len(voice) <= 14:  # More could wrap out of sight.
            hint = f"Type something for {voice} to say"
        self.editor.setPlaceholderText(hint)

    def _voices_loaded(self):
        if self._quitting:
            return
        self._describe()
        self._settle()
        if not self.session.busy:
            self._show_figure(self._figure())
            self._show_key()  # The key may have been refused.
            self._advise()

    def _device(self, kind):
        chosen = self.cfg[f"{kind}_id"]
        return audio.device_name(chosen) if chosen else "System default"

    def _choose_devices(self):
        self.sound.setEnabled(False)
        self._asked = asked = object()
        found, problems, waiting = {}, [], {"input", "output"}

        def look(kind):
            self.tasks.run(lambda: audio.devices(kind), lambda *got: show(kind, *got))

        def show(kind, devices, error):
            waiting.discard(kind)
            if error:
                problems.append(error)
            else:
                found[kind] = devices
            if waiting:
                return
            self.sound.setEnabled(not self.session.busy)
            if self._quitting or self.session.busy or self._asked is not asked:
                return
            if problems:
                self.notify(" ".join(dict.fromkeys(problems)), error=True)
            if "output" in found:
                self.settings.show_outputs(found["output"])
            if found:  # What went wrong with one of them doesn't get in the way of the other.
                menu = self.device_menu(found)
                spot = self.sound.mapToGlobal(QPoint(0, -menu.sizeHint().height() - 8))
                # Above this display there may be another one, where Qt would open it.
                top = self.sound.screen().availableGeometry().top()
                menu.popup(QPoint(spot.x(), max(top, spot.y())))

        for kind in tuple(waiting):
            look(kind)

    def device_menu(self, found):
        """What there is to choose from, for each kind that was `found`."""
        menu = Menu(self)
        menu.setMinimumWidth(COLUMN)
        menu.aboutToHide.connect(menu.deleteLater)
        for kind, title in (("input", "Microphone"), ("output", "Plays on")):
            if kind not in found:
                continue
            menu.addAction(title).setEnabled(False)
            chosen = self.cfg[f"{kind}_id"]
            choices = [("", "System default"), *found[kind]]
            if all(device != chosen for device, _ in choices):
                choices.append((chosen, f"{audio.device_name(chosen)} (not connected)"))
            for device, name in choices:
                action = menu.addAction(name.replace("&", "&&"))
                action.setCheckable(True)
                action.setChecked(device == chosen)
                action.triggered.connect(
                    lambda _=False, k=kind, d=device: self._save({f"{k}_id": d})
                )
            menu.addSeparator()
        menu.addAction("Use in a call or game…", lambda: self.preferences(CALLS))
        return menu

    # Changing the settings

    def _choose_voice(self, voice_id, name):
        self.voices.stop_sample()
        before, self._auto = self._auto, ""
        self._save({"voice_id": voice_id, "voice_name": name, "speak": True})
        if self.cfg["voice_id"] != voice_id:
            self._auto = before
        elif self._built_in():
            self._note(self._picked)  # Otherwise nobody could tell that it was chosen.
        else:
            with contextlib.suppress(OSError):
                self._picked.unlink(missing_ok=True)

    def _built_in(self):
        """Whether the voice is still the one S4TS starts with."""
        return (self.cfg["voice_id"], self.cfg["voice_name"]) == BUILT_IN

    def _unchosen(self):
        """Whether nobody chose the voice: it is the built-in one, or S4TS picked it."""
        return self._auto != "" and (self._built_in() or self.cfg["voice_id"] == self._auto)

    def _voiceless(self):
        """Whether nobody chose a voice, and S4TS couldn't pick one from the account."""
        there = self.voices
        if self.cfg["provider"] != "elevenlabs" or not self._unchosen():
            return False
        # Few accounts have the built-in voice, but one that S4TS picked was in the list.
        return there.empty or (self._built_in() and (there.failed or there.refused))

    def _own_voice(self):
        """A voice of this account, if nobody chose the current one and the account lacks it.

        Few accounts have the built-in voice, and the first try should work."""
        found = self.voices.voices
        if not self._unchosen() or any(voice.id == self.cfg["voice_id"] for voice in found):
            return {}
        return {"voice_id": found[0].id, "voice_name": found[0].name} if found else {}

    def _pick(self, voice, values=None, keys=None, *, keep_message=False):
        """Save a voice that S4TS picked, with other changes."""
        self._save((values or {}) | voice, keys, keep_message=keep_message)
        if voice and self.cfg["voice_id"] == voice["voice_id"]:
            self._auto = voice["voice_id"]
            self._note(self._picked, self._auto)

    def _settle(self):
        """Change what had to wait. A job uses the settings it started with."""
        if self.session.busy or self._quitting:
            return
        if key := self._new_key:
            self._new_key = ""
            self._connected(key, keep_message=True)
        if self.cfg["provider"] == "elevenlabs" and (voice := self._own_voice()):
            self._pick(voice, keep_message=True)

    def _connected(self, key, *, keep_message=False):
        if self.session.busy:
            self._new_key = key
            return
        values, keys = {"provider": "elevenlabs"}, {"elevenlabs": key}
        self._pick(self._own_voice(), values, keys, keep_message=keep_message)

    def _save(self, values, keys=None, *, keep_message=False):
        cfg = self.cfg | values
        if cfg == self.cfg and not keys:
            return
        try:
            self._commit(cfg, keys or {}, keep_message=keep_message)
        except (ValueError, RuntimeError) as exc:
            self._refresh()
            self.notify(str(exc), error=True)

    def _commit(self, data, changed, *, keep_message=False):
        old, problems = self.cfg, []
        cfg = self.session.configure(data)
        if cfg != old:
            try:
                self.store.write_settings(cfg)
            except (ValueError, RuntimeError) as exc:
                cfg = self.session.configure(old)
                if not changed:
                    raise
                problems.append(str(exc))
        failed = bool(problems)
        # Keys are kept elsewhere, so they can change even while the disk is full.
        unsaved, undeleted = [], []
        for provider, key in changed.items():
            stored = self.store.key_source(provider) == "keyring"
            if not self.store.set_key(provider, key):
                if key:
                    unsaved.append(PROVIDERS[provider])
                elif stored:
                    undeleted.append(PROVIDERS[provider])
            self.keys[provider] = self.store.key(provider)
        self.cfg = self.session.cfg = cfg
        self._refresh(keep_message=keep_message)
        if cfg["shortcut"] != old["shortcut"] and not self._binding:
            self._bind()
        if unsaved:
            problems.append(
                f"Your {' and '.join(unsaved)} key works until you quit. "
                "This computer's key store didn't accept it."
            )
        if undeleted:
            problems.append(
                f"S4TS stopped using your {' and '.join(undeleted)} key, but this computer's key "
                "store didn't delete it. It comes back the next time S4TS opens."
            )
        if cfg["history_days"] != old["history_days"]:
            try:
                self.history.change_retention(cfg["history_days"])
            except OSError:
                problems.append(
                    "Could not remove the saved history file. Check folder permissions."
                )
        if failed:
            raise RuntimeError(" ".join(problems))
        if problems:
            self.notify(" ".join(problems), error=True)

    # Actions

    def _quieten(self):
        """Settle edits and samples before a job, which works from a copy of the settings."""
        self.voices.stop_sample()
        if not self.session.busy:
            self.settings.flush()

    def _press_shortcut(self):
        if QApplication.activeModalWidget():
            return
        self._quieten()
        if not self.session.busy and self._guide():
            self.show_window()
            return
        self.session.send("press", origin="shortcut")

    def _press(self):
        if self.session.action == "record":
            self.session.send("stop")
            return
        self._quieten()
        if self.session.busy or not self._guide():
            self.session.send("press")

    def _refuse(self, origin):
        """Answer a press that came too early. The line in progress always goes on."""
        if origin == "shortcut" and self.cfg["overlay"]:
            self._overlay_active = True
        self._explain_wait(UNFINISHED)

    def _escape(self):
        self.voices.stop_sample()
        self._cancel()

    def _cancel(self):
        if self.session.busy:
            self.session.send("cancel")

    def _say(self, text, *, typed=False):
        if not text.strip():
            return
        if self.session.busy:
            self._refuse("typed")
            return
        self._quieten()
        if not self._guide(typed=True):
            self._sent = text if typed else None
            self.session.send("speak", text=text)

    def _speak_text(self):
        self._say(self.editor.toPlainText(), typed=True)

    def _try_again(self):
        self._quieten()
        if not self.session.busy and not self._guide():
            self.session.try_again()

    def _replay(self, clip, voice):
        if not self.session.busy:
            self._quieten()
            self._heard = voice
            self.session.send("replay", clip=clip)

    def _removed(self):
        self._actions()
        self._advise()

    def _expire(self):
        self.history.refresh()
        self._advise()

    def _expiring(self, days):
        self.session.configure(self.cfg)  # Starts the engine again if it has stopped.
        return self.history.expiring(days)

    def _sampling(self, voice):
        self.plate.show_voice(figure(voice.name) if voice else self._figure())
        if not self.session.busy:
            self.plate.show_mode("play" if voice else "idle")

    # Following a job

    def _actions(self):
        busy = self.session.busy
        self.speak.setEnabled(not busy and bool(self.editor.toPlainText().strip()))
        self.tray_replay.setEnabled(not busy and bool(self.history.latest()))
        self.tray_cancel.setEnabled(busy)
        listening = self.session.action == "record"
        self.tray_record.setEnabled(not busy or listening)
        self.tray_record.setText("Stop talking" if listening else "Start talking")
        # Each job uses the settings it started with, so they can't change until it ends.
        focused = self.focusWidget()
        for widget in (self.change, self.open_file, self.use_file, self.voices, self.settings):
            widget.setEnabled(not busy)
        self.sound.setEnabled(not busy)
        settings = self.settings
        if busy and focused and not self.focusWidget():
            settings.typing_in = focused
        elif not busy and (field := settings.typing_in):
            settings.typing_in = None
            # The shortcut's own field would switch the shortcut off.
            if not self.focusWidget() and field.isVisible() and field is not settings.bind:
                field.setFocus()
        self.history.set_busy(busy)
        speaks = self.cfg["speak"]
        self.composer.setVisible(speaks)
        self.only.setVisible(not speaks)
        self.history.offer(
            self._say_again() if speaks else "",
            calls=speaks and not is_cable(self._device("output")),
        )

    def _say_again(self):
        """Who would say a line that has no audio, which isn't always who said it first."""
        voice = self._voice_name()
        if voice == NO_VOICE:
            return "Say again"
        if self.cfg["provider"] == "sixtydb":
            return "Say again with 60dB"
        return f"Say again as {voice}"

    def _idle(self):
        if self.session.busy:
            return
        self.timer.stop()
        self.slow.stop()
        self._started = None
        self.below.setCurrentIndex(0)
        self.plate.show_mode("idle")
        self.overlay.plate.show_mode("idle")
        self._show_key()
        self.tray.setToolTip("S4TS")
        self._actions()

    def _says(self, action):
        sixty = self._heard == "60dB"
        voice = "Your voice" if sixty else split_name(self._heard)[0] or self._heard
        return {
            "record": "Opening the microphone",
            "capture": "Finishing the recording",
            "transcribe": "Working out what you said",
            "synthesize": "Making the voice" if sixty else f"Giving it to {voice}",
            "play": f"{voice} is speaking",
            "copy": "Copying the text",
            "paste": "Pasting the text",
        }[action]

    def _explain_wait(self, text):
        self.wait.setText(text)
        self._show_stage(self._doing)

    def _show_stage(self, text):
        self._doing = text
        self.stage.show_text(text)
        if self._overlay_active:
            self.overlay.show_stage(text, note=self.wait.text())

    def _listening(self):
        self._started = time.monotonic()
        self._show_stage("Listening")
        self._tick()

    def _tick(self):
        if self.session.action == "record" and self._started is not None:
            seconds = int(time.monotonic() - self._started)
            self.elapsed.setText(f"{seconds // 60}:{seconds % 60:02}")

    def _stage(self, cmd):
        action = cmd["action"]
        if action in MODES:
            self._working(cmd)
            return

        failed = action in {"error", "invalid"}
        self._unsaved = ""
        said = cmd.get("original") or cmd.get("spoken")
        if action == "done" or (failed and cmd.get("text") and said):
            self.history.finish(self.session.audio)
        elif failed and cmd.get("original"):
            self.history.show_unused(cmd["original"])
        else:
            self.history.drop_pending()
        # Whatever was typed meanwhile is the next line.
        if action == "done" and self._sent == self.editor.toPlainText():
            self.editor.replace("")
        self._sent = None
        if self._replaying:
            self._replaying = False
            self._describe()
            self._show_figure(self._figure())
        self._idle()
        message = {"done": "", "cancelled": "Cancelled", "replayed": ""}.get(
            action, cmd.get("message") or "Something went wrong."
        )
        if action == "done" and cmd["origin"] != "typed" and self.cfg["delivery"] != "none":
            pasted = cmd["origin"] == "shortcut" and self.cfg["delivery"] == "paste"
            message = "Pasted" if pasted else "Copied"
        if failed or not self._unsaved:  # Otherwise that is already what it says.
            self.notify(message, error=failed)
        if failed or self.settings.lost_cable():
            self._check_cable()
        if self._overlay_active:
            note = "Something went wrong. Open S4TS" if failed else message or "Done"
            if failed and self.session.unheard and not self.session.older:
                note = "Not recognized. Open S4TS to try again"
            self.overlay.show_stage(note, done=True)
            self._overlay_active = False

    def _working(self, cmd):
        action = cmd["action"]
        if self.below.currentIndex() == 0:
            if self.stack.currentIndex() == VOICES:
                self.show_side(HISTORY)
            self._overlay_active = self.cfg["overlay"] and (
                cmd["origin"] in {"shortcut", "tray"} or not self.isVisible()
            )
            self._origin = cmd["origin"]
            self._replaying = cmd["origin"] == "replay"
            if self._replaying:
                self.voice.show_text(split_name(self._heard)[0])
                self.about.show_text("")
                self._show_figure(figure(self._heard))
            else:
                c = self.cfg
                sixty = c["provider"] == "sixtydb"
                self._heard = "60dB" if sixty else c["voice_name"] or c["voice_id"]
            self.fade.stop()
            self.timer.start()
        self.elapsed.setText("")
        self.wait.setText("")
        self.slow.stop()
        if action == "transcribe":
            c = self.cfg
            if c["recognizer"] == "whisper" and not local.whisper_downloaded(c["whisper_model"]):
                self.wait.setText(
                    "The first time, Whisper has to download. That can take a few minutes."
                )
            else:
                self.slow.start()
        if action in {"synthesize", "copy", "paste"}:
            voice = self._heard if cmd["spoken"] else ""
            self.history.show_pending(cmd["text"], cmd["original"], voice, self._says(action))
        else:
            self.history.update_pending(self._says(action))
        self._show_stage(self._says(action))
        self.below.setCurrentIndex(1)
        for plate in (self.plate, self.overlay.plate):
            plate.show_mode(MODES[action])
        self.tray.setToolTip(f"S4TS: {self._says(action)}")
        if action == "record":
            hold = self.cfg["activation"] == "hold" and cmd["origin"] != "tray"
            self.record.show_state("Let go to finish" if hold else "Stop and say it", live=True)
            if not hold and not self.cfg["speak"]:
                self.record.show_state("Stop", live=True)
        else:
            self._show_key()
        self._actions()

    def _show_figure(self, shape):
        self.overlay.plate.show_voice(shape)
        if not self.voices.playing_id:  # A sample shows its own.
            self.plate.show_voice(shape)

    # Text and audio

    def _use_text(self, text):
        draft = self.editor.toPlainText().strip()
        self.show_side(HISTORY)
        self.editor.replace(text)
        self.editor.setFocus()
        if draft and draft != text.strip():
            undo = QKeySequence(QKeySequence.StandardKey.Undo)
            keys = undo.toString(QKeySequence.SequenceFormat.NativeText)
            self.notify(f"This replaced what you were typing. {keys} brings it back.")

    def _copy(self, text):
        if text:
            try:
                copy_text(text)
            except RuntimeError as exc:
                self.notify(str(exc), error=True)
            else:
                self.notify("Copied")

    def _open(self):
        if self.session.busy:
            return
        self._quieten()
        if self._guide():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Use a recording", "", "Speech (*.wav *.mp3)")
        if path:
            self.session.send("file", path=Path(path))

    def _save_audio(self, data):
        suffix = "wav" if data.startswith(b"RIFF") else "mp3"
        path, _ = QFileDialog.getSaveFileName(
            self, "Save audio", f"speech.{suffix}", f"{suffix.upper()} (*.{suffix})"
        )
        if not path:
            return
        if Path(path).suffix.lower() != f".{suffix}":
            path += f".{suffix}"
            # The file dialog only asked about the name without the ending.
            question = f"{Path(path).name} already exists. Replace it?"
            if Path(path).exists() and not confirm(self, "Save audio", question, "Replace"):
                return
        file = QSaveFile(path)
        if (
            not file.open(QIODevice.OpenModeFlag.WriteOnly)
            or file.write(data) != len(data)
            or not file.commit()
        ):
            self.notify("Could not save the audio file.", error=True)
        else:
            self.notify("Audio saved")

    def _history_problem(self, text):
        self._unsaved = text
        self.notify(text, error=True)

    def _check_cable(self):
        """Notice that the virtual cable is gone, such as after a restart on Linux."""
        if self.cfg["speak"] and is_cable(self._device("output")):
            self.settings.find_devices(anew=True)

    def _advice(self):
        """What to say under the key when nothing has just happened."""
        if missing := self._missing():
            return missing[1]
        if self.session.unheard:
            return "Your last recording wasn't recognized."
        if self._shortcut_error:
            return "The talk shortcut isn't working yet."
        if self.cfg["speak"] and is_cable(self._device("output")):
            if self.settings.lost_cable():
                return f"{self._device('output')} isn't connected, so nobody can hear you."
            return "Your voice goes to the other app, so you won't hear it here."
        if not self.history.entries:
            end = "Let go" if self.cfg["activation"] == "hold" else "Press again"
            if self.cfg["speak"]:
                return f"{end} when you're done, and {self._voice_name()} says it for you."
            return f"{end} when you're done to see your words."
        return ""

    def _offer(self):
        """A link for below the advice: its words, and the section of Settings it opens."""
        if self.session.unheard or self._missing():
            return None
        if self._shortcut_error:
            return "Fix the shortcut", SHORTCUT
        if not self.cfg["speak"]:
            return None
        if self.settings.lost_cable():
            return "Set up the cable again", CALLS
        if self.history.entries and not is_cable(self._device("output")):
            return "Use it in a call or game", CALLS
        return None

    def _advise(self):
        """Bring the advice up to date. A message in its place stays."""
        if self._advising:
            self.notify("")
        else:
            self._show_offer()

    def _show_offer(self):
        # Without its shortcut S4TS is half as useful, so that is worth saying beside anything.
        if offer := self._offer() if self._advising or self._shortcut_error else None:
            words, self._leads_to = offer
            self.fix.setText(words)
        self.fix.setVisible(bool(offer))

    def notify(self, text, *, error=False):
        self.fade.stop()
        self._advising = not text
        if text and not error:
            self.fade.start()
        self.status.setObjectName("warn" if error else "hint")
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)
        text = text or self._advice()
        self.status.setText(text)
        self.status.setVisible(bool(text))
        # Beside a message about a newer recording, "again" alone would mean that one.
        older = self.session.older and not self._advising
        self.again.setText("Try the earlier recording again" if older else "Try again")
        self.again.setVisible(bool(self.session.unheard))
        self._show_offer()

    # The window itself

    def show_window(self):
        # Bring it back the way it was: maximized and full screen stay as they are.
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in {QEvent.Type.ActivationChange, QEvent.Type.WindowStateChange}:
            self._relay()
        if event.type() == QEvent.Type.WindowStateChange and hasattr(self, "plate"):
            self.plate.look()
        returned = event.type() == QEvent.Type.ActivationChange and self.isActiveWindow()
        # A cable installed meanwhile should be noticed on return.
        if returned and hasattr(self, "settings") and self.settings.isVisible():
            self.settings.look_again()
        if returned and hasattr(self, "settings") and self.settings.lost_cable():
            self._check_cable()
        # So should Hex.
        if returned and not self.session.busy and self.cfg["recognizer"] == "hex":
            before = self._hex
            self._find_hex()
            if self._hex != before:
                self._show_key()
                self.notify("")

    def _relay(self):
        """The system may have been set to show less transparency, or the window have grown
        to the whole screen."""
        if root := self.centralWidget():
            self.glass.lay()
            root.update()

    def focusNextPrevChild(self, forward):
        """Tab goes through History before the text box, though its lines are made later."""
        area, last = self.history.area, self.history.options
        stops = area.focusPolicy() != Qt.FocusPolicy.NoFocus
        if self._ordered != [stops, *self.history.lines]:
            self._ordered = [stops, *self.history.lines]
            if stops:
                QWidget.setTabOrder(last, area)
                last = area
            for line in self.history.lines:
                for button in line.findChildren(QPushButton):
                    QWidget.setTabOrder(last, button)
                    last = button
        return super().focusNextPrevChild(forward)

    def sizeHint(self):
        return placement.OPENING

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.glass.lay()
        # On a short screen the plate gives way before the words above the key do.
        side = COLUMN - max(0, min(232, 660 - self.height()))
        self.plate.setFixedSize(COLUMN + 2 * EDGE, side + 2 * EDGE)

    def showEvent(self, event):
        super().showEvent(event)
        self._relay()  # In case Qt had to make a new window for it.

    def hideEvent(self, event):
        self._asked = None  # Nobody waits for that menu now. Minimizing hides it too.
        super().hideEvent(event)

    def closeEvent(self, event):
        # Qt can crash later if an error leaves this method.
        if not self._quitting and self.tray.isVisible():
            event.ignore()
            self._attempt(self._stay_in_tray)
            return
        self.shutdown()
        event.accept()

    def _stay_in_tray(self):
        self.voices.stop_sample()
        # Nobody could see that a hidden window is still listening. Other work finishes.
        if self.session.action == "record" and self._origin == "button":
            self._cancel()
        self.hide()
        if self.session.busy and self.cfg["overlay"]:
            self._overlay_active = True
            self._show_stage(self._doing)
        self._explain_tray()

    def _attempt(self, *steps):
        """Take every step, even if another one fails."""
        for step in steps:
            try:
                step()
            except Exception:
                logging.getLogger(__name__).exception("S4TS did not close properly.")

    def quit(self):
        self.shutdown()
        QApplication.quit()

    def shutdown(self):
        if self._quitting:
            return
        # Changes are only saved between jobs.
        self._attempt(self._cancel, self.settings.leave, lambda: placement.save(self, self._place))
        self._quitting = True
        for timer in (self.timer, self.fade, self.slow, self.expiry):
            timer.stop()
        self._attempt(
            self.voices.stop_sample,
            self.session.close,
            self.hotkeys.stop,
            restore_clipboard,
            self.overlay.close,
            self.tray.hide,
        )
