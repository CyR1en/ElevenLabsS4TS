"""Shared controls, icons and the two finishes: silver and black, like hi-fi equipment."""

import gc
import math
import re
import sys
from pathlib import Path
from typing import NamedTuple

from PySide6.QtCore import (
    QByteArray,
    QEasingCurve,
    QEvent,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QVariantAnimation,
)
from PySide6.QtGui import QColor, QFontDatabase, QIcon, QPainter, QPalette, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)


class Finish(NamedTuple):
    body: str  # The instrument side of the window.
    panel: str  # The side that changes.
    field: str
    hover: str
    chosen: str
    line: str
    rim: str  # Outlines, slider tracks and scroll bars: just enough to be seen on the panel.
    edge: str  # The same for small parts, and on any surface.
    ink: str
    soft: str
    faint: str
    key: str  # The talk key and other main actions.
    key_low: str
    key_ink: str
    warn: str
    focus: str
    # Glass. The numbers are opacities, and three of them are white light on an edge: at its
    # top, its middle and its bottom.
    lit_ink: str  # Small words straight on the shell, where anything can be behind them.
    lit_warn: str
    chip: str  # A small button there.
    veil: str  # The milk in the frosted glass, and how much of it there is.
    shade: float
    shine: float  # On a painted shell.
    panel_shows: float
    lit: tuple
    key_lit: tuple
    sand: float  # How light the sand is. Zero leaves its colours alone.


BLACK = Finish(
    body="#282B2C",
    panel="#1E2122",
    field="#2A2E2F",
    hover="#303536",
    chosen="#383E3F",
    line="#363B3C",
    rim="#697170",
    edge="#747D7C",
    ink="#EEF1EF",
    soft="#AEB6B4",
    faint="#8F9796",
    key="#E9ECEA",
    key_low="#A3A9A7",
    key_ink="#171B1B",
    warn="#FF9A8B",
    focus="#7FB4C9",
    lit_ink="#D9DFDC",
    lit_warn="#FFC9BF",
    chip="rgba(238, 241, 239, 11%)",
    veil="#363C3E",
    shade=0.55,
    shine=0.045,
    panel_shows=0.9,
    lit=(0.2, 0.07, 0.1),
    key_lit=(0.75, 0.16, 0.4),
    sand=0,
)
SILVER = Finish(
    body="#D6DAD8",
    panel="#E9ECEA",
    field="#F8F9F8",
    hover="#DEE2E0",
    chosen="#CFD5D2",
    line="#C6CCC9",
    rim="#7D8684",
    edge="#6F7977",
    ink="#161A1A",
    soft="#4B5453",
    faint="#59605F",
    key="#1F2424",
    key_low="#050707",
    key_ink="#F3F5F3",
    warn="#A82A1B",
    focus="#1F6F8B",
    lit_ink="#2A3231",
    lit_warn="#821B0F",
    chip="rgba(22, 26, 26, 8%)",
    veil="#F1F4F2",
    shade=0.45,
    shine=0.35,
    panel_shows=0.9,
    lit=(0.95, 0.5, 0.7),
    key_lit=(0.55, 0.1, 0.3),
    sand=0.27,
)
TALLY = "#D93A2B"  # Only ever means that the microphone is live.
TALLY_LOW = "#8E1F14"

GLYPHS = {
    "copy": '<rect x="8.5" y="8.5" width="12" height="12" rx="2.5"/><path d="M15.500 5.500V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v8.500a2 2 0 0 0 2 2h.5"/>',
    "stop": '<rect x="6" y="6" width="12" height="12" rx="2" fill="currentColor"/>',
    "play": '<path d="M7.500 5v14l11-7Z" fill="currentColor"/>',
    "voice": '<path d="M4 10.500v3M8 7.500v9M12 4v16M16 8.500v7M20 10.500v3"/>',
    "file": '<path d="M20 11.500l-8 8a5 5 0 0 1-7-7l8.500-8.500a3.400 3.400 0 0 1 4.800 4.800L9.800 17.300a1.700 1.700 0 0 1-2.400-2.400l7.600-7.600"/>',
    "sound": '<path d="M4 9.500v5h3.200l4.800 4v-13l-4.800 4Z"/><path d="M15.500 9.200a4 4 0 0 1 0 5.600M18 6.500a7.800 7.800 0 0 1 0 11"/>',
    "call": '<path d="M4 9.500v5h3.200l4.800 4v-13l-4.800 4Z"/><path d="M15 12h6M18.300 9.200 21 12l-2.700 2.800"/>',
    "chevron": '<path d="m7 10 5 5 5-5"/>',
    "retry": '<path d="M20 4v5.500h-5.500M20 9.500a8.300 8.300 0 1 0 .3 5"/>',
    "plate": '<rect x="2.800" y="2.800" width="18.400" height="18.400" rx="4.500"/><path d="M12 6.2C13.8 6.2 14.3 7.5 15.4 8.6 16.5 9.7 17.8 10.2 17.8 12 17.8 13.8 16.5 14.3 15.4 15.4 14.3 16.5 13.8 17.8 12 17.8 10.2 17.8 9.7 16.5 8.6 15.4 7.5 14.3 6.2 13.8 6.2 12 6.2 10.2 7.5 9.7 8.6 8.6 9.7 7.5 10.2 6.2 12 6.2Z"/><circle cx="12" cy="12" r="1.300" fill="currentColor"/>',
    "more": '<path d="M5.500 12h.01M12 12h.01M18.500 12h.01" stroke-width="3"/>',
}

_finish = BLACK


def finish() -> Finish:
    return _finish


def _root() -> Path:
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent)) / "assets"


def glyph(name: str, color: str, size: int = 18) -> QPixmap:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        f'stroke="{color}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
        f"{GLYPHS[name]}</svg>"
    )
    renderer = QSvgRenderer(QByteArray(svg.replace("currentColor", color).encode()))
    pix = QPixmap(size * 3, size * 3)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    renderer.render(painter)
    painter.end()
    pix.setDevicePixelRatio(3)
    return pix


def tray_icon(tile: QIcon) -> QIcon:
    """macOS tints a menu bar icon to suit the bar. Elsewhere the app's own tile is clear."""
    if sys.platform != "darwin":
        return tile
    icon = QIcon(glyph("plate", "#000000"))
    icon.setIsMask(True)
    return icon


def tinted(color: str, alpha: float) -> QColor:
    shade = QColor(color)
    shade.setAlphaF(alpha)
    return shade


def calm() -> bool:
    """Whether the system is set to show less motion."""
    hints = QApplication.styleHints()  # Owns the next object, so it must stay referenced.
    try:
        return hints.accessibility().motionPreference() == Qt.MotionPreference.ReducedMotion
    except AttributeError:  # Before Qt 6.12, which some Linux systems can't install.
        return False


class Motion(QVariantAnimation):
    """A number that runs to where it is sent, and `changed` after each step."""

    def __init__(self, parent, changed, *, ms=260, curve=QEasingCurve.Type.OutCubic):
        super().__init__(parent)
        self.now = 0.0
        self._changed = changed
        self.setDuration(ms)
        self.setEasingCurve(curve)
        self.valueChanged.connect(self._step)

    def _step(self, value):
        self.now = value
        self._changed()

    def run(self, goal, *, ms=None):
        self.stop()
        if calm() or not self.parent().isVisible():
            self._step(float(goal))
            return
        if ms:
            self.setDuration(ms)
        self.setStartValue(float(self.now))
        self.setEndValue(float(goal))
        self.start()


class Button(QPushButton):
    """A push button whose icon follows the finish."""

    def __init__(self, text="", icon="", role="", *, tip=""):
        super().__init__(text)
        self.setObjectName(role)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAutoDefault(False)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)  # Clicking leaves no focus ring behind.
        self._glyph = icon
        if tip:
            self.setToolTip(tip)
            self.setAccessibleName(tip)
        self._tint()

    def _tint(self):
        if self._glyph:
            look = finish()
            color = look.key_ink if self.objectName() == "primary" else look.soft
            image = QIcon(glyph(self._glyph, color))
            image.addPixmap(glyph(self._glyph, look.faint), QIcon.Mode.Disabled)
            self.setIcon(image)
            self.setIconSize(QSize(18, 18))

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange:
            self._tint()


class Picker(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(finish().soft), 1.5))
        x, y = self.width() - 16, self.height() / 2
        painter.drawPolyline([QPointF(x - 4, y - 2), QPointF(x, y + 2), QPointF(x + 4, y - 2)])
        painter.end()

    def wheelEvent(self, event):
        # Scrolling a page of settings must not change the ones it passes over.
        event.ignore()


class Menu(QMenu):
    """With the round corners of the glass, where the system can cut them out."""

    def __init__(self, parent=None):
        super().__init__(parent)
        if QApplication.platformName() in {"cocoa", "windows"}:
            self.setWindowFlag(Qt.WindowType.FramelessWindowHint)
            self.setWindowFlag(Qt.WindowType.NoDropShadowWindowHint, sys.platform == "win32")
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            self.setProperty("round", True)


class Switch(QCheckBox):
    """The text and the switch are one target, with the switch at the right edge."""

    def __init__(self, text):
        super().__init__(text)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._flow = Motion(self, self.update, ms=240, curve=QEasingCurve.Type.InOutCubic)
        self.toggled.connect(self._flow.run)

    def sizeHint(self):
        return QSize(self.fontMetrics().horizontalAdvance(self.text()) + 60, 30)

    minimumSizeHint = sizeHint

    def hitButton(self, spot):
        return self.rect().contains(spot)

    def paintEvent(self, _):
        look = finish()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QColor(look.ink if self.isEnabled() else look.faint))
        p.drawText(
            self.rect().adjusted(0, 0, -52, 0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self.text(),
        )
        # On whole pixels, or the outline would blur into two faint ones.
        track = QRectF(self.width() - 40.5, self.height() // 2 - 10.5, 37, 21)
        on, flow = self.isChecked(), self._flow.now
        p.setPen(QPen(QColor(look.key if on else look.edge), 1.2))
        p.setBrush(QColor(look.field))
        if not self.isEnabled():
            p.setOpacity(0.5)
        p.drawRoundedRect(track, 10.5, 10.5)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(tinted(look.key, flow))
        p.drawRoundedRect(track, 10.5, 10.5)
        # The thumb is a drop that stretches while it is on its way.
        long = 14 + 7 * math.sin(math.pi * flow)
        left = track.left() + 3.5 + (track.width() - 7 - long) * flow
        p.setBrush(QColor(look.key_ink if on else look.edge))
        p.drawRoundedRect(QRectF(left, track.center().y() - 7, long, 14), 7, 7)
        if self.hasFocus():
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(look.focus), 1.6))
            p.drawRoundedRect(track.adjusted(-2.2, -2.2, 2.2, 2.2), 13, 13)
        p.end()


def label(text="", role="body", *, wrap=False):
    widget = QLabel(text)
    widget.setObjectName(role)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(wrap)
    return widget


class Elided(QLabel):
    """One line that shortens with an ellipsis. The ending always stays in view."""

    def __init__(self, role="body"):
        super().__init__()
        self.setObjectName(role)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._whole = ("", "")

    def show_text(self, text, ending=""):
        self._whole = (text, ending)
        self._fit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()

    def _fit(self):
        self.ensurePolished()  # The finish sets the size of the text.
        text, ending = self._whole
        metrics = self.fontMetrics()
        room = self.width() - metrics.horizontalAdvance(ending)
        shown = metrics.elidedText(text, Qt.TextElideMode.ElideRight, room) + ending
        self.setText(shown)
        self.setToolTip(text + ending if shown != text + ending else "")
        self.setAccessibleName(text + ending)


def confirm(parent, title, question, action):
    """Ask before something is lost. The button names the action, and Enter doesn't press it."""
    asked = QMessageBox(QMessageBox.Icon.NoIcon, title, question, parent=parent)
    go = asked.addButton(action, QMessageBox.ButtonRole.DestructiveRole)
    stay = asked.addButton(QMessageBox.StandardButton.Cancel)
    asked.setDefaultButton(stay)
    asked.setEscapeButton(stay)
    asked.exec()
    asked.deleteLater()
    return asked.clickedButton() is go


def box(parent=None, *, horizontal=False, gap=12, padding=0):
    layout = (QHBoxLayout if horizontal else QVBoxLayout)(parent)
    sides = (padding,) * 4 if isinstance(padding, int) else padding
    layout.setContentsMargins(*sides)
    layout.setSpacing(gap)
    return layout


def row(*items, gap=10):
    layout = box(horizontal=True, gap=gap)
    for item in items:
        if item is None:
            layout.addStretch()
        elif hasattr(item, "addWidget"):
            layout.addLayout(item)
        else:
            layout.addWidget(item)
    return layout


class Page(QWidget):
    """Let the scroll area use the height the wrapped text needs at its real width."""

    def minimumSizeHint(self):
        return QSize(0, 0)


def scrolled(page):
    """Let a page scroll where there is too little room for it."""
    page.setObjectName("page")
    scroll = QScrollArea()
    scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # Its fields are the stops for Tab.
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setWidget(page)
    return scroll


def rule():
    widget = QFrame()
    widget.setObjectName("rule")
    widget.setFixedHeight(1)
    return widget


def setup(app: QApplication):
    app.setStyle("Fusion")
    app.setWindowIcon(QIcon(str(_root() / "s4ts.svg")))
    if not app.property("fonts"):
        app.setProperty("fonts", True)
        for path in sorted((_root() / "fonts").glob("*.ttf")):
            QFontDatabase.addApplicationFont(str(path))
        app.styleHints().colorSchemeChanged.connect(lambda _: _dress(app))
        app.screenAdded.connect(lambda screen: _watch(app, screen))
        for screen in app.screens():
            _watch(app, screen)
    _dress(app)


def _watch(app, screen):
    """Draw the outlines anew when a display gets another scale."""

    def check(*_):
        if app.property("cover") != _cover(app):
            _dress(app)

    screen.logicalDotsPerInchChanged.connect(check)
    screen.geometryChanged.connect(check)
    check()


def _cover(app):
    """How much of a pixel an outline fills at least, wherever it starts. At 125 % it can lie
    across two of them, without filling either."""
    least = 1.0
    for ratio in {screen.devicePixelRatio() for screen in app.screens()}:
        for start in (n * ratio % 1 for n in range(100)):
            least = min(least, max(1 - start, min(1, start + ratio - 1)))
    return least


def _firm(color, ground, cover):
    """The colour for a line of which only that much is seen."""
    line, below = QColor(color).getRgbF()[:3], QColor(ground).getRgbF()[:3]
    parts = (b + (a - b) / cover for a, b in zip(line, below, strict=True))
    return QColor.fromRgbF(*(min(1.0, max(0.0, part)) for part in parts)).name()


def _dress(app):
    """Follow the system appearance. Black is the finish if it has none."""
    global _finish
    light = app.styleHints().colorScheme() == Qt.ColorScheme.Light
    _finish = look = SILVER if light else BLACK
    palette = QPalette()
    for role, color in {
        "Window": look.body,
        "WindowText": look.ink,
        "Base": look.field,
        "AlternateBase": look.panel,
        "Text": look.ink,
        "PlaceholderText": look.soft,
        "Button": look.field,
        "ButtonText": look.ink,
        "Highlight": look.focus,
        "HighlightedText": BLACK.panel if look is BLACK else "#FFFFFF",
        "Link": look.ink,
        "ToolTipBase": look.field,
        "ToolTipText": look.ink,
        "Light": look.hover,
        "Dark": look.line,
    }.items():
        palette.setColor(getattr(QPalette.ColorRole, role), QColor(color))
    for role in ("Text", "ButtonText", "WindowText"):
        palette.setColor(
            QPalette.ColorGroup.Disabled, getattr(QPalette.ColorRole, role), QColor(look.faint)
        )
    app.setProperty("cover", cover := _cover(app))
    colors = look._asdict() | {"rim": _firm(look.rim, look.panel, cover)}
    # If Python freed an old widget while Qt walks through all of them, Qt would crash.
    collecting = gc.isenabled()
    gc.disable()
    try:
        app.setPalette(palette)
        app.setStyleSheet(re.sub(r"@(\w+)", lambda m: colors[m[1]], CSS))
    finally:
        if collecting:
            gc.enable()


CSS = """
QWidget { font-family: "Mona Sans"; font-size: 14px; }
QMessageBox { background: @body; }
QWidget#page { background: transparent; }
QLabel { background: transparent; color: @ink; }
QLabel#voice { font-family: "Mona Sans Display SemiExpanded"; font-size: 27px; font-weight: 500; }
QLabel#heading { font-family: "Mona Sans Display SemiExpanded"; font-size: 20px; font-weight: 500; }
QLabel#title { font-weight: 600; }
QLabel#line { font-size: 15px; }
QLabel#hint { color: @soft; font-size: 13px; }
QLabel#warn { color: @warn; font-size: 13px; }
QWidget#column QLabel#voice { font-weight: 600; }
QWidget#column QLabel#hint { color: @lit_ink; font-weight: 500; }
QWidget#column QPushButton#chip { color: @ink; background: @chip; }
QWidget#column QLabel#warn { color: @lit_warn; font-weight: 600; }
QFrame#rule { background: @line; border: none; }
QFrame#composer { background: @field; border: 1px solid @rim; border-radius: 12px; }
QFrame#composer[focused="true"] { border-color: @focus; }

QPushButton { background: @field; color: @ink; border: 1px solid @line; border-radius: 8px;
    padding: 6px 13px; min-height: 18px; font-weight: 500; }
QPushButton:hover { background: @hover; }
QPushButton:pressed { background: @chosen; }
QPushButton:disabled { color: @faint; }
QPushButton:focus { border-color: @focus; }
QPushButton#primary { background: @key; color: @key_ink; border-color: @key; font-weight: 600; }
QPushButton#primary:hover { background: @key_low; border-color: @key_low; }
QPushButton#primary:focus { border: 2px solid @focus; padding: 5px 12px; }
QPushButton#primary:disabled { background: transparent; color: @faint; border-color: @line; }
QPushButton#icon, QPushButton#link, QPushButton#tab, QPushButton#chip {
    background: transparent; border: 1px solid transparent; }
QPushButton#icon { padding: 0; min-width: 28px; max-width: 28px; min-height: 28px; max-height: 28px;
    border-radius: 15px; }
QPushButton#link { color: @ink; padding: 2px 0; text-decoration: underline; text-align: left; }
QPushButton#tab { color: @soft; font-size: 15px; font-weight: 600; padding: 6px 13px; border-radius: 16px; }
QPushButton#chip { color: @soft; font-size: 13px; padding: 4px 11px; border-radius: 14px; }
QPushButton#icon:hover { background: @hover; }
QPushButton#tab:hover, QPushButton#chip:hover { color: @ink; }
QPushButton#tab:checked, QPushButton#chip:checked { color: @ink; }
QPushButton#icon:focus, QPushButton#link:focus, QPushButton#tab:focus,
QPushButton#chip:focus { border-color: @focus; }
QPushButton#talk { min-height: 52px; max-height: 52px; padding: 0; }
QPushButton#sound { min-width: 52px; max-width: 52px; min-height: 52px; max-height: 52px; padding: 0; }
QPushButton#icon::menu-indicator { image: none; width: 0; }

QLineEdit, QComboBox, QPlainTextEdit, QKeySequenceEdit { background: @field; color: @ink;
    border: 1px solid @rim; border-radius: 8px; padding: 7px 10px; placeholder-text-color: @soft; }
QLineEdit, QPlainTextEdit { padding: 7px 8px; }
QKeySequenceEdit { padding: 0; }
QKeySequenceEdit QLineEdit { border: 0; background: transparent; }
QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus, QKeySequenceEdit:focus { border-color: @focus; }
QLineEdit[refused="true"], QPlainTextEdit[refused="true"],
QKeySequenceEdit[refused="true"] { border-color: @warn; }
QLineEdit:disabled, QComboBox:disabled { color: @faint; border-color: @line; }
QComboBox { padding-right: 26px; min-height: 18px; }
QComboBox::drop-down { width: 24px; border: none; }
QComboBox QAbstractItemView { background: @field; border: 1px solid @edge; padding: 4px; outline: 0;
    selection-background-color: @chosen; selection-color: @ink; }
QPlainTextEdit#lines { border: 0; padding: 0; background: transparent; font-size: 15px; }

QSlider { min-height: 22px; }
QSlider::groove:horizontal { height: 3px; background: @rim; border-radius: 1px; }
QSlider::sub-page:horizontal { background: @soft; border-radius: 1px; }
QSlider::handle:horizontal { width: 16px; margin: -7px 0; background: @key; border-radius: 8px; }
QSlider::handle:horizontal:focus { background: @focus; }

QScrollArea, QListView { background: transparent; border: none; outline: 0; }
QScrollBar:vertical { background: transparent; width: 9px; margin: 0; }
QScrollBar::handle:vertical { background: @rim; min-height: 28px; border-radius: 2px;
    margin: 0 3px 0 2px; }
QScrollBar[apart="true"]:vertical { width: 17px; }
QScrollBar[apart="true"]::handle:vertical { margin-left: 10px; }
QPlainTextEdit QScrollBar::handle:vertical { background: @edge; }
QScrollBar::handle:vertical:hover { background: @soft; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }

QMenu { background: @field; color: @ink; border: 1px solid @edge; padding: 5px; }
QMenu[round="true"] { border-radius: 12px; }
QMenu[round="true"]::item { border-radius: 7px; }
QMenu::item { padding: 7px 22px 7px 26px; border-radius: 5px; }
QMenu::item:selected { background: @chosen; }
QMenu::item:disabled { color: @faint; }
QMenu::separator { height: 1px; background: @line; margin: 5px 8px; }
QMenu::indicator { width: 12px; height: 12px; left: 7px; }
QToolTip { background: @field; color: @ink; border: 1px solid @edge; padding: 5px 7px; }
"""
