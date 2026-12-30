"""A Chladni plate. Sand on a vibrating plate gathers where the plate stands still, so
every sound has its own figure, and here every voice does. Speech from the microphone
shakes the sand loose. It settles into the figure of the voice that says the words."""

import hashlib
import math
from collections.abc import Callable
from functools import lru_cache
from typing import NamedTuple

import numpy as np
from PySide6.QtCore import QEvent, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QWidget

from .glass import Glass, rounded
from .style import TALLY, box, calm, finish, label, tinted

QUARTZ = "#EFE8DA"
TINTS = (QUARTZ, "#E6C878", "#E39A9F", "#86C9A6", "#93ABEB", "#BFA4E8", "#E0A67E", "#8DC7D8")
# Two standing waves per figure: n, m and p, q nodes, their symmetry, and the strength of
# the second. Waves of one parity share both axes, which keeps every figure symmetrical.
WAVES = (
    *((2, 4, 4, 6, 1, 0.55), (2, 6, 0, 4, 1, -0.35), (2, 6, 0, 4, -1, -0.35)),
    *((2, 6, 4, 6, 1, -0.55), (2, 6, 0, 6, 1, -0.55), (2, 6, 4, 8, 1, -0.55)),
    *((4, 6, 0, 2, 1, 0.35), (4, 6, 0, 2, 1, -0.35), (4, 6, 0, 4, 1, 0.35)),
    *((4, 6, 0, 4, 1, -0.35), (4, 6, 2, 6, 1, -0.35), (4, 6, 4, 8, 1, 0.55)),
    *((4, 6, 4, 8, 1, -0.55), (0, 6, 0, 4, 1, 0.35), (0, 6, 2, 6, 1, -0.35)),
    *((0, 6, 4, 6, 1, -0.35), (0, 6, 4, 8, 1, -0.55), (4, 8, 0, 2, 1, -0.35)),
    *((4, 8, 2, 4, 1, 0.35), (4, 8, 4, 6, 1, 0.35), (4, 8, 0, 6, 1, -0.35)),
    *((4, 8, 0, 6, -1, 0.35), (2, 6, 0, 6, -1, -0.55), (2, 6, 0, 2, -1, -0.35)),
    *((3, 5, 1, 3, 1, 0.35), (3, 5, 1, 5, 1, -0.35), (3, 5, 3, 7, 1, 0.55)),
    *((3, 7, 1, 3, -1, 0.35), (3, 7, 1, 7, 1, -0.55), (3, 7, 5, 7, 1, -0.55)),
    *((1, 7, 5, 7, 1, 0.55), (5, 7, 1, 3, 1, -0.35)),
)
GRID = 256
FRAME_MS = 16
PER_PIXEL = 26  # Grains for each pixel of the plate's width.
PAD = 0.04  # How much room there is around the sand.
SPREAD = 2.6  # The shape of the light behind it: 2 is a circle, and more is squarer.
THIN = 0.045  # How much of the sand, from its edge in, thins out.
SETTLED = 120  # Frames after which still sand stops being simulated.


class Figure(NamedTuple):
    wave: tuple
    tint: str


RULED = Figure((0, 7, 0, 7, 0, 0.0), QUARTZ)  # Lines to write on, when nothing is spoken.
LOOSE = Figure((0, 0, 0, 0, 0, 0.0), QUARTZ)  # No still lines, so no figure until there is a voice.


@lru_cache(maxsize=512)
def figure(voice: str) -> Figure:
    """The same name gives the same figure on every computer."""
    digest = hashlib.blake2b(voice.casefold().encode(), digest_size=4).digest()
    return Figure(WAVES[digest[0] % len(WAVES)], TINTS[digest[1] % len(TINTS)])


def _waves(wave, size):
    """The plate's height at each point, and its slope across and down."""
    n, m, p, q, symmetry, second = wave
    t = (np.arange(size) + 0.5) / size * math.pi
    height = np.zeros((size, size))
    across, down = height.copy(), height.copy()
    for a, b, strength in ((n, m, 1.0), (p, q, second)):
        if strength:
            for x, y, sign in ((a, b, strength), (b, a, strength * symmetry)):
                cx, cy = np.cos(x * t), np.cos(y * t)
                height += sign * np.outer(cy, cx)
                across -= sign * math.pi * x * np.outer(cy, np.sin(x * t))
                down -= sign * math.pi * y * np.outer(np.sin(y * t), cx)
    return height, across, down


@lru_cache(maxsize=24)
def _drift(wave):
    """The step from each cell towards the nearest still line, and how much it shakes."""
    height, across, down = _waves(wave, GRID)
    pull = -height / (across**2 + down**2 + 4.0)
    steps = np.stack([pull * across, pull * down]).reshape(2, -1).astype(np.float32)
    shake = 0.25 + np.minimum(np.abs(height), 1.0) * 0.75
    return steps, shake.ravel().astype(np.float32)


def _in(alpha: QImage, color: QColor, strength=1.0) -> QImage:
    """Give a picture that only says how opaque it is one colour."""
    rgb = color.rgb() & 0xFFFFFF
    alpha.setColorTable([(round(value * strength) << 24) | rgb for value in range(256)])
    return alpha.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)


class Sand:
    def __init__(self, grains: int):
        self._random = np.random.default_rng(7)
        self.at = self._random.random((2, grains), np.float32)
        self._weight = self._random.uniform(0.35, 1.0, grains)

    def step(self, wave, pull: float, shake: float):
        steps, loose = _drift(wave)
        x, y = (self.at * GRID).astype(np.intp)
        cell = y * GRID + x
        noise = self._random.standard_normal(self.at.shape, np.float32)
        self.at += pull * steps[:, cell] + noise * (0.0022 + shake * loose[cell])
        # Bounce off the rim.
        np.abs(self.at, out=self.at)
        self.at = np.clip(1 - np.abs(1 - self.at), 0.002, 0.998)

    def scatter(self, share: float):
        """Drop a few grains somewhere new. Otherwise they pile up on the nearest lines."""
        count = int(self.at.shape[1] * share)
        moved = self._random.integers(0, self.at.shape[1], count)
        self.at[:, moved] = self._random.random((2, count), np.float32)

    def settle(self, wave):
        if wave == LOOSE.wave:
            self.at = self._random.random(self.at.shape, np.float32)
        for _ in range(SETTLED):
            self.step(wave, 0.3, 0.0)

    def image(self, size: int, grain: int, tint: QColor, *, whole=False) -> QImage:
        # A smaller plate needs less sand, or the figure would silt up.
        at = self.at[:, : size // grain * PER_PIXEL]
        # It thins out at the edge instead of stopping there.
        rim = 0.5 - np.hypot(*(at - 0.5)) if whole else np.minimum(at, 1 - at).min(0)
        weight = self._weight[: at.shape[1]] * np.clip(rim / THIN, 0, 1)
        x, y = (at * (size - grain)).astype(np.intp)
        spots = [(y + i) * size + x + j for i in range(grain) for j in range(grain)]
        density = np.bincount(np.concatenate(spots), np.tile(weight, len(spots)), size * size)
        shade = (255 * (1 - np.exp(-1.25 * density))).astype(np.uint8)
        return _in(QImage(shade.tobytes(), size, size, size, QImage.Format.Format_Indexed8), tint)


def _color(tint: str) -> QColor:
    """The colour of the sand. On silver it has to be dark to be seen."""
    color, light = QColor(tint), finish().sand
    return QColor.fromHslF(color.hslHueF(), color.hslSaturationF() * 0.8, light) if light else color


@lru_cache(maxsize=8)
def _glow(size) -> QImage:
    """A light behind the frosted glass, which spreads it until it has no edge."""
    at = np.abs(np.arange(size) + 0.5 - size / 2) / (size / 2)
    x, y = np.meshgrid(at**SPREAD, at**SPREAD)
    far = np.minimum((x + y) ** (1 / SPREAD), 1)
    alpha = np.round(255 * np.cos(far * math.pi / 2) ** 2).astype(np.uint8)
    return QImage(alpha.tobytes(), size, size, size, QImage.Format.Format_Indexed8).copy()


@lru_cache(maxsize=512)
def _engraved(shape: Figure, size: int, ratio: float, look) -> QPixmap:
    pixels = round(size * ratio)
    pad = round(pixels * 0.05)
    inner = pixels - 2 * pad
    height, across, down = _waves(shape.wave, inner)
    distance = np.abs(height) / np.sqrt(across**2 + down**2 + 0.6) * inner
    width = max(0.75 * ratio, inner / 44)
    alpha = (255 * np.clip(width / 2 + 0.5 - distance, 0, 1)).astype(np.uint8)
    lines = QImage(alpha.tobytes(), inner, inner, inner, QImage.Format.Format_Indexed8)
    pix = QPixmap(pixels, pixels)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.drawImage(pad, pad, _in(lines, _color(shape.tint)))
    painter.end()
    pix.setDevicePixelRatio(ratio)
    return pix


def engraving(shape: Figure, size: int, ratio: float) -> QPixmap:
    """A small, still version of a figure for lists."""
    return _engraved(shape, size, ratio, finish())


class Mark(QWidget):
    """An engraving that follows the finish and the display it is on."""

    def __init__(self, shape: Figure, size: int):
        super().__init__()
        self.shape = shape
        self.setFixedSize(size, size)

    def paintEvent(self, _):
        p = QPainter(self)
        p.drawPixmap(0, 0, engraving(self.shape, self.width(), self.devicePixelRatioF()))
        p.end()


class Plate(QWidget):
    """idle, record, seek (transcribing), form (generating) or play. The sand lies right in
    the glass of the shell. A light behind it comes on with the microphone or a voice."""

    def __init__(self, around=6, *, grains=7000, whole=False):
        super().__init__()
        self._sand = Sand(grains)
        self._around, self._whole = around, whole  # The room for that light. A circle or not.
        self.shape = RULED
        self.mode = "idle"
        self.source: Callable[[], float] = lambda: 0.0
        self._level = 0.0
        self._frame = 0
        self._ring = 0.0
        self._tint = self._goal()
        self._timer = QTimer(self, interval=FRAME_MS)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._advance)
        self._rested = False
        self._asleep = True  # Out of sight, so nothing moves.
        self.setAccessibleName("Sound level")

    def show_voice(self, shape: Figure):
        if shape != self.shape:
            self.shape = shape
            self._wake()

    def show_mode(self, mode: str):
        if mode != self.mode:
            self.mode = mode
            self._wake()

    @property
    def moving(self):
        return self._timer.isActive()

    def _wake(self):
        self._frame = 0
        self._rested = False
        if self._seen():
            self._timer.start()

    def _seen(self):
        # To Qt, what is in a minimized window is still visible.
        return self.isVisible() and not self.window().isMinimized()

    def _goal(self):
        yours = self.mode in {"record", "seek"}
        return np.array(_color(QUARTZ if yours else self.shape.tint).getRgbF()[:3])

    def _calm(self):
        return calm()

    def _advance(self):
        self._frame += 1
        level = self.source() if self.mode in {"record", "play"} else 0.0
        # Rise with a syllable and fall more slowly, as sand would.
        level = max(level, self._level * 0.88 if self._level > 0.01 else 0.0)
        if self._calm():
            self._hold(level)
            return
        self._level = level
        self._ring += ((self.mode == "record") - self._ring) * 0.25
        wave, pull, shake = self.shape.wave, 0.09, 0.0
        if self.mode == "record":
            pull, shake = 0.05, 0.05 * max(0.0, self._level - 0.25)
        elif self.mode == "seek":
            # Sweep the plate through other notes while the words are worked out.
            wave, pull = WAVES[(self._frame // 34 * 5) % len(WAVES)], 0.13
        elif self.mode == "form":
            pull = 0.07
        elif self.mode == "play":
            pull, shake = 0.16, 0.022 * max(0.0, self._level - 0.3)
        if self.mode == "seek" or self.mode == "form":
            self._sand.scatter(0.012)
        elif self.mode == "idle" and self._frame < 55:
            self._sand.scatter(0.03)
        self._sand.step(wave, pull, shake)
        self._tint += (self._goal() - self._tint) * 0.09
        if self.mode == "idle" and self._frame >= SETTLED:
            self._timer.stop()
        self.update()

    def _hold(self, level):
        """With less motion, only the strength of the light changes, and only with a sound."""
        before = self._level, self._ring, self._rested
        if self.mode not in {"record", "play"}:
            level = 0.0
            self._timer.stop()
        self._level, self._ring = level, float(self.mode == "record")
        self._rest()
        if before != (self._level, self._ring, self._rested):
            self.update()

    def _rest(self):
        if not self._rested:
            self._sand.settle(self.shape.wave)
            self._rested = True
        self._tint = self._goal()

    def look(self):
        """Stop while nobody can see it, and catch up afterwards."""
        if not self._seen():
            self._asleep = True
            self._timer.stop()
        elif self._asleep:
            self._asleep = False
            if self.mode == "idle":
                self._rest()
                self._level = self._ring = 0.0  # The microphone may have gone off meanwhile.
                self.update()
            else:
                self._timer.start()

    def showEvent(self, event):
        super().showEvent(event)
        self.look()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._asleep = True
        self._timer.stop()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange:
            self._tint = self._goal()

    def paintEvent(self, _):
        side = min(self.width(), self.height()) - 2 * self._around
        if side < 8:
            return
        ratio = self.devicePixelRatioF()
        area = QRectF((self.width() - side) / 2, (self.height() - side) / 2, side, side)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        # Red while it listens, or the colour of the voice that speaks.
        level, red, voice = min(1.0, self._level), min(1.0, self._ring), QColor(self.shape.tint)
        around = self._around
        behind = area.adjusted(-around, -around, around, around)
        for color, glow in (
            (voice, 0.3 * level * (1 - red)),
            (QColor(TALLY), red * (0.34 + 0.3 * level)),
        ):
            if glow > 0.02:
                p.drawImage(behind, _in(_glow(round(behind.width() * ratio)), color, glow))
        pad = side * PAD
        floor = area.adjusted(pad, pad, -pad, -pad)
        tint, size = QColor.fromRgbF(*np.clip(self._tint, 0, 1)), round(floor.width() * ratio)
        p.drawImage(floor, self._sand.image(size, max(1, round(ratio)), tint, whole=self._whole))
        p.end()


OVERLAY = 70


class Overlay(QWidget):
    """What is happening, shown over other apps without taking their focus."""

    def __init__(self):
        window = Qt.WindowType
        super().__init__(
            None,
            window.Tool
            | window.FramelessWindowHint
            | window.WindowStaysOnTopHint
            | window.WindowDoesNotAcceptFocus
            | window.WindowTransparentForInput,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.glass = Glass(self, OVERLAY / 2)
        self.plate = Plate(grains=1100, whole=True)
        self.plate.setFixedSize(54, 54)
        self.title = label("", "title")
        self.hint = label("", "hint")
        layout = box(self, horizontal=True, padding=(8, 8, 30, 8), gap=14)
        layout.addWidget(self.plate)
        words = box(gap=1)
        words.addStretch()
        words.addWidget(self.title)
        words.addWidget(self.hint)
        words.addStretch()
        layout.addLayout(words)
        self.setObjectName("column")  # Its words are straight on the glass too.
        self.setFixedHeight(OVERLAY)
        self._dismiss = QTimer(self, singleShot=True)
        self._dismiss.timeout.connect(self.hide)

    def show_stage(self, title, *, note="", done=False):
        self._dismiss.stop()
        self.title.ensurePolished()
        metrics = self.title.fontMetrics()
        self.title.setText(metrics.elidedText(title, Qt.TextElideMode.ElideRight, 360))
        self.hint.setText(note or "Esc to cancel")
        self.hint.setVisible(bool(note) or not done)
        self.adjustSize()
        screen = QApplication.screenAt(self.cursor().pos()) or QApplication.primaryScreen()
        area = screen.availableGeometry()
        self.move(area.center().x() - self.width() // 2, area.bottom() - self.height() - 36)
        self.create()
        self.glass.lay()
        self.show()
        if done:
            self._dismiss.start(1700)

    def paintEvent(self, _):
        look, clear = finish(), self.glass.shows
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        whole = QRectF(self.rect())
        if clear:
            p.fillPath(rounded(whole, OVERLAY / 2), tinted(look.veil, look.shade))
        else:
            area = whole.adjusted(0.5, 0.5, -0.5, -0.5)
            p.fillPath(rounded(area, area.height() / 2), QColor(look.body))
            p.strokePath(rounded(area, area.height() / 2), QPen(QColor(look.edge), 1))
        p.end()
