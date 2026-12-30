"""Connect a voice service, then hear and choose voices."""

import os
import re
import sys
from functools import lru_cache
from html import escape
from threading import Event

from PySide6.QtCore import (
    QAbstractListModel,
    QModelIndex,
    QRect,
    QRectF,
    QSize,
    Qt,
    QUrl,
    Signal,
)
from PySide6.QtGui import QColor, QDesktopServices, QFont, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QGridLayout,
    QLineEdit,
    QListView,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QToolButton,
    QToolTip,
    QWidget,
)

from . import audio
from .catalog import BUILT_IN, Voice, split_name
from .controller import Tasks
from .plate import engraving, figure
from .storage import ENV_VARS
from .style import Button, Page, Switch, box, finish, glyph, label, row, rule, scrolled

KEYS_PAGE = "https://elevenlabs.io/app/developers/api-keys"
VOICE_ID = re.compile(r"[A-Za-z0-9]{20}|(?=.*\d)[A-Za-z0-9_-]{8,64}")
KEYCHAIN = {"darwin": "your Mac's Keychain", "win32": "Windows Credential Manager"}.get(
    sys.platform, "your system's key store"
)
HEIGHT = 66


def _key_is_fixed():
    """An environment variable wins over any key that is entered here."""
    return bool(os.environ.get(ENV_VARS["elevenlabs"], "").strip())


def _sample(address):
    from .eleven import fetch_sample

    return fetch_sample(address)


class _Voices(QAbstractListModel):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.used = ""  # The ID of the voice in use, or "" in Text only.

    def show(self, rows, used):
        changed, self.used = used != self.used, used
        if rows != self.rows:  # Choosing a voice must not move the list.
            self.beginResetModel()
            self.rows = rows
            self.endResetModel()
        elif changed and rows:
            self.dataChanged.emit(self.index(0), self.index(len(rows) - 1))

    def rowCount(self, parent=QModelIndex()):  # noqa: B008 - Qt's signature
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if index.isValid() and index.row() < len(self.rows):
            voice = self.rows[index.row()]
            name, about = split_name(voice.name)
            about = about or voice.about
            if role in {Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole}:
                used = "in use" if voice.id == self.used else ""
                return ", ".join(part for part in (name, about, used) if part)
            if role == Qt.ItemDataRole.ToolTipRole:  # The row may have cut these.
                lines = (name, about, f"Voice ID {voice.id}")
                return "<br>".join(escape(line) for line in lines if line)
        return None


class _Row(QStyledItemDelegate):
    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel

    def sizeHint(self, *_):
        return QSize(200, HEIGHT)

    @staticmethod
    def sample_area(rect):
        return QRect(rect.right() - 46, rect.center().y() - 17, 36, 36)

    def paint(self, p, option, index):
        look, voice = finish(), self.panel.model.rows[index.row()]
        chosen = voice.id == self.panel.model.used
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        focus = bool(option.state & QStyle.StateFlag.State_HasFocus)
        rect = option.rect.adjusted(0, 1, -10, -1)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if chosen or hover:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(look.chosen if chosen else look.hover))
            p.drawRoundedRect(rect, 10, 10)
        if focus:
            p.setPen(QColor(look.focus))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(rect).adjusted(0.5, 0.5, -0.5, -0.5), 10, 10)
        size = 46
        ratio = option.widget.devicePixelRatioF()
        mark = engraving(figure(voice.name), size, ratio)
        p.drawPixmap(rect.left() + 9, rect.center().y() - size // 2, mark)

        name, about = split_name(voice.name)
        about = about or voice.about
        left = rect.left() + 9 + size + 14
        words = QRect(left, rect.top(), rect.right() - 54 - left, rect.height())
        font = QFont(option.font)
        font.setWeight(QFont.Weight.DemiBold)
        font.setPixelSize(15)
        half = rect.height() // 2
        p.setFont(font)
        p.setPen(QColor(look.ink))
        elide = Qt.TextElideMode.ElideRight
        text = p.fontMetrics().elidedText(name, elide, words.width())
        top = words.adjusted(0, 0, 0, -half) if about else words
        low = Qt.AlignmentFlag.AlignBottom if about else Qt.AlignmentFlag.AlignVCenter
        p.drawText(top.adjusted(0, 0, 0, 1 if about else 0), low, text)
        if about:
            font.setWeight(QFont.Weight.Normal)
            font.setPixelSize(13)
            p.setFont(font)
            p.setPen(QColor(look.soft))
            text = p.fontMetrics().elidedText(about, elide, words.width())
            p.drawText(words.adjusted(0, half + 3, 0, 0), Qt.AlignmentFlag.AlignTop, text)

        area = self.sample_area(rect)
        playing = voice.id == self.panel.playing_id
        if voice.sample:
            cursor = option.widget.viewport().mapFromGlobal(option.widget.cursor().pos())
            if hover and area.contains(cursor):
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(look.panel))
                p.drawEllipse(area)
            icon = glyph("stop" if playing else "play", look.ink if hover or playing else look.soft)
            p.drawPixmap(area.center().x() - 8, area.center().y() - 8, icon)
        p.restore()

    def helpEvent(self, event, view, option, index):
        area = self.sample_area(option.rect.adjusted(0, 1, -10, -1))
        if index.isValid() and area.contains(event.pos()):
            if self.panel.model.rows[index.row()].sample:
                QToolTip.showText(event.globalPos(), "Hear a sample", view)
            return True
        return super().helpEvent(event, view, option, index)


class _List(QListView):
    def __init__(self, panel):
        super().__init__()
        self.panel = panel
        self._pressed = None
        self.setMouseTracking(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setUniformItemSizes(True)
        self.setAccessibleName("Voices")
        self.setAccessibleDescription("Press Enter to use a voice, or Space to hear it")

    def _hit(self, event):
        """The voice under the pointer, and what a click there does with it."""
        point = event.position().toPoint()
        index = self.indexAt(point)
        if event.button() != Qt.MouseButton.LeftButton or not index.isValid():
            return None
        voice = self.panel.model.rows[index.row()]
        area = _Row.sample_area(self.visualRect(index).adjusted(0, 1, -10, -1))
        if voice.sample and area.contains(point):
            return voice, self.panel.play_sample
        return voice, self.panel.choose

    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        self._pressed = self._hit(event)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        pressed, self._pressed = self._pressed, None
        if pressed and pressed == self._hit(event):
            voice, act = pressed
            act(voice)

    def mouseMoveEvent(self, event):
        super().mouseMoveEvent(event)
        # Qt redraws a row when the pointer enters it, but not on the way to its button.
        self.viewport().update(self.visualRect(self.indexAt(event.position().toPoint())))

    def keyPressEvent(self, event):
        index = self.currentIndex()
        keys = {
            Qt.Key.Key_Return: self.panel.choose,
            Qt.Key.Key_Enter: self.panel.choose,
            Qt.Key.Key_Space: self.panel.play_sample,
        }
        if index.isValid() and event.key() in keys:
            if not event.isAutoRepeat():
                keys[event.key()](self.panel.model.rows[index.row()])
            return
        super().keyPressEvent(event)


class VoicesPanel(QWidget):
    chosen = Signal(str, str)
    text_only = Signal(bool)
    connected = Signal(str)  # An ElevenLabs key to save.
    sixtydb = Signal(str)  # A 60dB voice ID to save.
    problem = Signal(str)
    settings = Signal()
    loaded = Signal()  # After every attempt to load the list for the key in use.
    sampling = Signal(object)  # The voice being heard, or None.

    def __init__(self):
        super().__init__()
        self.tasks = Tasks(self)
        self.voices = []
        self.refused = False  # ElevenLabs rejected the key in use.
        self.chosen_id = self.chosen_name = ""
        self.playing_id = ""
        self.level = 0.0
        self.volume = 1.0
        self._service = self._key = ""
        self._loaded_key = None  # The key that the voices and the error belong to.
        self._error = ""
        self.empty = False  # Whether the account has no voices, as far as is known.
        self._loading = self._trying = None  # Only the latest request may answer.
        self._changing = False  # The Connect page is open although there is a key.
        self._stop: Event | None = None
        self._sample = lru_cache(maxsize=8)(_sample)
        layout = box(self, gap=0)
        self.pages = QStackedWidget()
        layout.addWidget(self.pages, 1)
        connect = scrolled(self._connect_page())
        connect.verticalScrollBar().setProperty("apart", True)  # From the page's own edge.
        self.pages.addWidget(connect)
        self.pages.addWidget(self._list_page())
        self.pages.addWidget(self._sixtydb_page())
        layout.addWidget(rule())
        self.quiet = Switch("Text only")
        self.quiet.setAccessibleDescription("Write down what I say without speaking it")
        self.quiet.toggled.connect(self._toggled)
        self._matching = False  # The switch follows the settings, instead of changing them.
        foot = box(padding=(0, 12, 0, 0), gap=0)
        foot.addWidget(self.quiet)
        foot.addWidget(label("Write down what you say without speaking it.", "hint"))
        layout.addLayout(foot)

    def _connect_page(self):
        page = Page()
        layout = box(page, padding=(0, 16, 0, 0), gap=10)
        layout.addWidget(label("Connect ElevenLabs", "heading"))
        layout.addWidget(
            label(
                "The voices come from your ElevenLabs account. Paste an API key, which works "
                "like a password for S4TS.",
                wrap=True,
            )
        )
        layout.addSpacing(4)
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setAccessibleName("ElevenLabs API key")
        self.key.setPlaceholderText("Paste your API key")
        self.key.textChanged.connect(self._reset_connect)
        self.key.returnPressed.connect(self._connect)
        self.join = Button("Connect", role="primary")
        self.join.clicked.connect(self._connect)
        layout.addLayout(row(self.key, self.join, gap=8))
        self.trouble = label("", "warn", wrap=True)
        self.trouble.hide()
        layout.addWidget(self.trouble)
        get = Button("Get an API key", role="link")
        get.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(KEYS_PAGE)))
        self.anyway = Button("Save this key anyway", role="link")
        self.anyway.clicked.connect(lambda: self._use(self.key.text().strip()))
        self.anyway.hide()
        self.back = Button("Keep the current key", role="link")
        self.back.clicked.connect(self._keep_key)
        layout.addLayout(row(get, self.anyway, self.back, None, gap=18))
        layout.addSpacing(2)
        layout.addWidget(label("When you create the key, turn on:", "hint"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(24)
        grid.setVerticalSpacing(4)
        grid.setColumnStretch(1, 1)
        for i, (name, access) in enumerate(
            (
                ("Text to Speech", "Access"),
                ("Voices", "Read"),
                ("Speech to Text", "Access, only for Scribe speech recognition"),
            )
        ):
            grid.addWidget(label(name), i, 0)
            grid.addWidget(label(access, "hint"), i, 1)
        layout.addLayout(grid)
        layout.addWidget(label(f"S4TS keeps the key in {KEYCHAIN}.", "hint", wrap=True))
        layout.addSpacing(2)
        self.next = label(
            "Next: hear your voices, choose one, and use it in a call or game.", wrap=True
        )
        layout.addWidget(self.next)
        layout.addStretch()
        return page

    def _list_page(self):
        page = QWidget()
        layout = box(page, gap=10)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search voices or paste a voice ID")
        self.search.setAccessibleName("Search voices or paste a voice ID")
        self.search.setClearButtonEnabled(True)
        self.search.findChild(QToolButton).setAccessibleName("Clear search")
        self.search.textChanged.connect(self._filter)
        self.search.returnPressed.connect(self._choose_found)
        self.reload = Button(icon="retry", role="icon", tip="Reload voices")
        self.reload.clicked.connect(self.load)
        layout.addLayout(row(self.search, self.reload, gap=6))
        self.status = label("", "hint", wrap=True)
        layout.addWidget(self.status)
        self.change = Button("Change key", role="link")
        self.change.clicked.connect(self.change_key)
        self.change.hide()
        layout.addLayout(row(self.change, None))
        self.model = _Voices()
        self.list = _List(self)
        self.list.setModel(self.model)
        self.list.setItemDelegate(_Row(self))
        layout.addWidget(self.list, 1)
        layout.addStretch()  # Without voices, a message stays under the search field.
        return page

    def _sixtydb_page(self):
        page = QWidget()
        layout = box(page, padding=(0, 22, 0, 0), gap=10)
        layout.addWidget(label("60dB voice", "heading"))
        layout.addWidget(
            label("Enter the ID of the voice to use from your 60dB account.", wrap=True)
        )
        self.sixty = QLineEdit()
        self.sixty.setPlaceholderText("60dB voice ID")
        self.sixty.setAccessibleName("60dB voice ID")
        use = Button("Use voice", role="primary")
        use.clicked.connect(self._use_sixty)
        self.sixty.returnPressed.connect(use.click)
        layout.addLayout(row(self.sixty, use, gap=8))
        self.sixty_key = label("", "warn", wrap=True)
        layout.addWidget(self.sixty_key)
        change = Button("Change service or key", role="link")
        change.clicked.connect(self.settings)
        layout.addLayout(row(change, None))
        layout.addStretch()
        return page

    def show_settings(self, cfg, keys):
        """Match the saved settings, however they were changed."""
        self.volume = cfg["volume"]
        self._matching = True
        self.quiet.setChecked(not cfg["speak"])
        self._matching = False
        self.chosen_id, self.chosen_name = cfg["voice_id"], cfg["voice_name"]
        self._service = cfg["provider"]
        if keys["elevenlabs"] != self._key or self._service == "sixtydb":
            self._changing = False
        self._key = keys["elevenlabs"]
        if self._key != self._loaded_key:
            self.stop_sample()
            self.voices, self._loaded_key = [], None
            self._error, self.refused, self._loading = "", False, None
            self.empty = False
        # A voice ID that is still being typed stays.
        if not self.sixty.isModified() or self.sixty.text().strip() == cfg["sixtydb_voice_id"]:
            self.sixty.setText(cfg["sixtydb_voice_id"])
        self.sixty_key.setText("" if keys["sixtydb"] else "Add your 60dB key in Settings.")
        self._filter()
        self._show_page()

    def _toggled(self, on):
        if not self._matching:
            self.text_only.emit(on)

    def _show_page(self):
        if self._service == "sixtydb":
            page = 2
        else:
            page = 1 if self._key and not self._changing else 0
        self.back.setVisible(bool(self._key))
        if page:
            self.key.clear()  # This also drops an attempt to connect.
        self.pages.setCurrentIndex(page)
        if self.isVisible():
            self.load_once()

    def change_key(self):
        """Ask for another ElevenLabs key. The current one stays until that works."""
        if _key_is_fixed():
            return
        self._changing = True
        self._show_page()
        self.key.setFocus()

    def _keep_key(self):
        self._changing = False
        self._show_page()
        self.search.setFocus()

    def showEvent(self, event):
        super().showEvent(event)
        self.load_once(again=True)

    def hideEvent(self, event):
        self.stop_sample()
        super().hideEvent(event)

    @property
    def failed(self):
        """Whether the voices could not be loaded, though the key may be fine."""
        return bool(self._error) and not self.refused

    def load_once(self, *, again=False):
        """Load the voices of this key, unless that was tried. `again` repeats what failed."""
        if (
            self.pages.currentIndex() == 1
            and not self._loading
            and (self._loaded_key is None or (again and (self.failed or self.empty)))
        ):
            self.load()

    def _fetch(self, key, finish):
        refused = False

        def load():
            nonlocal refused
            from .eleven import RejectedKeyError, list_voices

            try:
                return list_voices(key)
            except RejectedKeyError:
                refused = True
                raise

        self.tasks.run(load, lambda voices, error: finish(voices, error, refused))

    def _reset_connect(self):
        """Forget the last attempt, which was about another key than the one in the field."""
        self._trying = None
        self.join.setEnabled(True)
        self.join.setText("Connect")
        self.trouble.hide()
        self.anyway.hide()
        self.next.show()

    def _connect(self):
        key = self.key.text().strip()
        if not key:
            self.key.setFocus()
            return
        if self._trying:
            return
        self._reset_connect()
        self._trying = attempt = object()
        self.join.setEnabled(False)
        self.join.setText("Connecting…")

        def finish(voices, error, refused):
            if self._trying is not attempt:
                return
            self._reset_connect()
            if error:
                self.trouble.setText(error)
                self.next.hide()  # It would not fit in a small window.
                self.trouble.show()
                # A key limited to speech can't list voices, yet it can still say things.
                self.anyway.setVisible(not refused)
                return
            self.voices, self._loaded_key = voices, key
            self._error, self.refused, self._loading = "", False, None
            self.empty = not voices
            self._use(key)
            if self._key == key:
                self._show_chosen()
                self.loaded.emit()

        self._fetch(key, finish)

    def _use(self, key):
        self.connected.emit(key)
        if self._key == key:  # If it wasn't saved, it stays in the field.
            self._changing = False
            self._show_page()

    def load(self):
        key = self._loaded_key = self._key
        if not key:
            return
        self._loading = attempt = object()
        self._show_status()

        def finish(voices, error, refused):
            if self._loading is not attempt:
                return
            self._loading = None
            self._error, self.refused = error or "", refused
            self.empty = not error and not voices
            if not error:
                self.voices = voices
            self._filter()
            if not error:
                self._show_chosen()
            self.loaded.emit()

        self._fetch(key, finish)

    def _show_chosen(self):
        for i, voice in enumerate(self.model.rows):
            if voice.id == self.chosen_id:
                self.list.setCurrentIndex(self.model.index(i))
                self.list.scrollTo(self.model.index(i))

    def _filter(self):
        query = self.search.text().strip()
        words = query.casefold().split()
        voices = list(self.voices)
        chosen = (self.chosen_id, self.chosen_name) != BUILT_IN  # Nobody chose that one.
        if self.chosen_id and chosen and all(voice.id != self.chosen_id for voice in voices):
            voices.insert(0, Voice(self.chosen_id, self.chosen_name or self.chosen_id))
        rows = [
            voice
            for voice in voices
            if all(word in f"{voice.name} {voice.about} {voice.id}".casefold() for word in words)
        ]
        if not rows and VOICE_ID.fullmatch(query):
            rows = [Voice(query, query, "Use this voice ID")]
        self.model.show(rows, "" if self.quiet.isChecked() else self.chosen_id)
        self.list.setVisible(bool(rows))
        self._show_status()

    def _show_status(self):
        query = self.search.text().strip()
        fixed = _key_is_fixed()
        text = ""
        if self._loading:
            text = "Loading your voices…"
        elif self._error:
            text = self._error
            if not self.refused:
                text += " You can still paste a voice ID above."
            elif fixed:
                text += f" Change it in {ENV_VARS['elevenlabs']}, then start S4TS again."
        elif self._loaded_key is not None and not self.model.rows:
            text = "This account has no voices yet. Add one on elevenlabs.io, then reload."
            if query:
                shown = query if len(query) <= 40 else f"{query[:39]}…"
                text = f"No voices match “{shown}”."
        self.status.setObjectName("warn" if self._error and not self._loading else "hint")
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)
        self.status.setText(text)
        self.status.setVisible(bool(text))
        self.reload.setEnabled(not self._loading)
        self.change.setVisible(bool(self._error) and not self._loading and not fixed)

    def _choose_found(self):
        """Enter takes the only match. With several, it moves on to the list."""
        if not self.search.text().strip() or not self.model.rows:
            return
        if len(self.model.rows) == 1:
            self.choose(self.model.rows[0])
        else:
            self.list.setCurrentIndex(self.model.index(0))
            self.list.setFocus(Qt.FocusReason.TabFocusReason)

    def _use_sixty(self):
        if voice := self.sixty.text().strip():
            self.sixtydb.emit(voice)
        else:
            self.sixty.setFocus()

    def about(self):
        """Describe the chosen voice, once the list has loaded."""
        about = split_name(self.chosen_name)[1]
        found = next((voice for voice in self.voices if voice.id == self.chosen_id), None)
        return about or (found.about if found else "")

    def choose(self, voice):
        name = "" if voice.name == voice.id else voice.name
        self.chosen.emit(voice.id, name)

    def play_sample(self, voice):
        """Samples are for you, so they use the system's speakers, never a call."""
        playing = self.playing_id
        self.stop_sample()
        if not voice.sample or playing == voice.id:
            return
        stop = self._stop = Event()
        self.playing_id = voice.id
        self.list.viewport().update()
        self.sampling.emit(voice)

        def meter(level):
            if not stop.is_set():
                self.level = level

        def work():
            audio.check_private(audio.default_output())
            clip = self._sample(voice.sample)
            # The system may play elsewhere by now, so that is checked again.
            audio.play(clip, "", self.volume, stop, meter, private=True)

        def finish(_, error):
            if self._stop is stop:
                self.stop_sample()
                if error:
                    self.problem.emit(error)

        self.tasks.run(work, finish)

    def stop_sample(self):
        if self._stop:
            self._stop.set()
            self._stop = None
            self.playing_id = ""
            self.level = 0.0
            self.list.viewport().update()
            self.sampling.emit(None)
