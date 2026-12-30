"""Settings. Every change applies as soon as it is made and valid."""

import sys
from pathlib import Path
from threading import Event

from PySide6.QtCore import QEvent, QPointF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QKeySequence, QPainter, QPen
from PySide6.QtWidgets import (
    QFileDialog,
    QGridLayout,
    QKeySequenceEdit,
    QLineEdit,
    QPlainTextEdit,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QWidget,
)

from . import audio, cables, local, shortcuts
from .controller import Tasks
from .glass import Tabs
from .history import MAX_LINES
from .storage import ENV_VARS, read_legacy
from .style import Button, Picker, Switch, box, confirm, finish, label, row, rule, scrolled

RECOGNIZERS = {
    "whisper": "Whisper, on this computer",
    "hex": "Hex, on this computer",
    "elevenlabs": "ElevenLabs Scribe, online",
}
PROVIDERS = {"elevenlabs": "ElevenLabs", "sixtydb": "60dB"}
MODELS = {
    "eleven_flash_v2_5": "Flash v2.5, fastest",
    "eleven_multilingual_v2": "Multilingual v2",
    "eleven_v3": "Eleven v3",
    "eleven_v4": "Eleven v4",
    "eleven_v4_turbo": "Eleven v4 Turbo",
}
WHISPER = {
    "tiny": "Tiny, fastest",
    "base": "Base",
    "small": "Small",
    "medium": "Medium",
    "large-v3": "Large v3, most accurate",
    "turbo": "Turbo",
}
RETENTION = {0: "Until I quit", 1: "24 hours", 7: "7 days", 30: "30 days"}
LISTS = ("vocabulary", "replacements")
DELIVERY = {"none": "Do nothing", "copy": "Copy the text", "paste": "Paste the text at the cursor"}
TITLES = 142  # The width of the column that names each setting.
SECTIONS = ("Voice", "Calls and games", "Shortcut", "Recognition", "Text")
VOICE, CALLS, SHORTCUT, RECOGNITION, TEXT = range(5)
LOOK_AGAIN = {CALLS: 3000, RECOGNITION: 500}  # How often each changes by itself, in ms.


def _lines(count):
    return "1 line" if count == 1 else f"{count} lines"


def _all(names):
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)


def _size(count):
    """The size of a download, in the units that computers and websites show."""
    return f"{count / 1e9:.1f} GB" if count >= 1e9 else f"{count / 1e6:.0f} MB"


def _restyle(widget, role):
    if widget.objectName() != role:
        widget.setObjectName(role)
        widget.style().unpolish(widget)
        widget.style().polish(widget)


class Badge(QWidget):
    """The number of a step, or a check mark once it is done."""

    def __init__(self, number):
        super().__init__()
        self.setObjectName("title")
        self.setFixedSize(26, 18)  # Level with the first line of the title.
        self.number = number
        self.done = self.current = False

    def show_state(self, *, done, current):
        self.done, self.current = done, current
        self.setAccessibleName(f"Step {self.number}, done" if done else f"Step {self.number}")
        self.update()

    def paintEvent(self, _):
        look = finish()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(look.ink if self.current else look.soft), 1.7))
        if self.done:
            p.drawPolyline([QPointF(1, 9.5), QPointF(5, 13.5), QPointF(12.5, 5)])
        else:
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignVCenter, str(self.number))
        p.end()


class Settings(QWidget):
    binding = Signal(bool)  # True while the shortcut field needs the keys to itself.
    unsaved = Signal(str)  # Settings was left while something in it is not saved.
    looked = Signal()  # Other devices for sound are connected than before.

    def __init__(self, commit, check, expiring):
        """`commit` saves settings and keys, `check` raises ValueError for settings that can't
        be used, and `expiring` counts the lines that another history setting would delete."""
        super().__init__()
        self.commit, self.check, self.expiring = commit, check, expiring
        self.cfg, self.keys, self.sources = {}, {}, {}
        self.tasks = Tasks(self)
        self.values = {}
        self.fields = {}
        self.secret = {}
        self.typing_in = None  # The field that a job took the cursor from, to return it.
        self.remove = {}
        self.problems = {}  # For each field that can be refused: its name, itself, a label
        # and the section it is in.
        self.outputs = None  # Not known yet.
        self._looking = None  # The search for devices that is going on.
        self._anew = False  # Look again after that one.
        self._shown = {}  # What each field held when it last matched the saved settings.
        self._refused = {}
        self._failure = ""
        self._notice = "", "hint"
        self._preparing = set()
        self._unprepared = {}  # What went wrong, and if the model was on this computer then.
        self._loading = True
        self._delay = QTimer(self, singleShot=True, interval=450)
        self._delay.timeout.connect(lambda: self.apply(typing=True))
        self._watch = QTimer(self)
        self._watch.timeout.connect(self.look_again)
        layout = box(self, gap=10)
        chips = Tabs(SECTIONS, "chip")
        self.nav = chips.group
        chips.layout().setContentsMargins(2, 0, 0, 0)  # Its words start where the others do.
        layout.addWidget(chips)
        self.warning = label("", "warn", wrap=True)
        self.warning.setContentsMargins(14, 0, 0, 0)
        self.warning.hide()
        layout.addWidget(self.warning)
        self.pages = QStackedWidget()
        # The pages scroll, so a message above them takes its room from them alone.
        self.pages.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Ignored)
        layout.addWidget(self.pages, 1)
        self.nav.idClicked.connect(self.open)
        self._voice()
        self._calls()
        self._shortcut()
        self._recognition()
        self._text()
        self.open(VOICE)

    # Building blocks

    def _page(self):
        page = QWidget()
        self.pages.addWidget(scrolled(page))
        layout = box(page, padding=(14, 10, 14, 14), gap=6)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        return layout

    def _setting(self, layout, title, control, hint="", *, key=""):
        """One row: what it is on the left, its value on the right. A `key` can be refused."""
        whole = QWidget()
        grid = QGridLayout(whole)
        grid.setContentsMargins(0, 5, 0, 5)
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(5)
        grid.setColumnMinimumWidth(0, TITLES)
        grid.setColumnStretch(1, 1)
        name = label(title)
        grid.addWidget(name, 0, 0)
        if isinstance(control, QWidget):
            control.setAccessibleName(title)
            if isinstance(control, Picker):
                # Outside Windows, Qt gives screen readers the choice instead of this name.
                name.setBuddy(control)
                if sys.platform == "darwin":
                    control.setAccessibleDescription(title)
            grid.addWidget(control, 0, 1)
        else:
            grid.addLayout(control, 0, 1)
            # Level with the slider, not with the words below it.
            name.setMinimumHeight(control.itemAt(0).sizeHint().height())
            grid.setAlignment(name, Qt.AlignmentFlag.AlignTop)
        if hint:
            grid.addWidget(
                hint if isinstance(hint, QWidget) else label(hint, "hint", wrap=True), 1, 1
            )
        if key:
            grid.addWidget(self._problem(key, title, control), 2, 1)
        layout.addWidget(whole)
        return whole

    def _problem(self, key, title, field):
        """Where to say why a field was refused."""
        reason = label("", "warn", wrap=True)
        reason.hide()
        self.problems[key] = title, field, reason, self.pages.count() - 1
        return reason

    def _combo(self, key, options, changed=None):
        combo = Picker()
        combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        for value, title in options.items():
            combo.addItem(title, value)

        def show(value):
            if combo.findData(value) < 0:
                combo.addItem(f"{value} (unavailable)", value)
            combo.setCurrentIndex(combo.findData(value))

        self.values[key], self.fields[key] = combo.currentData, show
        combo.currentIndexChanged.connect(changed or self._changed)
        return combo

    def _field(self, key, placeholder):
        field = QLineEdit()
        field.setPlaceholderText(placeholder)
        self.values[key], self.fields[key] = lambda: field.text().strip(), field.setText
        field.textEdited.connect(self._later)
        field.editingFinished.connect(self.flush)
        return field

    def _switch(self, key, text):
        switch = Switch(text)
        self.values[key], self.fields[key] = switch.isChecked, switch.setChecked
        switch.toggled.connect(self._changed)
        return switch

    def _slider(self, name, key, low="", high="", minimum=0, maximum=100):
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setAccessibleName(name)
        slider.setRange(minimum, maximum)
        slider.wheelEvent = lambda event: event.ignore()
        number = label("", "hint")
        number.setFixedWidth(44)
        number.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        def update(value):
            number.setText(f"{value / 100:.2f}×" if key == "speed" else f"{value}%")

        slider.valueChanged.connect(update)
        slider.valueChanged.connect(self._later)
        slider.sliderReleased.connect(self.flush)
        update(slider.value())
        self.values[key] = lambda: slider.value() / 100
        self.fields[key] = lambda value: slider.setValue(round(value * 100))
        line = box(gap=0)
        line.addLayout(row(slider, number, gap=10))
        if low:
            ends = row(label(low, "hint"), None, label(high, "hint"))
            ends.setContentsMargins(0, 0, 54, 0)
            line.addLayout(ends)
        return line

    def _key_setting(self, layout, provider):
        name = f"{PROVIDERS[provider]} API key"
        field = self.secret[provider] = QLineEdit()
        field.setEchoMode(QLineEdit.EchoMode.Password)
        field.setAccessibleName(name)
        # Half a key must never replace a working one, so wait until the field is left.
        field.editingFinished.connect(lambda: self._key_entered(provider))
        field.installEventFilter(self)
        remove = self.remove[provider] = Button("Remove key", role="chip")
        remove.setAccessibleName(f"Remove {name}")
        remove.clicked.connect(lambda: self._remove_key(provider))
        return self._setting(layout, name, row(field, remove, gap=6))

    # Sections

    def _voice(self):
        layout = self._page()
        self.provider = self._combo("provider", PROVIDERS)
        self._setting(layout, "Voice service", self.provider)
        self.eleven_key = self._key_setting(layout, "elevenlabs")
        self.sixty_key = self._key_setting(layout, "sixtydb")
        self._setting(layout, "Volume", self._slider("Volume", "volume"))
        self.tuning = QWidget()
        layout.addWidget(self.tuning)
        tuning = box(self.tuning, gap=6)
        tuning.addSpacing(6)
        tuning.addWidget(rule())
        tuning.addSpacing(6)
        self.tts = self._combo("tts_model", MODELS)
        self._setting(tuning, "Voice model", self.tts)
        self.stability = self._setting(
            tuning, "Delivery", self._slider("Delivery", "stability", "Expressive", "Steady")
        )
        self.similarity = self._setting(
            tuning,
            "Likeness",
            self._slider("Likeness", "similarity", "Loose", "Close to the original"),
        )
        self.speed = self._setting(
            tuning, "Speed", self._slider("Speed", "speed", "Slower", "Faster", 70, 120)
        )
        self.model_note = label("", "hint", wrap=True)
        tuning.addWidget(self.model_note)

    def _calls(self):
        layout = self._page()
        layout.addWidget(label("Use your voice in a call or game", "heading", wrap=True))
        layout.addWidget(
            label(
                "A virtual cable carries sound from S4TS to the microphone input of another app, "
                "such as Discord.",
                wrap=True,
            )
        )
        layout.addSpacing(10)
        self.steps, self.badges = [], []
        for number in range(1, 4):
            badge = Badge(number)
            title, note = label("", "title", wrap=True), label("", "hint", wrap=True)
            action = Button()
            words = box(gap=4)
            words.addWidget(title)
            words.addWidget(note)
            press = row(action, None)
            press.setContentsMargins(0, 5, 0, 0)
            words.addLayout(press)
            line = box(horizontal=True, gap=8, padding=(0, 6, 0, 8))
            line.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)
            line.addLayout(words, 1)
            layout.addLayout(line)
            self.steps.append((title, note, action))
            self.badges.append(badge)
        self.steps[0][2].clicked.connect(self._get_cable)
        self.steps[1][2].clicked.connect(self._use_cable)
        self.steps[2][2].clicked.connect(lambda: self._route(""))
        self._cable = ("", "")

    def _shortcut(self):
        layout = self._page()
        self.bind = QKeySequenceEdit()
        self.bind.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.bind.setMaximumSequenceLength(1)
        self.bind.setClearButtonEnabled(True)
        self.bind.installEventFilter(self)
        self.bind.keySequenceChanged.connect(self._changed)
        self.values["shortcut"] = lambda: self.bind.keySequence().toString(
            QKeySequence.SequenceFormat.PortableText
        )
        self.fields["shortcut"] = lambda keys: self.bind.setKeySequence(QKeySequence(keys))
        # Give the new shortcut back to the rest of the system, ready to try.
        self.bind.editingFinished.connect(self.bind.clearFocus)
        for child in self.bind.findChildren(QLineEdit):
            child.installEventFilter(self)
            child.setAccessibleName("Talk shortcut")
        hint = "Works in any app. Click the field, then press the keys you want."
        if sys.platform == "win32":
            hint += " Use the left Alt key."
        self._setting(layout, "Talk shortcut", self.bind, hint, key="shortcut")
        self.access_note = label("", "warn", wrap=True)
        layout.addWidget(self.access_note)
        self.allow = Button("Allow the shortcut…")
        self.allow.clicked.connect(lambda: self._access(False))
        layout.addLayout(row(self.allow, None))
        self.allow.hide()
        self.access_note.hide()
        self._setting(
            layout,
            "How it works",
            self._combo(
                "activation", {"hold": "Hold to talk", "toggle": "Press to start and stop"}
            ),
        )
        layout.addSpacing(6)
        layout.addWidget(rule())
        layout.addSpacing(6)
        layout.addWidget(self._switch("overlay", "Show what's happening over other apps"))
        place = "menu bar" if sys.platform == "darwin" else "system tray"
        layout.addWidget(self._switch("tray", f"Keep running in the {place} when closed"))

    def _recognition(self):
        layout = self._page()
        self.recognizer = self._combo("recognizer", RECOGNIZERS)
        self.note = label("", "hint", wrap=True)
        self._setting(layout, "Understand me with", self.recognizer, self.note)
        self.whisper = self._combo("whisper_model", WHISPER)
        self.prepared = label("", "hint", wrap=True)
        self.prepare = Button("Download now")
        self.prepare.clicked.connect(self._prepare)
        state = QWidget()
        lines = box(state, gap=6)
        lines.addWidget(self.prepared)
        lines.addWidget(self.prepare, 0, Qt.AlignmentFlag.AlignLeft)
        self.whisper_row = self._setting(layout, "Whisper model", self.whisper, state)
        chips = {"cpu": "Processor"}
        if sys.platform == "darwin":
            chips["mps"] = "Apple GPU (experimental)"
        else:
            chips["cuda"] = "NVIDIA GPU"
        self.device = self._combo("whisper_device", chips)
        self.device_row = self._setting(layout, "Run on", self.device)
        self.hex_row = self._setting(
            layout,
            "Hex model ID",
            self._field("hex_model", "Use the model selected in Hex"),
            key="hex_model",
        )
        self.scribe_row = self._setting(
            layout,
            "Scribe model",
            self._combo("scribe_model", {"scribe_v3": "Scribe v3", "scribe_v2": "Scribe v2"}),
        )
        self.language = self._field("language", "Detect automatically")
        self.values["language"] = lambda: self.language.text().strip().lower()
        self._setting(
            layout, "Language code", self.language, "For example en, es or ja.", key="language"
        )
        layout.addSpacing(6)
        layout.addWidget(rule())
        layout.addSpacing(6)
        self.vocabulary = self._list(
            "Words to listen for", "Names or unusual words, one per line", 68
        )
        self.values["vocabulary"] = self._vocabulary
        self.fields["vocabulary"] = lambda words: self.vocabulary.setPlainText("\n".join(words))
        self.vocabulary_part = QWidget()
        part = box(self.vocabulary_part, gap=6)
        part.addWidget(label("Words to listen for", "title"))
        part.addWidget(self.vocabulary)
        part.addWidget(self._problem("vocabulary", "Words to listen for", self.vocabulary))
        layout.addWidget(self.vocabulary_part)
        layout.addSpacing(8)
        layout.addWidget(label("Always change", "title"))
        self.rules = self._list("Always change", "eleven labs => ElevenLabs", 78)
        self.values["replacements"] = self._rules
        self.fields["replacements"] = lambda rules: self.rules.setPlainText(
            "\n".join(f"{rule['phrase']} => {rule['replacement']}" for rule in rules)
        )
        layout.addWidget(self.rules)
        layout.addWidget(self._problem("replacements", "Always change", self.rules))
        layout.addWidget(
            label("One change per line, before the words are spoken.", "hint", wrap=True)
        )

    def _list(self, title, placeholder, height):
        field = QPlainTextEdit()
        field.setPlaceholderText(placeholder)
        field.setAccessibleName(title)
        field.setTabChangesFocus(True)
        field.setFixedHeight(height)
        field.textChanged.connect(self._later)
        field.installEventFilter(self)
        return field

    def _text(self):
        layout = self._page()
        self.delivery = self._combo("delivery", DELIVERY)
        self.paste_note = label(
            "Use the talk shortcut, and keep the same window in front. Otherwise the text is "
            "copied.",
            "hint",
            wrap=True,
        )
        self._setting(layout, "After speaking", self.delivery, self.paste_note)
        self.allow_paste = Button("Allow pasting…")
        self.allow_paste.clicked.connect(lambda: self._access(True))
        self.paste_row = self._setting(layout, "", row(self.allow_paste, None))
        layout.addSpacing(6)
        layout.addWidget(rule())
        layout.addSpacing(6)
        self.retention = self._combo("history_days", RETENTION, self._keep_history)
        self._setting(
            layout,
            "Keep history for",
            self.retention,
            "Up to 100 lines of text, saved only on this computer. Recordings are never saved.",
        )
        layout.addSpacing(6)
        layout.addWidget(rule())
        layout.addSpacing(6)
        layout.addWidget(label("Moving from S4TS 1", "title"))
        layout.addWidget(
            label("Bring over the voice and keys in your old config.txt.", "hint", wrap=True)
        )
        old = Button("Import config.txt…")
        old.clicked.connect(self._import)
        layout.addSpacing(4)
        layout.addWidget(old, 0, Qt.AlignmentFlag.AlignLeft)

    # Reading and applying

    def open(self, section):
        for chip in self.nav.buttons():
            chip.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        # Tab goes to the open section, and the arrow keys go from there to the others.
        self.nav.button(section).setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.nav.button(section).setChecked(True)
        self.pages.setCurrentIndex(section)
        if self.window().focusWidget() in self.nav.buttons():
            self.nav.button(section).setFocus()  # Or two sections would look selected.
        self._notice = "", "hint"
        self.flush()
        self.look_again()
        self._keep_looking()

    def show_settings(self, cfg, keys, sources):
        """Match the saved settings, however they were changed, but keep unsaved edits."""
        self._loading = True
        for key, show in self.fields.items():
            value = self.values[key]()
            edited = key in self._refused or value != self._shown.get(key, value)
            if value != cfg[key] and not edited:
                show(cfg[key])
                self._shown[key] = self.values[key]()
            else:
                self._shown[key] = cfg[key]
        for provider, field in self.secret.items():
            fixed = sources[provider] == "environment"
            field.setEnabled(not fixed)
            field.setPlaceholderText(
                f"Set by {ENV_VARS[provider]}" if fixed else "Paste your API key"
            )
            self.remove[provider].setVisible(sources[provider] in {"keyring", "session"})
            known = self.keys.get(provider, ""), keys[provider]
            wanted = "" if fixed else keys[provider]
            if (fixed or field.text().strip() in known) and field.text() != wanted:
                field.setText(wanted)
        self.cfg, self.keys, self.sources = cfg, dict(keys), sources
        self._loading = False
        self._arrange()

    def show_access(self, problem):
        self.access_note.setText(problem)
        self.access_note.setVisible(bool(problem))
        self.allow.setVisible(bool(problem) and sys.platform == "darwin")

    def _arrange(self):
        """Show only the settings that matter for the current choices."""
        eleven = self.provider.currentData() == "elevenlabs"
        recognizer = self.recognizer.currentData()
        # Scribe uses the ElevenLabs key too.
        self.eleven_key.setVisible(eleven or recognizer == "elevenlabs")
        self.sixty_key.setVisible(not eleven)
        self.tuning.setVisible(eleven)
        model = self.tts.currentData()
        self.similarity.setVisible(model != "eleven_v3")
        self.speed.setVisible(model in {"eleven_flash_v2_5", "eleven_multilingual_v2"})
        self.model_note.setText(
            {
                "eleven_v3": "Eleven v3 has three deliveries, so the nearest one is used.",
                "eleven_v4": "Eleven v4 uses the voice's natural speed.",
                "eleven_v4_turbo": "Eleven v4 Turbo uses the voice's natural speed.",
            }.get(model, "")
        )
        self.model_note.setVisible(bool(self.model_note.text()))
        whisper = recognizer == "whisper"
        for part in (self.whisper_row, self.device_row):
            part.setVisible(whisper)
        self.hex_row.setVisible(recognizer == "hex")
        self.scribe_row.setVisible(recognizer == "elevenlabs")
        self.vocabulary_part.setVisible(recognizer != "hex")
        self.note.setText(
            {
                "whisper": "Your recordings stay on this computer. Larger models understand more "
                "but take longer.",
                "hex": "Uses the Hex app installed on this computer.",
                "elevenlabs": "Your recordings are sent to ElevenLabs. Your API key needs access "
                "to Speech to Text. Words to listen for cost extra.",
            }[recognizer]
        )
        paste = self.delivery.currentData() == "paste"
        self.paste_note.setVisible(paste)
        self.paste_row.setVisible(paste and sys.platform == "darwin")
        self._show_steps()
        self._show_whisper()

    def _changed(self, *_):
        if not self._loading:
            self._notice = "", "hint"
            self.apply()

    def _later(self, *_):
        if not self._loading:
            self._delay.start()

    def leave(self):
        """Save everything as it is now, since nobody will go on typing."""
        for provider in self.secret:
            self._key_left(provider)

    def flush(self):
        """Apply edits that are still waiting, such as before a recording."""
        self.apply()

    def showEvent(self, event):
        super().showEvent(event)
        self.flush()  # The disk may accept now what it refused before.
        self.look_again()
        self._keep_looking()

    def hideEvent(self, event):
        self._watch.stop()
        super().hideEvent(event)
        if event.spontaneous():  # Minimized, not left.
            self.flush()
            return
        self.leave()
        self._notice = "", "hint"
        if self._failure:
            self.unsaved.emit(self._failure)
        elif names := self._places(self._refused):
            self.unsaved.emit(f"Not everything in Settings is saved. Check {_all(names)}.")

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind in {QEvent.Type.FocusIn, QEvent.Type.FocusOut}:
            if watched in self.secret.values():
                # After coming back from another app, Qt wouldn't say again that editing ended.
                away = {Qt.FocusReason.ActiveWindowFocusReason, Qt.FocusReason.PopupFocusReason}
                # A recording that begins takes the cursor too, but only until it ends.
                left = kind == QEvent.Type.FocusOut and self.isEnabled()
                if left and event.reason() not in away:
                    self._key_left(next(name for name, f in self.secret.items() if f == watched))
            elif watched in {self.vocabulary, self.rules}:
                if kind == QEvent.Type.FocusOut:
                    self.flush()
            else:
                self.binding.emit(kind == QEvent.Type.FocusIn)
        return super().eventFilter(watched, event)

    def _vocabulary(self):
        lines = (line.strip() for line in self.vocabulary.toPlainText().splitlines())
        return list(dict.fromkeys(line for line in lines if line))

    def _rules(self):
        """Every rule. A line that isn't one stays as it was typed."""
        rules = []
        for line in filter(None, map(str.strip, self.rules.toPlainText().splitlines())):
            phrase, sep, replacement = map(str.strip, line.partition("=>"))
            whole = sep and phrase
            rules.append({"phrase": phrase, "replacement": replacement} if whole else line)
        return rules

    def collect(self):
        read = {key: value() for key, value in self.values.items()}
        return self.cfg | {key: value for key, value in read.items() if value != self._shown[key]}

    def _new_keys(self, finished):
        """Keys to save. One that replaces another must be finished: it may be half typed."""
        typing = self.typing_in or self.window().focusWidget()
        typed = {name: field.text().strip() for name, field in self.secret.items()}
        return {
            name: key
            for name, key in typed.items()
            if key
            and key != self.keys[name]
            and self.sources[name] != "environment"
            and (name == finished or not self.keys[name] or self.secret[name] is not typing)
        }

    def apply(self, *, typing=False, finished=None):
        """Save every change that can be used, and explain the others beside their fields.

        `finished` is the service whose key was just entered."""
        if self._loading or not self.cfg or not self.isEnabled():
            return
        self._delay.stop()
        self._save(self.collect(), self._new_keys(finished))
        self._explain(typing)

    def _save(self, data, keys):
        self._failure, self._refused = "", {}
        if data == self.cfg and not keys:
            return
        try:
            data, self._refused = self._sort(data)
            if data != self.cfg or keys:
                self.commit(data, keys)
        except (ValueError, RuntimeError) as exc:
            self._failure = str(exc)
            self._arrange()

    def _usable(self, data):
        if data["shortcut"] != self.cfg["shortcut"]:
            shortcuts.validate_shortcut(data["shortcut"])
        return self.check(data)

    def _sort(self, wanted):
        """Split settings into those that can be used and the others, with what is wrong.

        One bad value makes all of them unusable, so after that they are tried one by one.
        """
        if not any(isinstance(rule, str) for rule in wanted["replacements"]):
            try:
                return self._usable(wanted), {}
            except ValueError:
                pass
        good = self.cfg | {key: [] for key in LISTS}  # What they allow depends on the others.
        refused = {}

        def problem(change):
            nonlocal good
            try:
                good = self._usable(good | change)
            except ValueError as exc:
                return str(exc).replace("vocabulary term", "line")
            return ""

        for key, value in wanted.items():
            if key not in LISTS and value != self.cfg[key] and (reason := problem({key: value})):
                refused[key] = reason
        for key in LISTS:
            bad = []
            for item in wanted[key]:
                line = item if isinstance(item, str) else item["phrase"]
                if key == "replacements" and item is line:
                    bad.append((line, "Write it as: heard => said"))
                elif reason := problem({key: [*good[key], item]}):
                    bad.append((line, reason))
            if bad:
                line, reason = bad[0]
                line = line if len(line) <= 32 else line[:31].rstrip() + "…"
                more = f" and {len(bad) - 1} more" if len(bad) > 1 else ""
                refused[key] = f"“{line}”{more}. {reason}"
        return good, refused

    def _explain(self, typing=False):
        """Say what isn't saved. Nobody is interrupted while they are still typing."""
        for key, (_, field, reason, _) in self.problems.items():
            text = self._refused.get(key, "")
            if text and typing:
                continue
            reason.setText(f"Not saved{':' if key in LISTS else '.'} {text}" if text else "")
            reason.setVisible(bool(text))
            if bool(field.property("refused")) != bool(text):
                field.setProperty("refused", bool(text))
                field.style().unpolish(field)
                field.style().polish(field)
            field.setAccessibleDescription(reason.text())
        elsewhere = self._places(
            key
            for key, (_, _, reason, _) in self.problems.items()
            if reason.text() and not reason.isVisibleTo(self)
        )
        if self._failure:
            self._say(self._failure, "warn")
        elif elsewhere:
            self._say(f"Not saved yet: {_all(elsewhere)}.", "warn")
        else:
            self._say(*self._notice)

    def _places(self, keys):
        """Name fields and where they are, without those that the current choices hide."""
        found = ((self.problems[key], self.pages.widget(self.problems[key][3])) for key in keys)
        return [
            f"{name} ({SECTIONS[section]})"
            for (name, field, _, section), page in found
            if field.isVisibleTo(page)
        ]

    def _say(self, text, role):
        _restyle(self.warning, role)
        self.warning.setText(text)
        self.warning.setVisible(bool(text))

    def _tell(self, text, role="hint"):
        """Say what an action did, until the next one."""
        self._notice = text, role
        self._say(text, role)

    def _keep_history(self):
        """Ask before a shorter history deletes lines."""
        if self._loading:
            return
        days, old = self.retention.currentData(), self.cfg["history_days"]
        try:
            question = self._history_question(days) if days != old else None
        except RuntimeError as exc:  # Without an answer, nothing may be deleted.
            self._show_days(old)
            self._tell(str(exc), "warn")
            return
        if question:
            self._show_days(old)  # Nothing may save the new one meanwhile.
            if not confirm(self, "Keep history for", *question):
                return
            self._show_days(days)
        self._changed()

    def _show_days(self, days):
        self._loading = True
        self.fields["history_days"](days)
        self._loading = False

    def _history_question(self, days):
        """What to ask before keeping history for so many days, or None if nothing is lost."""
        count = self.expiring(days)
        if count is None:
            return "This deletes your saved history, which S4TS can't read.", "Delete history"
        if not count:
            return None
        lines, them = _lines(count), "it" if count == 1 else "them"
        if days:
            text = (
                f"This deletes {lines}. History keeps up to {MAX_LINES} lines from the last "
                f"{RETENTION[days]}, or fewer if they are very long."
            )
        else:
            text = (
                f"This deletes {lines} from this computer. You can see {them} in History until "
                "you quit S4TS."
            )
        return text, f"Delete {lines}"

    # Keys

    def _key_entered(self, provider):
        """Enter was pressed, or the field was left, if only for another app."""
        emptied = not self.secret[provider].text().strip()
        if emptied and not self.isActiveWindow():
            return  # For a key that is being copied from the other app.
        if self.isEnabled():
            self._key_left(provider)

    def _key_left(self, provider):
        """Emptying the field doesn't remove the key. That has its own button."""
        field = self.secret[provider]
        if not field.text().strip() and self.sources.get(provider) != "environment":
            field.setText(self.keys.get(provider, ""))
        self.apply(finished=provider)

    def _remove_key(self, provider):
        name = PROVIDERS[provider]
        question = f"Remove your {name} API key from S4TS?"
        if provider == "elevenlabs":
            question += " ElevenLabs shows a key only once, so you may need to create a new one."
        if not confirm(self, "Remove key", question, "Remove key"):
            return
        try:
            self.secret[provider].setText(self.keys[provider])  # Drop an edit.
            self.commit(self.cfg, {provider: ""})
        except (ValueError, RuntimeError) as exc:
            self._tell(str(exc), "warn")

    # Actions

    def _prepare(self):
        choice = model, device = self.whisper.currentData(), self.device.currentData()
        self._preparing.add(choice)
        self._unprepared.pop(choice, None)
        self._show_whisper()

        def finish(_, error):
            self._preparing.discard(choice)
            if error:
                self._unprepared[choice] = error, local.whisper_downloaded(model)
            self._show_whisper()

        self.tasks.run(lambda: local.prepare_whisper(model, device, Event()), finish)

    def _show_whisper(self):
        """Say where the chosen model is: here, on its way, or still to be downloaded."""
        choice = model, device = self.whisper.currentData(), self.device.currentData()
        size = _size(local.whisper_size(model))
        progress = local.whisper_progress(model)
        here = progress is None and local.whisper_downloaded(model)
        error, was_here = self._unprepared.get(choice, ("", False))
        if here and (not was_here or local.whisper_started(model, device)):
            error = ""  # It has arrived or started since, such as for a recording.
        waiting = progress is not None or choice in self._preparing
        if progress is not None:
            text = f"Downloading: {progress:.0%} of {size}"
        elif waiting:
            text = "Getting it ready…"
        elif error:
            text = error
        elif here:
            text = "This model is on this computer."
        else:
            text = f"This model isn't on this computer yet. The download is {size}."
        self.prepared.setText(text)
        _restyle(self.prepared, "warn" if error and not waiting else "hint")
        self.prepare.setText("Try again" if error else "Download now")
        self.prepare.setVisible(not waiting and (bool(error) or not here))

    def _access(self, paste):
        try:
            message = shortcuts.request_mac_permission(paste=paste)
        except (ImportError, RuntimeError, AttributeError):
            message = "Open macOS System Settings and allow S4TS under Privacy & Security."
        self._tell(message)
        if not paste:
            self.binding.emit(False)

    def _keep_looking(self):
        interval = LOOK_AGAIN.get(self.pages.currentIndex())
        if interval and self.isVisible():
            self._watch.start(interval)
        else:
            self._watch.stop()

    def look_again(self):
        """Notice what changes by itself while its section is open."""
        if not self.isVisible() or self.window().isMinimized():
            return
        if self.pages.currentIndex() == CALLS and self.isEnabled():
            self.find_devices()
        elif self.pages.currentIndex() == RECOGNITION:
            self._show_whisper()

    def find_devices(self, *, anew=False):
        """Look for cables. Only the guide says what went wrong. `anew` looks once more if a
        search is under way, as that may have missed what just changed."""
        if self._looking:
            self._anew = self._anew or anew
            return
        self._anew = False
        self._looking = search = object()

        def finish(found, error):
            if self._looking is not search:
                return  # A newer one was faster.
            if not error:
                self.show_outputs(found)
                return
            self._looking = self.outputs = None
            if self.pages.currentIndex() == CALLS:
                self._tell(error, "warn")
            self.looked.emit()
            self._look_anew()

        self.tasks.run(lambda: audio.devices("output"), finish)

    def _look_anew(self):
        if self._anew:
            self.find_devices()

    def show_outputs(self, found):
        self._looking = None
        if found != self.outputs:
            self.outputs = list(found)
            if self.pages.currentIndex() == CALLS:
                self._tell("")
            self._show_steps()
            self.looked.emit()
        self._look_anew()

    def lost_cable(self):
        """Whether S4TS plays into a cable that isn't there, as far as anybody has looked."""
        chosen = self.cfg.get("output_id")
        gone = bool(chosen) and self.outputs is not None and chosen not in dict(self.outputs)
        return gone and cables.is_cable(audio.device_name(chosen))

    def _show_steps(self):
        if not self.cfg:
            return
        chosen, outputs = self.cfg["output_id"], self.outputs or []
        current = audio.device_name(chosen) if chosen else ""
        # Until the devices are known, believe the settings.
        connected = self.outputs is None or chosen in dict(outputs)
        gone = current if chosen and not connected else ""
        playing = bool(chosen) and connected and cables.is_cable(current)
        self._cable = (chosen, current) if playing else cables.best_cable(outputs) or ("", "")
        name = self._cable[1]
        lost = gone if cables.is_cable(gone) else ""

        if name:
            step = f"{name} is installed", ""
        elif lost:
            words = "S4TS is still set to play into it, so nobody can hear you. "
            again = "Connect or install" if cables.CABLE else "Create"
            words += f"{again} it again, or go back to your speakers below."
            step = f"{lost} isn't connected", words
        elif cables.CABLE:
            step = (
                "Install a virtual cable",
                f"{cables.CABLE[0]} is a free one. Install it, restart if asked, then come back.",
            )
        else:
            step = "Create a virtual cable", "S4TS can do this for you. It lasts until you restart."
        get = f"Get {cables.CABLE[0]}" if cables.CABLE else "Create the cable"
        self._show_step(0, *step, "" if name else get, done=bool(name), current=not name)

        note = "Everything you say goes to the other app instead of your speakers."
        if gone and (name or not lost):
            note = f"S4TS is set to play on {gone}, which isn't connected. {note}"
        self._show_step(
            1,
            "S4TS plays into the cable" if playing else "Play your voice into it",
            "Only the other app hears it now, so you won't." if playing else note,
            "" if playing else f"Play on {name or 'the cable'}",
            done=playing,
            current=bool(name) and not playing,
        )
        self.steps[1][2].setEnabled(bool(name))

        microphone = cables.cable_microphone(name) or "the other end of the cable"
        self._show_step(
            2,
            f"In the other app, choose {microphone} as the microphone",
            "In Discord, open User Settings, then Voice & Video, and change Input Device. "
            "If words go missing, turn off its noise suppression.",
            "Go back to my speakers" if playing or gone else "",
            current=playing,
        )

    def _show_step(self, index, title, note, action, *, current, done=False):
        """Only the step to take next stands out."""
        words, hint, button = self.steps[index]
        words.setText(title)
        _restyle(words, "title" if current else "hint")
        hint.setText(note)
        hint.setVisible(bool(note))
        button.setText(action)
        button.setVisible(bool(action))
        _restyle(button, "primary" if current and index < 2 else "")
        self.badges[index].show_state(done=done, current=current)

    def _get_cable(self):
        if cables.CABLE:
            QDesktopServices.openUrl(QUrl(cables.CABLE[1]))
            return
        action = self.steps[0][2]
        action.setEnabled(False)

        def finish(_, error):
            action.setEnabled(True)
            self._tell(error or "", "warn")
            self.find_devices()

        self.tasks.run(cables.create_cable, finish)

    def _use_cable(self):
        self._route(self._cable[0])

    def _route(self, device):
        try:
            self.commit(self.cfg | {"output_id": device}, {})
        except (ValueError, RuntimeError) as exc:
            self._tell(str(exc), "warn")

    def _import(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Import S4TS 1 settings", "", "Settings (*.txt)"
        )
        if not path:
            return
        try:
            values, keys = read_legacy(Path(path))
        except RuntimeError as exc:
            self._tell(str(exc), "warn")
            return
        keys = {name: key for name, key in keys.items() if self.sources[name] != "environment"}
        if not (values or keys):
            self._tell("No S4TS settings were found in that file.", "warn")
            return
        try:
            cfg, refused = self._sort(self.cfg | values)
            problem = " ".join(refused.values())
            if problem and cfg == self.cfg and not keys:
                self._tell(f"Not imported. {problem}", "warn")
                return
            self.commit(cfg, keys)
        except (ValueError, RuntimeError) as exc:
            saved = keys and all(self.keys[name] == key for name, key in keys.items())
            what = "Only the API key was imported." if saved else "Not imported."
            self._tell(f"{what} {exc}", "warn")
            return
        name = values.get("voice_name")
        done = f"Imported. Open Voices and choose {name} again to finish." if name else "Imported."
        if problem:
            self._tell(f"{done} One setting was left out. {problem}", "warn")
        else:
            self._tell(done)
