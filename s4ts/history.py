"""Everything said so far. Blood owns retention, indexing and matching.

Generated audio is kept in memory for this session, up to MAX_AUDIO, so a line can be heard
again without another request. It is never saved."""

import heapq
import itertools
import json
import re
import time
from datetime import date, datetime, timedelta

from PySide6.QtCore import (
    QIODevice,
    QLocale,
    QRectF,
    QSaveFile,
    QSignalBlocker,
    Qt,
    QTextBoundaryFinder,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QFrame,
    QLabel,
    QLineEdit,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .catalog import split_name
from .plate import RULED, Mark, figure
from .style import Button, Elided, Menu, Page, box, confirm, finish, label, row

MAX_AUDIO = 128 * 1024 * 1024
MAX_LINES = 100  # As in the engine.
LONG = 420
NOT_SAVED = (
    "History can't be saved on this computer. Check the free space, and the permissions of "
    "S4TS's folder."
)


def _when(entry):
    try:
        return datetime.fromtimestamp(entry["at"])
    except (ValueError, OSError, OverflowError):
        return None


def _day(moment):
    if moment is None:
        return "Unknown date"
    today = date.today()
    if moment.date() == today:
        return "Today"
    if moment.date() == today - timedelta(days=1):
        return "Yesterday"
    return QLocale().toString(moment.date(), QLocale.FormatType.LongFormat)


def _clock(moment):
    locale = QLocale()
    style = locale.timeFormat(QLocale.FormatType.ShortFormat).replace(":ss", "")
    return locale.toString(moment.time(), style)


def _cut(text):
    return text if len(text) <= LONG else text[:LONG].rstrip() + "…"


def _unbreakable(text):
    """The parts of a text between the places where a line may end."""
    finder = QTextBoundaryFinder(QTextBoundaryFinder.BoundaryType.Line, text)
    units, start = text.encode("utf-16-le", "surrogatepass"), 0
    while (end := finder.toNextBoundary()) > start:
        yield units[2 * start : 2 * end].decode("utf-16-le", "surrogatepass")
        start = end


class Words(QLabel):
    """Wrapped text. A word too long for a whole line ends in an ellipsis."""

    def __init__(self, text, role):
        super().__init__()
        self.setObjectName(role)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        # A long word must not widen the whole list.
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        self.show_text(text)

    def show_text(self, text):
        self._whole = text
        self._fit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()

    def _fit(self):
        text = self._whole
        if re.search(r"\S{20}", text):
            self.ensurePolished()
            text = "".join(map(self._shorten, _unbreakable(text)))
        if text != self.text():
            self.setText(text)

    def _shorten(self, part):
        word = part.rstrip()
        elided = self.fontMetrics().elidedText(word, Qt.TextElideMode.ElideRight, self.width())
        return elided + part[len(word) :]


class Line(QFrame):
    """One thing you said, who said it for you, and what you can do with it."""

    def __init__(self, view, entry, *, clip=None, pending=False):
        super().__init__()
        self.entry, self.clip, self.pending = entry, clip, pending
        text, original, voice = entry["text"], entry["original"], entry["voice"]
        layout = box(self, horizontal=True, gap=13, padding=(0, 9, 0, 9))
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        mark = Mark(figure(voice) if voice else RULED, 34)
        layout.addWidget(mark, 0, Qt.AlignmentFlag.AlignTop)
        words = box(gap=3)
        layout.addLayout(words, 1)
        self.text = Words(_cut(text), "line")
        self.text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        words.addWidget(self.text)
        self.heard = None
        if original and original != text:
            self.heard = Words(f"You said “{_cut(original)}”", "hint")
            words.addWidget(self.heard)
        if max(len(text), len(original) if self.heard else 0) > LONG:
            self.whole = Button("Show all", role="link")
            self.whole.clicked.connect(self._show_all)
            words.addWidget(self.whole, 0, Qt.AlignmentFlag.AlignLeft)

        moment = _when(entry)
        clock = _clock(moment) if moment else ""
        note = "Stopped before it finished" if entry["incomplete"] else entry.get("note", "")
        if note and not pending:
            self.meta = label(note, "warn")
            said = row(self.meta, label(clock, "hint"), None, gap=8)
        else:
            self.meta = Elided("hint")
            name = split_name(voice)[0] if voice else "Text only"
            self.meta.show_text(note or name, f", {clock}" if clock and not note else "")
            said = self.meta
        self.listen = Button(icon="play" if clip else "voice", role="icon")
        if clip:
            self.listen.clicked.connect(lambda: view.replay.emit(clip, voice))
        else:
            self.listen.clicked.connect(lambda: view.say.emit(text))
        self.copy = Button(icon="copy", role="icon", tip="Copy")
        self.copy.clicked.connect(lambda: view.copied.emit(text))
        self.more = Button(icon="more", role="icon", tip="More")
        menu = Menu(self.more)
        self.edit = menu.addAction("Edit and say again", lambda: view.use.emit(text))
        self.save = menu.addAction("Save audio…", lambda: view.save.emit(clip))
        self.save.setEnabled(bool(clip))
        self.remove = menu.addAction("Delete", lambda: view.delete(entry))
        self.remove.setEnabled(not pending)
        self.more.setMenu(menu)
        foot = row(said, self.listen, self.copy, self.more, gap=2)
        foot.setStretch(0, 1)
        words.addLayout(foot)

    def _show_all(self):
        self.text.show_text(self.entry["text"])
        if self.heard:
            self.heard.show_text(f"You said “{self.entry['original']}”")
        self.whole.hide()

    def offer(self, again):
        """Playing audio is free. Without any, `again` names who would say the line anew."""
        self.listen.setToolTip("Play again" if self.clip else f"{again}. Uses voice credits.")
        self.listen.setAccessibleName(self.listen.toolTip())
        self.listen.setVisible(bool(self.clip or again) and not self.pending)
        self.edit.setVisible(bool(again))

    def set_busy(self, busy):
        self.listen.setEnabled(not busy)
        self.more.setEnabled(not busy)


class _Lines(QScrollArea):
    """Tab only stops at the list itself if the arrow keys can scroll it."""

    def __init__(self):
        super().__init__()
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setAccessibleName("History")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.verticalScrollBar().rangeChanged.connect(self._scrolls)

    def _scrolls(self, low, high):
        policy = Qt.FocusPolicy
        self.setFocusPolicy(policy.TabFocus if high > low else policy.NoFocus)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.parentWidget().update()

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.parentWidget().update()


class HistoryView(QWidget):
    use = Signal(str)
    say = Signal(str)
    replay = Signal(object, str)  # The audio, and the voice that is heard in it.
    save = Signal(object)
    copied = Signal(str)
    problem = Signal(str)
    settings = Signal()
    calls = Signal()  # The guide to using S4TS in a call or game.
    removed = Signal()

    def __init__(self, engine, root, days):
        super().__init__()
        self.engine = engine
        self.path = root / "history.json"
        self.days = days
        self.entries = []
        self.matches = []
        self.lines = []
        self.unused = []  # Heard, but nothing was left to say. Only kept until you quit.
        self._numbers = itertools.count(-1, -1)  # For those. The engine's are above zero.
        self.clips = {}  # Audio by the number of its line, oldest first.
        self._shown = {}  # The widgets in the list, by what they show.
        self._pending = None
        self._busy = False
        self._protected = False
        self._again = ""
        self._calls = False
        self._searching = False
        self._place = None  # Where the list was before a search. None is the newest line.
        self._goal = None
        self._behind = True
        layout = box(self, gap=10)
        self.query = QLineEdit()
        self.query.setPlaceholderText("Search what you've said")
        self.query.setAccessibleName("Search history")
        self.query.setClearButtonEnabled(True)
        self.query.textChanged.connect(self._search)
        self.options = Button(icon="more", role="icon", tip="History options")
        menu = Menu(self.options)
        menu.addAction("How long to keep history…", self.settings.emit)
        self.clear = menu.addAction("Clear history…", self._clear)
        self.options.setMenu(menu)
        self.bar = QWidget()
        bar = box(self.bar, horizontal=True, gap=6)
        bar.addWidget(self.query)
        bar.addWidget(self.options)
        layout.addWidget(self.bar)

        self.area = _Lines()
        self._following = QTimer(self, singleShot=True, interval=150)
        self.area.verticalScrollBar().rangeChanged.connect(self._follow)
        page = Page()
        page.setObjectName("page")
        outer = box(page, padding=(0, 0, 10, 0), gap=0)
        outer.addStretch()
        self.list = QVBoxLayout()
        self.list.setSpacing(0)
        outer.addLayout(self.list)
        self.area.setWidget(page)
        layout.addWidget(self.area, 1)

        self.empty = QWidget()
        words = box(self.empty, gap=6)
        words.addStretch()
        self.empty_title = label("", "heading", wrap=True)
        self.empty_hint = label("", "hint", wrap=True)
        words.addWidget(self.empty_title)
        words.addWidget(self.empty_hint)
        self.guide = Button("Use S4TS in a call or game", role="link")
        self.guide.clicked.connect(self.calls.emit)
        words.addWidget(self.guide, 0, Qt.AlignmentFlag.AlignLeft)
        words.addStretch()
        layout.addWidget(self.empty, 1)

    def load(self):
        if self.path.exists() and not self.days:
            self._protected = True
            self.problem.emit(
                "There is saved history on this computer. Choose how long to keep it in "
                "Settings to open it, or clear it from History."
            )
        elif self.days and self.path.exists():
            try:
                self._request("load_history", history={"entries": self.entries + self._saved()})
                self._protected = False
            except (OSError, TypeError, ValueError, RuntimeError):
                self._protected = True
                self.problem.emit(
                    "Saved history is unreadable. Clear it from History to resume saving."
                )
        self.refresh()

    def _saved(self):
        """The lines in the file. Their numbers are from another session, so they get new ones."""
        if self.path.stat().st_size > 1_048_000:
            raise ValueError
        data = json.loads(self.path.read_bytes())
        if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
            raise TypeError
        return [entry | {"id": 0} for entry in data["entries"]]

    def _request(self, action, **data):
        result = self.engine.send(action, **data)
        if result["action"] != "history":
            raise ValueError("The history data is invalid.")
        return result["history"]["entries"]

    def latest(self):
        """The audio and the voice of the newest line that can be played, or None."""
        for entry in self.entries:
            if clip := self.clips.get(entry["id"]):
                return clip, entry["voice"]
        return None

    def refresh(self, mode="history", *, said=False, clip=None, **data):
        """Ask the engine for the lines. `clip` is the audio of one that was just said."""
        try:
            self.entries = self._request(mode, **data)
            kept = {entry["id"] for entry in self.entries}
            self.clips = {line: sound for line, sound in self.clips.items() if line in kept}
            if said and self.entries:
                newest = self.entries[0]["id"]
                self.clips.pop(newest, None)
                if clip:
                    self.clips[newest] = clip
                while sum(map(len, self.clips.values())) > MAX_AUDIO:
                    self.clips.pop(next(iter(self.clips)))
            self.filter()
        except (RuntimeError, ValueError) as exc:
            self.problem.emit(str(exc))
            return
        if self.days and not self._protected:
            try:
                self._save()
            except OSError:
                self.problem.emit(NOT_SAVED)

    def expiring(self, days):
        """How many lines keeping history for `days` would delete, or None if nobody can tell.

        The engine says so, as it also drops lines when there are too many, or too long ones."""
        entries = self.entries
        try:
            if self._protected:
                entries = entries + self._saved()
            if not days:
                return len(entries)
            log, wanted = {"entries": entries}, {"history_days": days}
            return len(entries) - len(
                self._request("preview_history", history=log, settings=wanted)
            )
        except (OSError, TypeError, ValueError):
            return 0 if days else None  # What can't be read is kept, unless nothing is.

    def change_retention(self, days):
        old = self.days
        self.days = days
        if days and not old:
            self.load()
            return
        try:
            if not days:
                self._protected = True
                self.path.unlink(missing_ok=True)
                self._protected = False
        finally:
            # A locked history file must never cause further writes after opt-out.
            self.refresh()

    def restore(self):
        # The process held the session history, including any unsaved entries.
        self.refresh("load_history", history={"entries": self.entries})

    def _save(self):
        if not self.entries:
            self.path.unlink(missing_ok=True)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        out = QSaveFile(str(self.path))
        data = json.dumps(
            {"entries": self.entries}, ensure_ascii=False, separators=(",", ":")
        ).encode()
        if not out.open(QIODevice.OpenModeFlag.WriteOnly):
            raise OSError(out.errorString())
        perm = QSaveFile.Permission
        out.setPermissions(perm.ReadOwner | perm.WriteOwner)
        if out.write(data) != len(data) or not out.commit():
            raise OSError(out.errorString())

    # What is being said now, before the engine records it.

    def show_pending(self, text, original, voice, note):
        follow = self._pending is None or self._at_end()
        self._pending = {
            "at": int(time.time()),
            "text": text,
            "original": original,
            "voice": voice,
            "incomplete": False,
            "note": note,
        }
        self.filter()
        if follow:
            self._go_to(None)

    def update_pending(self, note):
        if self._pending and self.lines and self.lines[-1].pending:
            self._pending["note"] = note
            self.lines[-1].meta.show_text(note)

    def drop_pending(self):
        if self._pending:
            self._pending = None
            self.filter()

    def show_unused(self, text):
        """Keep words that no step could use. The engine doesn't record them."""
        self._pending = None
        self.unused.append(
            {
                "id": next(self._numbers),
                "at": int(time.time()),
                "text": text,
                "original": "",
                "voice": "",
                "incomplete": False,
                "note": "Not used",
            }
        )
        self._stop_search()
        self.filter()
        self._go_to(None)

    def finish(self, clip):
        """The engine recorded the line. Keep its audio, if there is any."""
        follow = self._pending is None or self._searching or self._at_end()
        self._pending = None
        self._stop_search()
        self.refresh(said=True, clip=clip)
        if follow:
            self._go_to(None)

    def _search(self):
        query = bool(self.query.text().strip())
        if query and not self._searching:
            self._place = None if self._at_end() else self.area.verticalScrollBar().value()
        self._searching = query
        self.filter()
        self._go_to(None if query else self._place)

    def _stop_search(self):
        self._searching = False
        with QSignalBlocker(self.query):
            self.query.clear()

    def offer(self, again, *, calls):
        """What the lines can do now: `again` is empty if nothing may be spoken."""
        if (again, calls) != (self._again, self._calls):
            self._again, self._calls = again, calls
            for line in self.lines:
                line.offer(again)
            self._explain()

    def _explain(self):
        query = self.query.text().strip()
        self.empty_title.setText("No matches" if query else "Nothing said yet")
        does = "play again, copy or change" if self._again else "copy"
        self.empty_hint.setText(
            "Try fewer or different words."
            if query
            else f"Each line you say appears here, ready to {does}."
        )
        self.guide.setVisible(self._calls and not query)

    def filter(self):
        query = self.query.text().strip()
        try:
            self.matches = self._request("history", text=query) if query else self.entries
        except (RuntimeError, ValueError) as exc:
            self.problem.emit(str(exc))
            return
        self._show_lines(query)
        self._explain()
        something = bool(self.entries or self.unused) or self._protected
        self.clear.setEnabled(something)
        self.bar.setVisible(something)
        self.area.setVisible(bool(self.lines))
        self.empty.setVisible(not self.lines)

    def _show_lines(self, query):
        """Keep the widgets that still apply. Making all of them again takes a moment."""
        wanted, day = {}, None
        unused = [e for e in self.unused if query.casefold() in e["text"].casefold()]
        for entry in heapq.merge(reversed(self.matches), unused, key=lambda e: e["at"]):
            if (heading := _day(_when(entry))) != day:
                day = heading
                wanted[day, not wanted] = None
            clip = self.clips.get(entry["id"])
            wanted[*entry.values(), clip] = entry, clip, False
        if self._pending and not query:
            wanted[tuple(self._pending.values())] = self._pending, None, True
        for key in self._shown.keys() - wanted.keys():
            old = self._shown.pop(key)
            self.list.removeWidget(old)
            old.hide()
            old.deleteLater()
        self.lines = []
        for place, (key, parts) in enumerate(wanted.items()):
            widget = self._shown.get(key)
            if widget is None:
                if parts:
                    entry, clip, pending = parts
                    widget = Line(self, entry, clip=clip, pending=pending)
                    widget.set_busy(self._busy)
                    widget.offer(self._again)
                else:
                    widget = label(key[0], "hint")
                    widget.setContentsMargins(47, 6 if key[1] else 16, 0, 4)
                self._shown[key] = widget
                self.list.insertWidget(place, widget)
            if parts:
                self.lines.append(widget)

    def paintEvent(self, _):
        if self.area.hasFocus():
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(QPen(QColor(finish().focus), 1.6))
            p.drawRoundedRect(QRectF(self.area.geometry()).adjusted(-8, -3, 2, 3), 10, 10)
            p.end()

    def showEvent(self, event):
        super().showEvent(event)
        if self._behind:
            self._go_to(self._goal)

    def _at_end(self):
        bar = self.area.verticalScrollBar()
        return bar.value() >= bar.maximum()

    def _go_to(self, place):
        """Scroll to a place, or to the newest line, and stay until the text found its height."""
        self._goal = place
        self._behind = not self.isVisible()
        self._following.start()
        self._follow()

    def _follow(self):
        if self._following.isActive():
            bar = self.area.verticalScrollBar()
            bar.setValue(bar.maximum() if self._goal is None else self._goal)

    def set_busy(self, busy):
        self._busy = busy
        self.options.setEnabled(not busy)
        for line in self.lines:
            line.set_busy(busy)

    def delete(self, entry):
        if entry in self.unused:
            self.unused.remove(entry)
            self.filter()
        elif entry in self.entries:
            self.refresh("delete_history", index=self.entries.index(entry))
        self.removed.emit()

    def _clear(self):
        question = "Delete everything in History, including saved copies?"
        if not confirm(self, "Clear history", question, "Clear history"):
            return
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            self.problem.emit("Could not remove the saved history file. Check folder permissions.")
            return
        self._protected = False
        self.unused.clear()
        self.refresh("clear_history")
        self.removed.emit()
