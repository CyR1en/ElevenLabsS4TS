"""The plate, the finishes and the controls that S4TS draws itself."""

import re
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QColor, QFontDatabase, QPalette

from s4ts import plate, style
from s4ts.cables import cable_microphone, is_cable
from s4ts.plate import (
    QUARTZ,
    RULED,
    TINTS,
    WAVES,
    Mark,
    Overlay,
    Plate,
    Sand,
    engraving,
    figure,
)

SMOOTH = Qt.TransformationMode.SmoothTransformation


def test_a_voice_keeps_its_figure():
    assert figure("Sarah") == figure("SARAH")
    # These must never change, or people would lose the figures they know.
    assert (WAVES.index(figure("Sarah").wave), TINTS.index(figure("Sarah").tint)) == (28, 6)
    names = {figure(f"Voice {n}") for n in range(200)}
    assert len(names) > 100
    assert RULED not in names


@pytest.mark.parametrize("wave", WAVES)
def test_every_figure_is_whole_and_symmetrical(wave):
    height, _, _ = plate._waves(wave, 64)
    assert np.allclose(np.abs(height), np.abs(height[::-1]), atol=1e-9)
    assert np.allclose(np.abs(height), np.abs(height[:, ::-1]), atol=1e-9)
    # Enough lines to read as a figure, and enough space between them.
    still = np.mean(np.abs(height) < 0.12)
    assert 0.03 < still < 0.4


def test_sand_gathers_on_still_lines_and_stays_on_the_plate():
    wave = figure("Sarah").wave
    height = np.abs(plate._waves(wave, plate.GRID)[0])
    sand = Sand(3000)

    def moving():
        x, y = (sand.at * plate.GRID).astype(int)
        return height[y, x].mean()

    loose = moving()
    sand.settle(wave)
    assert moving() < loose / 5
    for _ in range(30):
        sand.step(wave, 0.05, 0.2)
        assert 0 < sand.at.min() and sand.at.max() < 1
    assert moving() > loose / 3


def test_plate_moves_only_while_something_happens(qapp, qtbot):
    style.setup(qapp)
    widget = Plate(grains=300)
    qtbot.addWidget(widget)
    widget.show_voice(figure("Sarah"))
    assert not widget.moving  # Hidden, so there is nothing to draw.
    widget.resize(80, 80)
    widget.show()
    qtbot.waitUntil(lambda: not widget.moving, timeout=5000)
    widget.source = lambda: 0.9
    widget.show_mode("record")
    qtbot.waitUntil(lambda: widget._level > 0.8 and widget._ring > 0.95)
    shot = widget.grab().toImage()
    size, block = shot.width(), shot.width() // 8
    middle = shot.copy(size // 2 - block, size // 2 - block, 2 * block, 2 * block).scaled(
        1, 1, mode=SMOOTH
    )
    corner = shot.copy(0, 0, 3, 3).scaled(1, 1, mode=SMOOTH)
    middle, corner = middle.pixelColor(0, 0), corner.pixelColor(0, 0)
    assert middle.red() - middle.green() > 40  # A red light behind the sand, not around it.
    assert abs(corner.red() - corner.green()) < 8
    widget.show_mode("idle")
    qtbot.waitUntil(lambda: not widget.moving, timeout=5000)
    widget.show_mode("play")
    widget.hide()
    assert not widget.moving


def _red(widget):
    """How red its middle is, whatever the colour of the sand."""
    shot = widget.grab().toImage()
    size, block = shot.width(), shot.width() // 8
    middle = shot.copy(size // 2 - block, size // 2 - block, 2 * block, 2 * block)
    color = middle.scaled(1, 1, mode=SMOOTH).pixelColor(0, 0)
    return color.red() - color.green()


@pytest.mark.parametrize("how", ["hidden", "minimized", "still"])
def test_the_red_light_goes_out_with_the_microphone(desktop, microphone, qtbot, monkeypatch, how):
    """Even if nothing is drawn at that moment. Red only ever means that it is on."""
    window = desktop(speak=False, overlay=False, activation="toggle")
    widget = window.plate
    if how == "still":
        monkeypatch.setattr(widget, "_calm", lambda: True)
    window.hotkeys.pressed.emit()
    qtbot.waitUntil(lambda: widget._ring > 0.95 and widget._level > 0.4)
    assert _red(widget) > 40
    if how == "hidden":
        window.hide()
    elif how == "minimized":
        window.showMinimized()
        qtbot.wait(20)
    window.hotkeys.cancelled.emit()
    assert window.session.action == "idle"
    window.showNormal()
    qtbot.waitUntil(lambda: not widget.moving, timeout=5000)
    assert not widget.isHidden() and widget._ring < 0.001
    assert _red(widget) < 20


def test_a_minimized_window_draws_nothing(desktop, microphone, qtbot):
    window = desktop(speak=False, overlay=False, activation="toggle")
    window.showMinimized()
    window.hotkeys.pressed.emit()
    qtbot.wait(60)
    assert window.session.action == "record" and not window.plate.moving
    window.showNormal()
    qtbot.waitUntil(lambda: window.plate.moving and window.plate._ring > 0.9)
    window.hotkeys.cancelled.emit()


@pytest.mark.parametrize("mode", ["seek", "form", "play"])
def test_with_less_motion_nothing_is_drawn_twice(qapp, qtbot, monkeypatch, mode):
    widget, painted = Plate(grains=300), []
    qtbot.addWidget(widget)
    monkeypatch.setattr(widget, "_calm", lambda: True)
    draw = widget.paintEvent
    monkeypatch.setattr(widget, "paintEvent", lambda event: painted.append(1) or draw(event))
    widget.resize(80, 80)
    widget.show()
    widget.show_mode(mode)
    qtbot.waitUntil(lambda: widget._rested)
    qtbot.wait(40)
    painted.clear()
    qtbot.wait(150)
    assert not painted
    assert widget.moving is (mode == "play")  # A voice can still get louder.
    widget.source = lambda: 0.8
    qtbot.wait(60)
    assert bool(painted) is (mode == "play")


def test_reduced_motion_holds_the_figure_still(qapp, qtbot, monkeypatch):
    widget = Plate(grains=300)
    qtbot.addWidget(widget)
    monkeypatch.setattr(widget, "_calm", lambda: True)
    widget.source = lambda: 0.9
    widget.show()
    widget.show_mode("record")
    qtbot.waitUntil(lambda: widget._ring > 0.5)
    before = widget._sand.at.copy()
    qtbot.wait(60)
    assert np.array_equal(before, widget._sand.at)
    assert widget._level > 0.8  # The level still shows around the edge.
    widget.show_mode("idle")
    qtbot.waitUntil(lambda: not widget.moving)


def test_overlay_never_takes_focus_and_leaves_when_done(qapp, qtbot):
    overlay = Overlay()
    qtbot.addWidget(overlay)
    overlay.show_stage("Listening")
    assert overlay.hint.isVisible()
    assert overlay.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
    overlay.show_stage("Pasted", done=True)
    assert overlay.isVisible() and not overlay.hint.isVisible()
    qtbot.waitUntil(lambda: not overlay.isVisible(), timeout=4000)


def test_engraving_is_sharp_at_every_scale(qapp):
    for ratio in (1.0, 1.25, 2.0):
        mark = engraving(figure("Sarah"), 34, ratio)
        assert mark.width() == round(34 * ratio)
        assert mark.devicePixelRatio() == ratio


@pytest.mark.parametrize("name", ["BLACK", "SILVER"])
def test_a_figure_can_be_made_out_in_lists(qapp, monkeypatch, name):
    look = getattr(style, name)
    monkeypatch.setattr(style, "_finish", look)
    for ground in (look.panel, look.hover, look.chosen):
        assert all(_contrast(plate._color(tint), ground) >= 3 for tint in (*TINTS, QUARTZ))


def test_the_sand_takes_the_colour_of_the_finish(qapp, qtbot, monkeypatch):
    monkeypatch.setattr(style, "_finish", style.BLACK)
    widget = Plate(grains=300)
    qtbot.addWidget(widget)
    widget.resize(80, 80)
    widget.show()
    light = widget._tint.mean()
    monkeypatch.setattr(style, "_finish", style.SILVER)
    qapp.sendEvent(widget, QEvent(QEvent.Type.PaletteChange))
    assert widget._tint.mean() < light / 2


def test_the_figures_in_history_change_with_the_finish(qapp, qtbot, monkeypatch):
    mark = Mark(figure("Sarah"), 34)
    qtbot.addWidget(mark)
    seen = []
    for name in ("BLACK", "SILVER", "BLACK"):
        monkeypatch.setattr(style, "_finish", getattr(style, name))
        seen.append(mark.grab().toImage())
    assert seen[0] == seen[2] != seen[1]


# The finishes


@pytest.mark.parametrize("name", ["BLACK", "SILVER"])
def test_finish_styles_everything_and_bundles_its_fonts(qapp, monkeypatch, name):
    look = getattr(style, name)
    monkeypatch.setattr(style, "BLACK", look)
    monkeypatch.setattr(style, "SILVER", look)
    style.setup(qapp)
    assert "@" not in qapp.styleSheet()
    assert qapp.palette().color(QPalette.ColorRole.Window) == QColor(look.body)
    families = set(QFontDatabase.families())
    assert set(re.findall(r'font-family: "([^"]+)"', style.CSS)) <= families
    monkeypatch.undo()
    style.setup(qapp)


def _luminance(color):
    parts = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in color]
    return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]


def _contrast(a, b):
    high, low = sorted((_luminance(QColor(color).getRgbF()[:3]) for color in (a, b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("look", [style.BLACK, style.SILVER], ids=["black", "silver"])
def test_text_and_controls_are_easy_to_see(look):
    for surface in (look.body, look.panel, look.field):
        for text in (look.ink, look.soft, look.faint, look.warn):
            assert _contrast(text, surface) >= 4.5
        for part in (look.edge, look.focus):
            assert _contrast(part, surface) >= 3
    assert _contrast(look.rim, look.panel) >= 3
    assert _contrast(look.key_ink, look.key) >= 7
    assert _contrast("#FFFFFF", style.TALLY) >= 4.5


@pytest.mark.parametrize("look", [style.BLACK, style.SILVER], ids=["black", "silver"])
@pytest.mark.parametrize("ratio", [1, 1.1, 1.25, 1.5, 1.75, 2, 2.25])
def test_outlines_are_as_clear_at_every_scale(look, ratio):
    screens = [SimpleNamespace(devicePixelRatio=lambda: ratio)]
    cover = style._cover(SimpleNamespace(screens=lambda: screens))
    assert (cover == 1) is (ratio in {1, 1.5, 1.75, 2, 2.25})
    line, ground = (
        np.array(QColor(color).getRgbF()[:3])
        for color in (style._firm(look.rim, look.panel, cover), look.panel)
    )
    drawn = QColor.fromRgbF(*(ground + (line - ground) * cover))
    assert _contrast(drawn, look.panel) >= 3


# Virtual cables


@pytest.mark.parametrize(
    ("output", "microphone"),
    [
        ("CABLE Input (VB-Audio Virtual Cable)", "CABLE Output"),
        ("BlackHole 2ch", "BlackHole 2ch"),
    ],
)
def test_cables_are_recognized_with_their_other_end(output, microphone):
    assert is_cable(output)
    assert cable_microphone(output) == microphone


def test_ordinary_speakers_are_not_cables():
    for name in ("MacBook Pro Speakers", "Realtek Audio", "System default", "AirPods"):
        assert not is_cable(name)
