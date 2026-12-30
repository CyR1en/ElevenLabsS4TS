"""The shell of the window. macOS 26 and Windows 11 show the desktop through it. Elsewhere,
and if the system is set to show less transparency, the same shell is painted instead."""

import contextlib
import logging
import math
import sys
from functools import lru_cache

import numpy as np
from PySide6.QtCore import QEasingCurve, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import QApplication, QButtonGroup, QPushButton, QWidget

from .style import Button, Motion, box, finish, tinted

# Corners inside one another share their centre: each radius is the outer one less the gap.
SHELL = 30
GAP = 8
PANEL = SHELL - GAP
INSET = 10
INNER = PANEL - INSET
EDGE = GAP + INSET  # How far from the edge of the shell the things on it are.
GRAIN = 0.014  # How much its specks differ from the frosted glass around them.
# A corner whose bend grows gradually, as Apple draws it: a line, then two curves to its
# middle, in radii from the corner. The second half mirrors the first.
REACH = 1.52866483
BEND = ((1.08849323, 0), (0.86840689, 0), (0.66993427, 0.065496))
TURN = ((0.63149399, 0.07491176), (0.37282392, 0.16905899), (0.16905899, 0.37282392))


def rounded(rect: QRectF, radius: float) -> QPainterPath:
    """A rectangle with continuous corners, or a capsule if they meet."""
    path = QPainterPath()
    if radius * REACH > min(rect.width(), rect.height()) / 2:
        path.addRoundedRect(rect, radius, radius)
        return path
    corners = (
        (rect.topRight(), (-1, 0), (0, 1)),
        (rect.bottomRight(), (0, -1), (-1, 0)),
        (rect.bottomLeft(), (1, 0), (0, -1)),
        (rect.topLeft(), (0, 1), (1, 0)),
    )
    for i, (corner, back, on) in enumerate(corners):

        def at(along, off, corner=corner, back=back, on=on):
            return corner + QPointF(
                radius * (along * back[0] + off * on[0]), radius * (along * back[1] + off * on[1])
            )

        if i:
            path.lineTo(at(REACH, 0))
        else:
            path.moveTo(at(REACH, 0))
        path.cubicTo(*(at(*point) for point in BEND))
        path.lineTo(at(*TURN[0]))
        path.cubicTo(at(*TURN[1]), at(*TURN[2]), at(*reversed(TURN[0])))
        path.lineTo(at(*reversed(BEND[2])))
        path.cubicTo(*(at(*reversed(point)) for point in (*reversed(BEND[:2]), (REACH, 0))))
    path.closeSubpath()
    return path


def light(rect: QRectF, top: float, middle: float, bottom: float) -> QLinearGradient:
    """White light on an edge, from above and out again below."""
    shade = QLinearGradient(rect.topLeft(), rect.bottomLeft())
    for at, alpha in ((0, top), (0.45, middle), (1, bottom)):
        shade.setColorAt(at, QColor.fromRgbF(1, 1, 1, alpha))
    return shade


# What the systems offer


@lru_cache(maxsize=1)
def grain() -> QImage:
    """The fine grain of frosted glass: specks that are a little lighter or darker."""
    side, random = 192, np.random.default_rng(3)
    speck = random.normal(0, GRAIN, (side, side))
    data = np.zeros((side, side, 4), np.uint8)
    data[..., 3] = np.round(np.clip(np.abs(speck), 0, 1) * 255)
    data[..., :3] = np.where(speck > 0, data[..., 3], 0)[..., None]
    form = QImage.Format.Format_ARGB32_Premultiplied
    return QImage(data.tobytes(), side, side, 4 * side, form).copy()


class _Mac:
    """Liquid Glass below everything that Qt draws, in the same window. Its regular kind
    blurs what is behind it. The clear kind leaves it too sharp to read words on."""

    def __init__(self, window, radius):
        import AppKit
        import objc
        import Quartz

        self._kit, self._quartz = AppKit, Quartz
        self._content = objc.objc_object(c_void_p=int(window.winId()))
        self._window = self._content.window()
        glass = objc.lookUpClass("NSGlassEffectView").alloc().init()
        glass.setCornerRadius_(radius)
        # The glass has a shadow, which the window would cut off in its corners.
        self._view = AppKit.NSView.alloc().init()
        self._view.setWantsLayer_(True)
        shape = self._view.layer()
        shape.setCornerRadius_(radius)
        shape.setMasksToBounds_(True)
        self._view.addSubview_(glass)
        for view in (self._view, glass):
            view.setAutoresizingMask_(AppKit.NSViewWidthSizable | AppKit.NSViewHeightSizable)
        if not window.windowFlags() & Qt.WindowType.FramelessWindowHint:
            # The window buttons move in, to where the corner leaves room for them.
            self._window.setToolbar_(AppKit.NSToolbar.alloc().initWithIdentifier_("shell"))
            self._window.setToolbarStyle_(AppKit.NSWindowToolbarStyleUnifiedCompact)
            shape.setCornerCurve_(Quartz.kCACornerCurveContinuous)
        self._window.setTitleVisibility_(AppKit.NSWindowTitleHidden)

    def fit(self, *, whole=False):
        """Return whether the desktop shows through. `whole` is the full screen."""
        content = self._content
        frame = content.superview()
        if toolbar := self._window.toolbar():
            toolbar.setVisible_(not whole)
        shared = self._kit.NSWorkspace.sharedWorkspace()
        if whole or shared.accessibilityDisplayShouldReduceTransparency():
            self._view.removeFromSuperview()
            return False
        self._window.setBackgroundColor_(self._kit.NSColor.clearColor())
        change = self._quartz.CATransaction
        change.begin()
        change.setDisableActions_(True)
        if self._view.superview() is None:
            below = self._kit.NSWindowBelow
            frame.addSubview_positioned_relativeTo_(self._view, below, content)
        self._view.setFrame_(frame.bounds())
        change.commit()
        return True


class _Windows:
    """The acrylic of Windows 11, which its settings can switch off."""

    BUILD = 22621  # The first with a documented way to ask for it.

    def __init__(self, window, _radius):
        self._handle = int(window.winId())

    def fit(self, *, whole=False):
        import ctypes
        import winreg

        key = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        with contextlib.suppress(OSError), winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as found:
            if not winreg.QueryValueEx(found, "EnableTransparency")[0]:
                return False
        dwm = ctypes.WinDLL("dwmapi")
        handle = ctypes.c_void_p(self._handle)
        everywhere = (ctypes.c_int * 4)(-1, -1, -1, -1)
        acrylic = ctypes.c_int(3)
        return not (
            dwm.DwmExtendFrameIntoClientArea(handle, ctypes.byref(everywhere))
            or dwm.DwmSetWindowAttribute(handle, 38, ctypes.byref(acrylic), 4)
        )


def _system(window):
    """The system's own glass, or None if it has none for this window."""
    platform = QApplication.platformName()
    if platform == "cocoa":
        with contextlib.suppress(ImportError):
            import objc

            with contextlib.suppress(objc.nosuchclass_error):
                objc.lookUpClass("NSGlassEffectView")
                return _Mac
    framed = not window.windowFlags() & Qt.WindowType.FramelessWindowHint
    if platform == "windows" and framed and sys.getwindowsversion().build >= _Windows.BUILD:
        return _Windows  # Without a frame it would fill the corners too.
    return None


class Glass:
    """The glass behind one window. Create it before the window is, and lay it after."""

    def __init__(self, window, radius):
        self._window, self._radius = window, radius
        self._kind = _system(window)
        self._laid = self._handle = None
        self.shows = False  # Whether the desktop shows through.
        # Also for rounded corners, wherever the window has no frame of its own.
        if self._kind:
            window.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    @property
    def shapes(self):
        """Whether the window has the corners of the glass instead of the system's."""
        return self._kind is _Mac

    def lay(self):
        """Lay it, or bring it up to date after the window or the system has changed."""
        if not self._kind:
            return
        whole, handle = self._window.isFullScreen(), int(self._window.winId())
        if handle != self._handle:  # Qt can replace the system's window, and the glass with it.
            self._laid, self._handle = None, handle
        try:
            self._laid = self._laid or self._kind(self._window, self._radius)
            self.shows = self._laid.fit(whole=whole)
        except Exception:  # Only the look depends on it, so the painted shell takes over.
            logging.getLogger(__name__).exception("The window can't be transparent.")
            self._kind, self.shows = None, False


# What is drawn on it


def _layer(size, ratio):
    pix = QPixmap(size * ratio)
    pix.setDevicePixelRatio(ratio)
    pix.fill(Qt.GlobalColor.transparent)
    return pix


class Shell(QWidget):
    """What everything in the window sits on: a sheet of frosted glass, even from edge to
    edge, and the panel that floats on it."""

    def __init__(self, glass: Glass):
        super().__init__()
        self.glass = glass
        self.panel = None
        self._drawn = None, None

    def paintEvent(self, _):
        panel = self.panel.geometry() if self.panel else QRect()
        now = self.size(), self.devicePixelRatioF(), finish(), self.glass.shows, panel
        if self._drawn[0] != now:
            self._drawn = now, self._draw(QRectF(panel))
        p = QPainter(self)
        p.drawPixmap(0, 0, self._drawn[1])
        p.end()

    def _draw(self, panel):
        look, clear = finish(), self.glass.shows
        whole = QRectF(self.rect())
        pix = _layer(self.size(), self.devicePixelRatioF())
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.glass.shapes and not self.window().isFullScreen():
            shape = rounded(whole, SHELL)
        else:
            shape = QPainterPath()
            shape.addRect(whole)
        p.setClipPath(shape)
        if clear:
            p.fillPath(shape, tinted(look.veil, look.shade))
        else:
            p.fillPath(shape, QColor(look.body))
            shine = QLinearGradient(whole.topLeft(), whole.bottomLeft())
            shine.setColorAt(0, tinted("#FFFFFF", look.shine))
            shine.setColorAt(1, tinted("#FFFFFF", 0))
            p.fillPath(shape, shine)
        if self.glass.shapes:
            p.strokePath(shape, QPen(light(whole, *look.lit), 2))  # Half of it is outside.
        texture = QPixmap.fromImage(grain())
        texture.setDevicePixelRatio(pix.devicePixelRatio())
        p.drawTiledPixmap(whole, texture)
        if not panel.isEmpty():
            self._float(p, panel, look, clear)
        p.end()
        return pix

    def _float(self, p, panel, look, clear):
        shape = rounded(panel, PANEL)
        p.fillPath(shape, tinted(look.panel, look.panel_shows if clear else 1))
        edge = panel.adjusted(0.5, 0.5, -0.5, -0.5)
        p.strokePath(rounded(edge, PANEL - 0.5), QPen(light(edge, *look.lit), 1))

    def mousePressEvent(self, event):
        """Any part of the shell moves the window, and so does the strip above the page."""
        spot = event.position().toPoint()
        inside = self.panel and self.panel.geometry().contains(spot)
        strip = inside and spot.y() - self.panel.y() <= self.panel.grip()
        handle = self.window().windowHandle()
        if event.button() == Qt.MouseButton.LeftButton and handle and (strip or not inside):
            handle.startSystemMove()
        super().mousePressEvent(event)


class Panel(QWidget):
    """The page side of the window. The shell draws it."""

    def __init__(self):
        super().__init__()
        self.tabs = None

    def grip(self):
        return self.tabs.geometry().bottom() if self.tabs else 0


class Tabs(QWidget):
    """Buttons of which one is chosen, marked by a drop of glass. It flows from one to the
    next: its front leaves first, and its back catches up."""

    def __init__(self, names, role, *, gap=2):
        super().__init__()
        self.group = QButtonGroup(self)
        self._from = self._to = None
        self._flow = Motion(self, self.update, ms=340, curve=QEasingCurve.Type.Linear)
        layout = box(self, horizontal=True, gap=gap)
        for i, name in enumerate(names):
            tab = Button(name, role=role)
            tab.setCheckable(True)
            tab.setAutoExclusive(True)  # Tells screen readers that only one can be chosen.
            self.group.addButton(tab, i)
            layout.addWidget(tab)
        layout.addStretch()
        self.group.idToggled.connect(self._move)

    def _move(self, index, on):
        if on:
            self._from, self._to = self._to, self.group.button(index)
            self._flow.stop()
            self._flow.now = 0.0
            self._flow.run(1 if self._from else 0)

    def paintEvent(self, _):
        if not self._to:
            return
        look, goal = finish(), QRectF(self._to.geometry())
        t = self._flow.now
        area = goal
        if self._from and t < 1:
            start = QRectF(self._from.geometry())
            front = 1 - (1 - min(1, t * 1.7)) ** 3
            back = t * t * (3 - 2 * t)
            left, right = (front, back) if goal.left() < start.left() else (back, front)
            area = QRectF(goal)
            area.setLeft(start.left() + (goal.left() - start.left()) * left)
            area.setRight(start.right() + (goal.right() - start.right()) * right)
            thin = 5 * math.sin(math.pi * t)
            area.adjust(0, thin / 2, 0, -thin / 2)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        area.adjust(0.5, 0.5, -0.5, -0.5)
        shape = rounded(area, area.height() / 2)
        p.fillPath(shape, QColor(look.chosen))
        p.strokePath(shape, QPen(light(area, *look.lit), 1))
        p.end()


class Drop(QPushButton):
    """A button that is a piece of glass. It gives way where it is pressed."""

    RADIUS = INNER + 2

    def __init__(self, text=""):
        super().__init__(text)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self._press = Motion(self, self.update, ms=260)
        self._touch = QPointF()
        self.pressed.connect(self._pressed)
        self.released.connect(lambda: self._press.run(0, ms=420))

    def _pressed(self):
        spot = QPointF(self.mapFromGlobal(self.cursor().pos()))
        self._touch = spot if self.rect().contains(spot.toPoint()) else QRectF(self.rect()).center()
        self._press.run(1, ms=160)

    def _glass(self, p, face, alpha, bloom):
        """Draw the glass, and return the area inside it."""
        look = finish()
        room = 3.5 if self.hasFocus() else 0.5  # The ring of the keyboard focus goes around.
        give = 1.6 * self._press.now
        area = QRectF(self.rect()).adjusted(room + give, room + give, -room - give, -room - give)
        radius = min(self.RADIUS, area.height() / 2)
        shape = rounded(area, radius)
        p.fillPath(shape, tinted(face, alpha))
        if self._press.now > 0:
            reach = 30 + 150 * self._press.now
            spread = QRadialGradient(self._touch, reach)
            strength = 0.55 if alpha > 0.5 else 0.22
            spread.setColorAt(0, tinted(bloom, strength * self._press.now))
            spread.setColorAt(1, tinted(bloom, 0))
            p.fillPath(shape, spread)
        p.strokePath(shape, QPen(light(area, *look.key_lit), 1))
        if self.hasFocus():
            around = QRectF(self.rect()).adjusted(1, 1, -1, -1)
            p.strokePath(rounded(around, radius + 2.5), QPen(QColor(look.focus), 2))
        return area

    def enterEvent(self, event):
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.update()
