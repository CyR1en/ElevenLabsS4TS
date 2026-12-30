"""The shell of the window, the glass on it and the panel that floats over it."""

import ctypes
import sys
from types import SimpleNamespace

import numpy as np
import pytest
from helpers import KEY
from PySide6.QtCore import QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QRegion
from PySide6.QtWidgets import QWidget

from s4ts import glass, plate, style
from s4ts.glass import EDGE, GAP, INNER, INSET, PANEL, SHELL, Glass, Tabs
from s4ts.placement import SMALLEST
from s4ts.window import HISTORY, SETTINGS, VOICES, TalkKey

MOUSE = Qt.MouseButton.LeftButton


# Shapes


def test_corners_share_their_centre():
    assert SHELL - GAP == PANEL and PANEL - INSET == INNER > 0
    assert EDGE < SHELL


@pytest.mark.parametrize("radius", [8, 22, 30])
def test_a_corner_bends_gradually_and_stays_in_its_rectangle(radius):
    area = QRectF(10, 20, 300, 200)
    shape = glass.rounded(area, radius)
    assert area.adjusted(-0.01, -0.01, 0.01, 0.01).contains(shape.boundingRect())
    assert shape.boundingRect().width() == pytest.approx(300)
    middle = area.center()
    for x, y in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
        corner = QPointF(middle.x() + x * 150, middle.y() + y * 100)
        cut = radius * (1 - 2**-0.5)  # As far in as a plain round corner is.
        assert not shape.contains(corner - QPointF(x, y) * cut * 0.9)
        assert shape.contains(corner - QPointF(x, y) * cut * 1.15)


def test_corners_that_meet_make_a_capsule():
    shape = glass.rounded(QRectF(0, 0, 100, 40), 20)
    assert shape.contains(QPointF(0.5, 20)) and not shape.contains(QPointF(2, 6))


# The frosted glass, and the sand in it


def _pixels(image):
    image = image.convertToFormat(QImage.Format.Format_RGB32)
    data = np.frombuffer(image.constBits(), np.uint8).reshape(image.height(), -1, 4)
    return data[:, : image.width(), :3].astype(float)


def test_the_grain_is_too_fine_to_disturb_what_lies_on_it():
    side = glass.grain().width()
    assert side == glass.grain().height() >= 128  # Or the repeats would show.
    alpha = _alpha(glass.grain()) / 255
    assert 0 < alpha.mean() < 0.02 and alpha.max() < 0.09


@pytest.mark.parametrize("name", ["BLACK", "SILVER"])
@pytest.mark.parametrize("clear", [True, False])
def test_the_shell_is_even_from_edge_to_edge(qapp, qtbot, monkeypatch, name, clear):
    monkeypatch.setattr(style, "_finish", getattr(style, name))
    shell = glass.Shell(SimpleNamespace(shows=clear, shapes=False))
    shell.resize(400, 300)
    qtbot.addWidget(shell)
    shell.panel = QWidget(shell)
    shell.panel.setGeometry(200, 8, 192, 284)
    seen = _pixels(shell.grab().toImage()).mean(2)
    # Right at the rim, further in and next to the panel, in the same height: no shadows.
    strips = [seen[120:180, x : x + 6].mean() for x in (0, 8, 90, 150, 185, 193)]
    assert max(strips) - min(strips) < 2


@pytest.mark.parametrize("name", ["BLACK", "SILVER"])
def test_nothing_surrounds_the_sand(qapp, qtbot, monkeypatch, name):
    monkeypatch.setattr(style, "_finish", getattr(style, name))
    widget = plate.Plate(EDGE, grains=2000)
    qtbot.addWidget(widget)
    widget.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    widget.resize(340, 340)
    widget.show_voice(plate.figure("Sarah"))

    def seen():
        image = QImage(widget.size(), QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        widget.render(image, QPoint(), QRegion(), QWidget.RenderFlag.DrawChildren)
        return _alpha(image)

    still = seen()
    assert still.max() > 150 and np.mean(still == 0) > 0.7  # Sand, and the shell between it.
    widget._ring = widget._level = 1.0
    lit = seen()
    # The light behind it is brightest in the middle, and has no edge.
    row = np.median(lit[165:175], 0)
    assert row[165:175].mean() > 120 and max(lit[0].max(), lit[:, 0].max()) < 3
    smooth = np.array([np.median(row[x : x + 10]) for x in range(0, 340, 10)])
    assert np.abs(np.diff(smooth)).max() < 25


def _alpha(image):
    size = image.width()
    return np.array([[image.pixelColor(x, y).alpha() for x in range(size)] for y in range(size)])


@pytest.mark.parametrize("whole", [False, True])
def test_the_sand_thins_out_at_its_edge(whole):
    size = 200
    alpha = _alpha(plate.Sand(7000).image(size, 1, QColor("white"), whole=whole))
    y, x = np.nonzero(alpha)
    assert len(x) > 1000
    if whole:
        assert np.hypot(x + 0.5 - size / 2, y + 0.5 - size / 2).max() <= size / 2 + 1
    edge, inside = alpha[80:120, :4].mean(), alpha[80:120, 40:44].mean()
    assert edge < inside / 2


# What can be read on it


def _luminance(color):
    parts = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in color]
    return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]


def _contrast(a, b):
    high, low = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def _rgb(color):
    return np.array(QColor(color).getRgbF()[:3])


# What macOS 27 makes of the worst wallpaper: white behind dark glass, and black behind light.
WORST = {"BLACK": 0x6D / 255, "SILVER": 0xA9 / 255}


@pytest.mark.parametrize("name", WORST)
def test_what_is_on_the_glass_can_be_read_over_any_wallpaper(monkeypatch, name):
    look = getattr(style, name)
    behind = np.full(3, WORST[name]) * (1 - look.shade) + _rgb(look.veil) * look.shade
    for ink in (look.ink, look.lit_ink, look.lit_warn):
        assert _contrast(_rgb(ink), behind) >= 4.5
    panel = behind * (1 - look.panel_shows) + _rgb(look.panel) * look.panel_shows
    for ink in (look.ink, look.soft, look.faint, look.warn):
        assert _contrast(_rgb(ink), panel) >= 4.5
    assert _contrast(_rgb(look.rim), panel) >= 3
    monkeypatch.setattr(style, "_finish", look)
    sand = [plate._color(tint).getRgbF()[:3] for tint in (plate.QUARTZ, *plate.TINTS)]
    assert all(_contrast(color, behind) >= 3 for color in sand)
    # Without glass the same words are on the plain shell.
    for ink in (look.ink, look.lit_ink, look.lit_warn):
        assert _contrast(_rgb(ink), _rgb(look.body)) >= 4.5


@pytest.mark.parametrize("name", WORST)
@pytest.mark.parametrize("part", ["words", "shortcut", "words under", "shortcut under", "chip"])
def test_words_on_a_piece_of_glass_can_be_read_too(qapp, qtbot, monkeypatch, name, part):
    """As drawn: its glass lightens or darkens what is behind, and the words can be faint."""
    look = getattr(style, name)
    for finish in WORST:
        monkeypatch.setattr(style, finish, look)
    style.setup(qapp)
    column = QWidget()
    column.setObjectName("column")
    qtbot.addWidget(column)
    if part == "chip":
        piece, words = style.Button("Change", role="chip"), slice(None)
        piece.setParent(column)
        piece.resize(piece.sizeHint())
    else:
        piece = TalkKey()
        piece.setParent(column)
        piece.resize(240, 54)
        piece.show_state("Hold to talk", quiet=True, keys="Ctrl+F2")
        monkeypatch.setattr(piece, "underMouse", lambda: "under" in part)
        words = slice(0, 360) if "words" in part else slice(450, None)
    behind = np.full(3, WORST[name]) * (1 - look.shade) + _rgb(look.veil) * look.shade
    image = QImage(piece.size() * 3, QImage.Format.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(3)
    image.fill(QColor.fromRgbF(*behind))
    piece.render(image, QPoint(), QRegion(), QWidget.RenderFlag.DrawChildren)
    seen = _pixels(image)[24:-24, words].reshape(-1, 3)[:, ::-1] / 255
    glass_there = np.median(seen, 0)
    assert max(_contrast(color, glass_there) for color in np.unique(seen, axis=0)) >= 4.5
    monkeypatch.undo()
    style.setup(qapp)


# The window


def test_the_window_follows_the_sketch(desktop, monkeypatch, qtbot):
    monkeypatch.setenv("ELEVENLABS_API_KEY", KEY)
    window = desktop()
    window.show_side(HISTORY)
    window.resize(980, 720)
    qtbot.wait(30)
    shell = window.centralWidget()

    def area(widget):
        return widget.rect().translated(widget.mapTo(shell, QPoint()))

    panel = area(shell.panel)
    assert (panel.top(), shell.height() - panel.bottom() - 1) == (GAP, GAP)
    assert shell.width() - panel.right() - 1 == GAP
    # The round key, the talk key and the box to type in stand on one line.
    bottoms = {area(part).bottom() for part in (window.sound, window.record, window.composer)}
    assert len(bottoms) == 1
    assert shell.height() - bottoms.pop() - 1 == EDGE
    assert area(window.sound).left() == EDGE
    assert window.sound.width() == window.sound.height() == window.record.height()
    assert area(window.sound).right() < area(window.record).left()
    assert area(window.record).right() < panel.left()
    # The plate, its name and the keys, from top to bottom.
    order = [window.plate, window.voice, window.about, window.below, window.record]
    tops = [area(part).top() for part in order]
    assert tops == sorted(tops)
    assert area(window.plate).left() == 0  # Its light reaches the sides of the column.
    assert not area(window.plate).intersects(panel)


def test_words_in_the_panel_start_on_one_line(desktop, monkeypatch, qtbot):
    monkeypatch.setenv("ELEVENLABS_API_KEY", KEY)
    window = desktop()
    starts = set()
    for page, part in (
        (HISTORY, window.history.empty_title),
        (VOICES, window.voices.search),
        (SETTINGS, window.settings.pages.currentWidget().widget().layout().itemAt(0)),
    ):
        window.show_side(page)
        qtbot.wait(20)
        if not isinstance(part, QWidget):
            holder = window.settings.pages.currentWidget().widget()
            starts.add(holder.mapTo(window, part.geometry().topLeft()).x())
        else:
            starts.add(part.mapTo(window, QPoint()).x())
    assert len(starts) == 1


def test_any_empty_part_of_the_shell_moves_the_window(desktop, monkeypatch, qtbot):
    window = desktop(speak=False)
    shell, moves = window.centralWidget(), []
    handle = SimpleNamespace(startSystemMove=lambda: moves.append(1))
    monkeypatch.setattr(type(window), "windowHandle", lambda _: handle)
    qtbot.mousePress(shell, MOUSE, pos=QPoint(200, 20))
    assert len(moves) == 1
    qtbot.mousePress(shell.panel, MOUSE, pos=QPoint(shell.panel.width() - 30, 12))
    assert len(moves) == 2
    qtbot.mousePress(shell.panel, MOUSE, pos=QPoint(4, shell.panel.height() - 80))
    qtbot.mousePress(shell, Qt.MouseButton.RightButton, pos=QPoint(200, 20))
    assert len(moves) == 2


def test_the_shell_is_painted_where_the_system_has_no_glass(desktop, qtbot):
    window = desktop(speak=False)
    assert not window.glass.shows
    assert not window.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    shot = window.grab().toImage()
    for spot in ((3, 3), (5, shot.height() // 2), (shot.width() - 3, shot.height() - 3)):
        assert shot.pixelColor(*spot).alpha() == 255


class _Fake:
    """Glass whose system answers as the test wants."""

    made = 0

    def __init__(self, window, radius):
        self.calls = window.calls
        _Fake.made += 1

    def fit(self, *, whole=False):
        answer = self.calls.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def test_the_shell_is_painted_as_soon_as_the_glass_is_gone(qapp, qtbot, monkeypatch, caplog):
    style.setup(qapp)
    monkeypatch.setattr(glass, "_system", lambda window: _Fake)
    window = QWidget()
    qtbot.addWidget(window)
    window.calls = [True, False, True, RuntimeError("Gone")]
    there = Glass(window, SHELL)
    shell = glass.Shell(there)
    shell.resize(400, 300)
    qtbot.addWidget(shell)

    def seen():
        there.lay()
        image = QImage(shell.size(), QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        shell.render(image, QPoint(), QRegion(), QWidget.RenderFlag.DrawChildren)
        return image.pixelColor(200, 150).alpha()

    assert 0 < seen() < 200  # Only milky.
    assert seen() == 255  # The system was set to show less transparency.
    assert 0 < seen() < 200
    assert seen() == 255
    there.lay()  # It isn't tried again.
    assert "can't be transparent" in caplog.text


def test_a_new_native_window_gets_glass_of_its_own(qapp, qtbot, monkeypatch):
    monkeypatch.setattr(glass, "_system", lambda window: _Fake)
    window = QWidget()
    qtbot.addWidget(window)
    window.calls = [True] * 9
    there, before = Glass(window, SHELL), _Fake.made
    there.lay()
    there.lay()
    assert _Fake.made == before + 1
    handle = int(window.winId())
    monkeypatch.setattr(window, "winId", lambda: handle + 1)
    there.lay()
    there.lay()
    assert _Fake.made == before + 2 and there.shows


def test_the_glass_is_laid_whenever_the_window_appears(desktop, monkeypatch):
    window, laid = desktop(speak=False), []
    window.hide()
    monkeypatch.setattr(window.glass, "lay", lambda: laid.append(1))
    window.show()
    assert laid


@pytest.mark.parametrize(
    ("allowed", "result", "shows"), [(1, 0, True), (0, 0, False), (1, -2147024809, False)]
)
def test_windows_shows_the_desktop_only_if_it_may(monkeypatch, allowed, result, shows):
    asked = []

    class Key:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    registry = SimpleNamespace(
        HKEY_CURRENT_USER=0, OpenKey=lambda *_: Key(), QueryValueEx=lambda *_: (allowed, 4)
    )
    monkeypatch.setitem(sys.modules, "winreg", registry)
    dwm = SimpleNamespace(
        DwmExtendFrameIntoClientArea=lambda *_: asked.append("frame") or 0,
        DwmSetWindowAttribute=lambda _, name, *__: asked.append(name) or result,
    )
    monkeypatch.setattr(ctypes, "WinDLL", lambda name: dwm, raising=False)
    window = SimpleNamespace(winId=lambda: 7)
    assert glass._Windows(window, 0).fit() is shows
    assert asked == (["frame", 38] if allowed else [])


# What moves


def test_the_marker_flows_to_the_chosen_tab(qapp, qtbot, monkeypatch):
    style.setup(qapp)
    monkeypatch.setattr(style, "calm", lambda: False)
    tabs = Tabs(("One", "Two", "Three"), "tab")
    qtbot.addWidget(tabs)
    tabs.group.button(0).setChecked(True)
    tabs.show()
    tabs.setFocus()  # So that no tab has the ring of the keyboard focus.

    def lit():
        """Where the marker is: the columns that differ from the background."""
        image = tabs.grab().toImage()
        row = round(4 * image.devicePixelRatio())
        plain = image.pixelColor(image.width() - 2, row)
        columns = [x for x in range(image.width()) if image.pixelColor(x, row) != plain]
        return columns[0], columns[-1]

    before = lit()
    tabs.group.button(2).setChecked(True)
    tabs._flow.pause()
    tabs._flow.now = 0.4
    left, right = lit()
    assert before[0] < left and right > before[1] + (left - before[0])  # Its front is ahead.
    tabs._flow.resume()
    qtbot.waitUntil(lambda: tabs._flow.now == 1)
    ratio = tabs.devicePixelRatioF()
    goal = tabs.group.button(2).geometry()
    assert lit()[0] >= goal.left() * ratio and lit()[1] <= (goal.right() + 1) * ratio


def test_nothing_flows_when_the_system_asks_for_less_motion(qapp, qtbot, monkeypatch):
    style.setup(qapp)
    monkeypatch.setattr(style, "calm", lambda: True)
    tabs, switch = Tabs(("One", "Two"), "tab"), style.Switch("On")
    for widget in (tabs, switch):
        qtbot.addWidget(widget)
        widget.show()
    tabs.group.button(0).setChecked(True)
    tabs.group.button(1).setChecked(True)
    switch.setChecked(True)
    assert tabs._flow.now == 1 and switch._flow.now == 1


def test_the_smallest_window_has_room_for_the_glass():
    assert min(SMALLEST.toTuple()) > 4 * SHELL
