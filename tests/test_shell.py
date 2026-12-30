"""The window around the work: setting up, its size and place, the keyboard, and how it is drawn."""

import json
import math
import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from helpers import CABLE, KEY, MOUSE, said, say
from PySide6.QtCore import QMargins, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QAccessible, QColor, QIcon, QPixmap, QWheelEvent
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QKeySequenceEdit,
    QLineEdit,
    QPlainTextEdit,
    QSlider,
    QWidget,
)

from s4ts import audio, eleven, local, placement, plate, shortcuts, style
from s4ts.catalog import BUILT_IN, FIRST_VOICE, Voice
from s4ts.plate import LOOSE, RULED, Plate, figure
from s4ts.preferences import CALLS, RECOGNITION, SECTIONS, SHORTCUT, TEXT, VOICE
from s4ts.style import Switch
from s4ts.window import HISTORY, SETTINGS, VOICES, TalkKey

ADA, BO = Voice("a", "Ada - Calm"), Voice("b", "Bo", "British male")


@pytest.fixture
def account(monkeypatch):
    """An account with two voices of its own. Holds the keys it was asked with."""
    asked = []
    monkeypatch.setattr(eleven, "list_voices", lambda key: asked.append(key) or [ADA, BO])
    return asked


@pytest.fixture(params=["black", "silver"])
def look(request, qapp, monkeypatch):
    """Draw in one finish, whatever this computer's appearance is."""
    colors = getattr(style, request.param.upper())
    for name in ("BLACK", "SILVER"):
        monkeypatch.setattr(style, name, colors)
    yield colors
    monkeypatch.undo()
    style.setup(qapp)


# The voice after connecting


@pytest.mark.parametrize("how", ["settings", "environment", "import"])
def test_a_key_from_elsewhere_gets_a_voice_that_works(desktop, account, monkeypatch, qtbot, how):
    if how == "environment":
        monkeypatch.setenv("ELEVENLABS_API_KEY", KEY)
    window = desktop()
    if how == "settings":
        window.preferences(VOICE)
        window.settings.secret["elevenlabs"].setText(KEY)
        window.settings.secret["elevenlabs"].editingFinished.emit()
    elif how == "import":
        window.show_side(HISTORY)
        window._commit(window.cfg, {"elevenlabs": KEY})
    qtbot.waitUntil(lambda: window.cfg["voice_id"] == "a")
    assert window.store.read_settings()["voice_name"] == "Ada - Calm"
    assert (window.voice.text(), window.about.text()) == ("Ada", "Calm")
    assert window.record.text() == "Hold to talk"
    assert not window.voices.isVisible()
    if how != "environment":
        assert "until you quit" in window.status.text()  # Still worth reading.
    window._save({"volume": 0.5})
    qtbot.wait(20)
    assert account == [KEY]  # Once is enough for one key.


@pytest.mark.parametrize(
    "cfg",
    [
        {"voice_id": "mine", "voice_name": "Mine"},
        {"voice_id": FIRST_VOICE, "voice_name": ""},  # Pasted, so somebody chose it.
        {"speak": False},
    ],
)
def test_a_chosen_voice_stays_and_nothing_is_asked_at_launch(
    desktop, account, monkeypatch, qtbot, cfg
):
    monkeypatch.setenv("ELEVENLABS_API_KEY", KEY)
    window = desktop(**cfg)
    qtbot.wait(30)
    assert not account
    if window.cfg["speak"]:
        window.show_side(VOICES)
        qtbot.waitUntil(lambda: bool(window.voices.voices))
        assert window.cfg["voice_id"] == cfg["voice_id"]


def test_the_voice_comes_from_the_latest_key(desktop, monkeypatch, qtbot):
    asked, old = threading.Event(), threading.Event()

    def list_voices(key):
        if key == "old":
            asked.set()
            old.wait(3)
            return [ADA]
        return [BO]

    monkeypatch.setattr(eleven, "list_voices", list_voices)
    window = desktop()
    window._commit(window.cfg, {"elevenlabs": "old"})
    qtbot.waitUntil(asked.is_set)
    window._commit(window.cfg, {"elevenlabs": "new"})
    qtbot.waitUntil(lambda: window.cfg["voice_id"] == "b")
    with qtbot.waitSignal(window.voices.tasks._finished):
        old.set()
    qtbot.wait(20)
    assert window.cfg["voice_id"] == "b"
    assert [voice.id for voice in window.voices.voices] == ["b"]


def test_the_voice_never_changes_during_a_job(desktop, microphone, monkeypatch, qtbot):
    loaded = threading.Event()
    monkeypatch.setenv("ELEVENLABS_API_KEY", KEY)
    monkeypatch.setattr(eleven, "list_voices", lambda _: loaded.wait(3) and [ADA])
    window = desktop()
    qtbot.mousePress(window.record, MOUSE)
    qtbot.waitUntil(lambda: window.stage.text() == "Listening")
    before = window.status.text()
    loaded.set()
    qtbot.waitUntil(lambda: bool(window.voices.voices))
    assert window.session.busy and window.cfg["voice_id"] == FIRST_VOICE
    assert window.status.text() == before
    window._escape()
    assert window.cfg["voice_id"] == "a"


def test_a_picked_voice_follows_the_account_and_a_chosen_one_stays(desktop, monkeypatch, qtbot):
    voices = {"one": [ADA, BO], "two": [BO]}
    monkeypatch.setattr(eleven, "list_voices", lambda key: voices[key])
    window = desktop()
    window._commit(window.cfg, {"elevenlabs": "one"})
    qtbot.waitUntil(lambda: window.cfg["voice_id"] == "a")
    window.quit()
    window = desktop()  # Also after a restart.
    window._commit(window.cfg, {"elevenlabs": "two"})
    qtbot.waitUntil(lambda: window.cfg["voice_id"] == "b")
    window._commit(window.cfg, {"elevenlabs": "one"})
    window.show_side(VOICES)
    qtbot.waitUntil(lambda: len(window.voices.voices) == 2)
    assert window.cfg["voice_id"] == "b"  # This account has it too.

    window._choose_voice("b", "Bo")  # The same one, but chosen now.
    voices["three"] = [ADA]
    window._commit(window.cfg, {"elevenlabs": "three"})
    window.voices.load_once()
    qtbot.waitUntil(lambda: window.voices.voices == [ADA])
    qtbot.wait(20)
    assert window.cfg["voice_id"] == "b"
    window._choose_voice("a", "Ada")
    window._commit(window.cfg, {"elevenlabs": "two"})
    qtbot.waitUntil(lambda: window.voices.voices == [BO])
    qtbot.wait(20)
    assert window.cfg["voice_id"] == "a"


@pytest.mark.parametrize("how", ["environment", "text only"])
def test_a_picked_voice_follows_a_key_that_changed_unseen(desktop, monkeypatch, qtbot, how):
    voices = {"one": [ADA], "two": [BO]}
    monkeypatch.setattr(eleven, "list_voices", lambda key: voices[key])
    monkeypatch.setenv("ELEVENLABS_API_KEY", "one")
    window = desktop()
    qtbot.waitUntil(lambda: window.cfg["voice_id"] == "a")
    if how == "environment":
        window.quit()
        monkeypatch.setenv("ELEVENLABS_API_KEY", "two")
        window = desktop()
    else:
        window._save({"speak": False})
        monkeypatch.setenv("ELEVENLABS_API_KEY", "two")
        window._commit(window.cfg, {"elevenlabs": "two"})
        window._save({"speak": True})
    qtbot.waitUntil(lambda: window.cfg["voice_id"] == "b")


def test_a_pick_that_was_not_saved_is_made_again(desktop, monkeypatch, qtbot):
    voices = {"one": [ADA], "two": [BO]}
    monkeypatch.setattr(eleven, "list_voices", lambda key: voices[key])
    window = desktop()
    window._commit(window.cfg, {"elevenlabs": "one"})
    qtbot.waitUntil(lambda: window.cfg["voice_id"] == "a")

    def fail(_):
        raise RuntimeError("The disk is full.")

    with monkeypatch.context() as patch:
        patch.setattr(window.store, "write_settings", fail)
        window._commit(window.cfg, {"elevenlabs": "two"})
        qtbot.waitUntil(lambda: "disk is full" in window.status.text())
    assert window.cfg["voice_id"] == "a" and window._picked.read_text("utf-8") == "a"
    window._settle()
    assert window.cfg["voice_id"] == "b" and window._picked.read_text("utf-8") == "b"


def test_an_account_without_voices_says_so(desktop, held, monkeypatch, qtbot):
    monkeypatch.setenv("ELEVENLABS_API_KEY", KEY)
    monkeypatch.setattr(eleven, "list_voices", lambda _: [])
    window = desktop()
    qtbot.waitUntil(lambda: window.record.text() == "Choose a voice")
    assert window.voice.text() == "No voice yet" and window.plate.shape == LOOSE
    assert "no voices yet" in window.status.text()
    gate = held(eleven, "list_voices", [ADA])  # One was added on elevenlabs.io.
    window._press()
    assert window.voices._loading and "no voices yet" in window.status.text()
    assert window.record.text() == "Choose a voice"  # As long as nothing else is known.
    gate.set()
    qtbot.waitUntil(lambda: window.cfg["voice_id"] == "a")
    assert window.voice.text() == "Ada"


@pytest.mark.parametrize("again", [False, True])
def test_the_built_in_voice_can_be_chosen(desktop, monkeypatch, qtbot, again):
    eldrin = Voice(FIRST_VOICE, "Eldrin")
    voices = {"one": [ADA, eldrin], "two": [BO]}
    monkeypatch.setattr(eleven, "list_voices", lambda key: voices[key])
    monkeypatch.setenv("ELEVENLABS_API_KEY", "one")
    window = desktop(voice_id="a", voice_name="Ada")
    window.show_side(VOICES)
    qtbot.waitUntil(lambda: window.voices.voices == [ADA, eldrin])
    window.voices.choose(eldrin)
    monkeypatch.setenv("ELEVENLABS_API_KEY", "two")
    if again:
        window.quit()
        window = desktop()
        window.show_side(VOICES)
    else:
        window._commit(window.cfg, {"elevenlabs": "two"})
    qtbot.waitUntil(lambda: window.voices.voices == [BO])
    qtbot.wait(20)
    assert window.cfg["voice_id"] == FIRST_VOICE


def test_a_choice_that_was_not_saved_does_not_count(desktop, monkeypatch, qtbot):
    voices = {"one": [ADA, BO], "two": [BO]}
    monkeypatch.setattr(eleven, "list_voices", lambda key: voices[key])
    window = desktop()
    window._commit(window.cfg, {"elevenlabs": "one"})
    qtbot.waitUntil(lambda: window.cfg["voice_id"] == "a")

    def fail(_):
        raise RuntimeError("The disk is full.")

    with monkeypatch.context() as patch:
        patch.setattr(window.store, "write_settings", fail)
        window._choose_voice("b", "Bo")
    assert window.cfg["voice_id"] == "a"
    window._commit(window.cfg, {"elevenlabs": "two"})
    qtbot.waitUntil(lambda: window.cfg["voice_id"] == "b")


def test_a_new_key_for_a_refused_one_is_used_at_once(desktop, microphone, monkeypatch, qtbot):
    def list_voices(key):
        if key != "sk_good":
            raise eleven.RejectedKeyError
        return [ADA]

    monkeypatch.setattr(eleven, "list_voices", list_voices)
    window = desktop(voice_id="a", voice_name="Ada")
    window._commit(window.cfg, {"elevenlabs": "sk_bad"})
    window.show_side(VOICES)
    qtbot.waitUntil(lambda: window.record.text() == "Replace your API key")
    window.preferences(VOICE)
    field = window.settings.secret["elevenlabs"]
    field.setFocus()
    field.setText("sk_good")
    window._press()  # The talk key doesn't take the cursor on a Mac.
    assert window.session.busy and window.session._speech.keys["elevenlabs"] == "sk_good"


def test_a_picked_voice_goes_with_its_account(desktop, monkeypatch, qtbot):
    voices = {"one": [ADA], "two": []}
    monkeypatch.setattr(eleven, "list_voices", lambda key: voices[key])
    window = desktop()
    window._commit(window.cfg, {"elevenlabs": "one"})
    qtbot.waitUntil(lambda: window.voice.text() == "Ada")
    window._commit(window.cfg, {"elevenlabs": "two"})
    qtbot.waitUntil(lambda: window.record.text() == "Choose a voice")
    assert window.voice.text() == "No voice yet"
    window._save({"provider": "sixtydb"})
    assert "no voices yet" not in window.status.text()


def test_voices_that_did_not_load_are_asked_for_again(desktop, monkeypatch, qtbot):
    online, asked = [], []

    def list_voices(_):
        asked.append(True)
        if not online:
            raise RuntimeError("The connection failed.")
        return [ADA]

    monkeypatch.setenv("ELEVENLABS_API_KEY", KEY)
    monkeypatch.setattr(eleven, "list_voices", list_voices)
    window = desktop()
    qtbot.waitUntil(lambda: window.record.text() == "Choose a voice")
    assert "couldn't load your voices" in window.status.text()  # Nobody says "Eldrin says it".
    assert window.voice.text() == "No voice yet" and not window.change.isVisible()
    window.show_side(VOICES)
    qtbot.waitUntil(window.voices.reload.isEnabled)
    assert not window.voices.model.rows  # Choosing the built-in voice would change nothing.
    gap = window.voices.status.geometry().top() - window.voices.search.geometry().bottom()
    assert 0 < gap < 30
    count = len(asked)
    for step in range(5):  # Other changes are no reason to ask.
        window._save({"volume": 0.5 + step / 10})
        qtbot.wait(10)
    assert len(asked) == count
    online.append(True)
    qtbot.mouseClick(window.record, MOUSE)
    qtbot.waitUntil(lambda: window.cfg["voice_id"] == "a")
    assert window.record.text() == "Hold to talk"
    assert "couldn't load" not in window.status.text()


def test_a_key_connected_during_a_job_is_saved_after_it(desktop, microphone, monkeypatch, qtbot):
    answer = threading.Event()
    monkeypatch.setattr(eleven, "list_voices", lambda _: answer.wait(5) and [ADA])
    monkeypatch.setattr(local, "transcribe_whisper", lambda *_, **__: "Hi")
    window = desktop(speak=False)
    window.show_side(VOICES)
    window.voices.key.setText(KEY)
    qtbot.mouseClick(window.voices.join, MOUSE)
    window._press_shortcut()
    qtbot.waitUntil(lambda: window.stage.text() == "Listening")
    with qtbot.waitSignal(window.voices.tasks._finished):
        answer.set()
    qtbot.wait(20)
    assert window.session.action == "record" and not window.keys["elevenlabs"]
    window.session.send("release", origin="shortcut")
    qtbot.waitUntil(lambda: window.keys["elevenlabs"] == KEY)
    assert window.cfg["voice_id"] == "a" and not window.session.busy


def test_quitting_during_a_job_saves_a_key_that_waits(desktop, microphone, monkeypatch, qtbot):
    window = desktop(speak=False)
    window._press_shortcut()
    window._connected(KEY)
    assert not window.keys["elevenlabs"]
    window.quit()
    assert window.store.key("elevenlabs") == KEY


def test_a_rejected_key_from_the_environment_is_named(desktop, monkeypatch, qtbot):
    def list_voices(_):
        raise eleven.RejectedKeyError

    monkeypatch.setenv("ELEVENLABS_API_KEY", KEY)
    monkeypatch.setattr(eleven, "list_voices", list_voices)
    window = desktop()
    qtbot.waitUntil(lambda: window.record.text() == "Check your API key")
    assert window.voice.text() == "No voice yet"
    assert "ELEVENLABS_API_KEY" in window.status.text()
    qtbot.mouseClick(window.record, MOUSE)
    assert "ELEVENLABS_API_KEY" in window.status.text() and window.voices.isVisible()


def test_a_message_and_a_broken_shortcut_are_both_seen(desktop, qtbot, tmp_path):
    (tmp_path / "history.json").write_text("{broken")
    window = desktop(speak=False, history_days=7)
    assert "unreadable" in window.status.text()
    window._binding_failed("Allow it.")  # What macOS answers at the first launch.
    assert "unreadable" in window.status.text()
    assert window.fix.isVisible() and window.fix.text() == "Fix the shortcut"
    qtbot.mouseClick(window.fix, MOUSE)
    assert window.settings.access_note.text() == "Allow it."


def test_the_way_to_calls_stays_until_a_cable_is_chosen(desktop, speaker, qtbot):
    window = desktop(voice_id="c", voice_name="Cy")
    assert window.history.guide.isVisible() and not window.fix.isVisible()
    say(window, qtbot, "First")
    assert window.fix.text() == "Use it in a call or game" and window.fix.isVisible()
    assert not window.status.isVisible()  # Nothing else to say, so no empty line either.
    qtbot.mouseClick(window.fix, MOUSE)
    assert window.settings.pages.currentIndex() == CALLS
    window._save({"output_id": CABLE})
    assert not window.fix.isVisible() and "won't hear it" in window.status.text()
    window._save({"output_id": "", "speak": False})
    assert not window.fix.isVisible()


def test_the_built_in_voice_is_the_engines(desktop):
    window = desktop()
    assert (window.cfg["voice_id"], window.cfg["voice_name"]) == BUILT_IN


# What is missing


def test_first_run_has_one_clear_action(desktop, account, qtbot):
    window = desktop()
    assert window.focusWidget() is window.voices.key
    assert window.voice.text() == "No voice yet"
    assert not window.about.text() and not window.change.isVisible()
    assert "Eldrin" not in window.editor.placeholderText()
    assert window.plate.shape == LOOSE
    assert window.record.text() == "Connect ElevenLabs" and window.record.quiet
    window.show_side(HISTORY)
    assert not window.record.quiet
    qtbot.mouseClick(window.record, MOUSE)
    assert window.record.quiet and window.focusWidget() is window.voices.key
    window.voices.key.setText(KEY)
    qtbot.mouseClick(window.voices.join, MOUSE)
    qtbot.waitUntil(lambda: window.voice.text() == "Ada")
    assert window.change.isVisible() and not window.record.quiet
    assert window.plate.shape == figure("Ada - Calm")


def test_the_talk_key_names_a_missing_hex_and_leads_to_it(desktop, monkeypatch, qtbot):
    looked, found = [], []
    monkeypatch.setattr(local, "find_hex", lambda: looked.append(1) or next(iter(found), None))
    window = desktop(speak=False, recognizer="hex")
    assert window.record.text() == "Set up Hex"
    assert "Hex isn't installed" in window.status.text()

    def turn_pages():
        before = len(looked)
        for side in (VOICES, SETTINGS, HISTORY) * 5:
            window.show_side(side)
            window.notify("")
        assert len(looked) == before  # Looking takes time, so not at every turn.

    turn_pages()
    qtbot.mouseClick(window.record, MOUSE)
    assert not window.session.busy
    assert window.stack.currentIndex() == SETTINGS
    assert window.settings.pages.currentIndex() == RECOGNITION
    found.append("/usr/local/bin/hex")
    assert not window._guide()  # Installed meanwhile, so the next press talks.
    turn_pages()


def test_another_recognizer_never_looks_for_hex(desktop, monkeypatch):
    monkeypatch.setattr(local, "find_hex", lambda: pytest.fail("Nobody asked for Hex"))
    window = desktop(speak=False)
    window._save({"language": "en"})
    assert window.record.text() == "Hold to talk"


def test_a_refused_key_leads_to_where_it_can_be_replaced(desktop, monkeypatch, qtbot):
    def refuse(_):
        raise eleven.RejectedKeyError

    monkeypatch.setattr(eleven, "list_voices", refuse)
    window = desktop(voice_id="mine", voice_name="Mine")
    window._commit(window.cfg, {"elevenlabs": KEY})
    window.show_side(VOICES)
    qtbot.waitUntil(lambda: window.voices.refused)
    qtbot.waitUntil(lambda: window.record.text() == "Replace your API key")
    window.show_side(HISTORY)
    qtbot.mouseClick(window.record, MOUSE)
    assert not window.session.busy
    assert "didn't accept your API key" in window.status.text()
    assert window.focusWidget() is window.voices.key and window.voices.key.isVisible()
    window._save({"speak": False})
    assert window.record.text() == "Hold to talk"  # Nothing here needs the key now.


def test_a_missing_60db_voice_or_key_puts_the_cursor_in_its_field(desktop, monkeypatch, qtbot):
    window = desktop(provider="sixtydb", sixtydb_voice_id="")
    assert window.voice.text() == "No voice yet" and not window.record.quiet
    qtbot.mouseClick(window.record, MOUSE)
    assert window.focusWidget() is window.settings.secret["sixtydb"]
    window._commit(window.cfg, {"sixtydb": KEY})
    window.show_side(HISTORY)
    assert window.plate.shape == LOOSE
    qtbot.mouseClick(window.record, MOUSE)
    assert window.focusWidget() is window.voices.sixty


def test_removing_a_key_says_what_happened(desktop):
    class Locked:
        def get_password(self, _, provider):
            return KEY if provider == "elevenlabs" else None

        def delete_password(self, *_):
            raise RuntimeError

    window = desktop(voice_id="mine")
    window._commit(window.cfg, {"elevenlabs": KEY})
    window._commit(window.cfg, {"elevenlabs": ""})
    assert window.status.text() == window._advice()  # It was never stored, so all is well.
    window.store._session.clear()
    window.store._keyring = Locked()
    window._commit(window.cfg, {"elevenlabs": ""})
    assert not window.keys["elevenlabs"]
    assert "didn't delete it" in window.status.text()
    assert "works until" not in window.status.text()


def test_a_failed_write_puts_the_engine_back_on_the_old_settings(desktop, clip, monkeypatch, qtbot):
    monkeypatch.setattr(local, "transcribe_whisper", lambda *a, **kw: "Hello")
    window = desktop(speak=False)

    def full(_):
        raise RuntimeError("The disk is full.")

    monkeypatch.setattr(window.store, "write_settings", full)
    window._save({"replacements": [{"phrase": "Hello", "replacement": "Goodbye"}]})
    assert window.status.text() == "The disk is full."
    window.session.send("file", path=clip)
    qtbot.waitUntil(lambda: not window.session.busy)
    assert said(window) == ["Hello"]


# Size and place


def _screens(monkeypatch, *areas):
    screens = [SimpleNamespace(availableGeometry=lambda area=area: area) for area in areas]
    app = SimpleNamespace(screens=lambda: screens)
    monkeypatch.setattr(placement, "QGuiApplication", app)


@pytest.mark.parametrize("screen", [(1280, 720), (1366, 768), (1536, 864)])
@pytest.mark.parametrize("left", [None, QRect(300, 200, 1900, 1100)])
def test_the_window_opens_within_a_laptop_screen(screen, left):
    area = QRect(0, 0, screen[0], screen[1] - 48)  # Above a taskbar.
    frame = QMargins(8, 31, 8, 8)
    place = placement.fit(left, [area], frame)
    assert area.contains(place.marginsAdded(frame))
    assert place.width() >= 860 and place.height() >= 540
    if left is None:
        assert place.width() == 980


# What a taskbar and a title bar leave of 1920x1080 at 200 %, and of 1280x720 at 150 %.
@pytest.mark.parametrize("area", [QRect(0, 0, 960, 492), QRect(0, 0, 853, 432)])
def test_the_main_controls_are_on_a_magnified_screen(desktop, monkeypatch, qtbot, area):
    _screens(monkeypatch, area)
    window = desktop()
    window.show_side(HISTORY)
    qtbot.wait(20)
    window.notify("The recording was silent. Check that the microphone is not muted and " * 2)
    qtbot.wait(20)
    for part in (window.sound, window.record, window.composer, window.speak, window.status):
        assert area.contains(QRect(part.mapToGlobal(QPoint()), part.size()))
    assert window.status.height() >= window.status.heightForWidth(window.status.width())
    assert not window.plate.geometry().intersects(window.voice.geometry())


def test_everything_is_on_a_small_screen(desktop, monkeypatch, qtbot):
    _screens(monkeypatch, QRect(0, 0, 1280, 672))
    window = desktop()
    window.show_side(HISTORY)
    qtbot.wait(20)
    assert window.frameGeometry().height() <= 672
    inside = QRect(QPoint(), window.size())
    for part in (window.record, window.sound, window.editor, window.plate):
        assert inside.contains(QRect(part.mapTo(window, QPoint()), part.size()))


@pytest.mark.parametrize("speak", [True, False])
def test_every_page_fits_the_smallest_window(desktop, account, monkeypatch, qtbot, speak):
    window = desktop(speak=speak)
    window.resize(window.minimumSize())
    for index in (HISTORY, VOICES, SETTINGS):
        window.show_side(index)
        qtbot.wait(20)
        needed = window.centralWidget().minimumSizeHint()
        assert needed.height() <= window.height() and needed.width() <= window.width()
        assert window.plate.height() >= 100


def test_the_window_opens_the_way_it_was_left(desktop, monkeypatch, qtbot, tmp_path):
    _screens(monkeypatch, QRect(0, 0, 1920, 1080), QRect(1920, 0, 1920, 1080))
    first = desktop(speak=False)
    first.setGeometry(2100, 90, 1240, 860)
    first.close()
    assert "place" not in (tmp_path / "settings.json").read_text("utf-8")
    second = desktop(speak=False)
    assert second.geometry() == QRect(2100, 90, 1240, 860)
    second.showMaximized()
    second.close()
    third = desktop(speak=False)
    assert third.isMaximized()
    third.close()
    _screens(monkeypatch, QRect(0, 0, 1920, 1080))  # The second screen is gone.
    fourth = placement.fit(QRect(2100, 90, 1240, 860), [QRect(0, 0, 1920, 1080)], QMargins())
    assert fourth == QRect(340, 110, 1240, 860)


@pytest.mark.parametrize(
    "content",
    [
        b"\xff{",
        b"[]",
        b"{}",
        b'{"place": null}',
        b'{"place": [1, 2, 3], "maximized": false}',
        b'{"place": [0, 0, -5, 0], "maximized": false}',
        b'{"place": [0, 0, 1e400, 700], "maximized": false}',
        b'{"place": ["0", 0, 900, 700], "maximized": false}',
    ],
)
def test_a_damaged_place_is_ignored(desktop, tmp_path, monkeypatch, content):
    _screens(monkeypatch, QRect(0, 0, 1920, 1080))
    (tmp_path / "window.json").write_bytes(content)
    window = desktop(speak=False)
    assert window.size() == placement.OPENING
    window.close()
    assert json.loads((tmp_path / "window.json").read_text("utf-8"))["place"][2:] == [980, 720]


def test_opening_a_setting_keeps_the_window_as_it_is(desktop, qtbot):
    window = desktop(speak=False)
    for state in (Qt.WindowState.WindowMaximized, Qt.WindowState.WindowFullScreen):
        window.setWindowState(state)
        window.history.settings.emit()
        assert window.windowState() & state
        window.setWindowState(state | Qt.WindowState.WindowMinimized)
        window.show_window()
        assert window.windowState() & ~Qt.WindowState.WindowActive == state


# The keyboard


@pytest.mark.parametrize(
    ("platform", "names", "wrong"),
    [
        ("darwin", "Command, Option or Control", ("Ctrl", "Alt", "Meta")),
        ("win32", "Ctrl, Alt or the Windows key", ("Meta", "Command")),
        ("linux", "Ctrl, Alt or Super", ("Meta", "Command")),
    ],
)
def test_shortcut_errors_name_the_keys_on_this_keyboard(monkeypatch, platform, names, wrong):
    monkeypatch.setattr(shortcuts, "_PLATFORM", platform)
    for keys in ("K", "Ctrl+Alt", "Meta+Tab"):
        with pytest.raises(ValueError) as error:
            shortcuts.validate_shortcut(keys)
        assert names in str(error.value)
        if platform == shortcuts.sys.platform:  # Qt writes the chord itself for this system.
            assert not any(word in str(error.value) for word in wrong)
    if platform != "darwin" != shortcuts.sys.platform:
        name = "Win" if platform == "win32" else "Super"
        # Older versions of Qt put them in another order.
        assert set(shortcuts.shortcut_name("Ctrl+Meta+K").split("+")) == {"Ctrl", name, "K"}


def _tab(window, qtbot):
    """Every stop that Tab makes, from the start until it comes round again."""
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow)
    window.centralWidget().setFocus()
    stops = []
    while True:
        qtbot.keyClick(QApplication.focusWidget() or window, Qt.Key.Key_Tab)
        stop = window.focusWidget()
        if stop in stops:
            return stops
        stops.append(stop)
        assert len(stops) < 200


def _name(widget):
    face = QAccessible.queryAccessibleInterface(widget)
    if isinstance(widget, QComboBox):
        # Outside Windows, Qt gives the choice as the name, and the name as a label beside it.
        beside = face.relations(QAccessible.RelationFlag.Label)
        return beside[0][0].text(QAccessible.Text.Name) if beside else ""
    return face.text(QAccessible.Text.Name)


@pytest.mark.parametrize("side", [HISTORY, VOICES, SETTINGS])
def test_tab_lands_on_the_open_page(desktop, qtbot, side):
    window = desktop(speak=False)
    window.show_side(side)
    tabs = [stop for stop in _tab(window, qtbot) if stop in window.nav.buttons()]
    assert tabs == [window.nav.button(side)]
    tabs[0].setFocus()
    qtbot.keyClick(tabs[0], Qt.Key.Key_Left if side else Qt.Key.Key_Right)
    assert window.stack.currentIndex() == (side - 1 if side else 1)
    now = [stop for stop in _tab(window, qtbot) if stop in window.nav.buttons()]
    assert now == [window.nav.button(window.stack.currentIndex())]


def test_tab_goes_through_the_window_in_the_order_it_is_seen(desktop, speaker, qtbot):
    window = desktop()
    for text in ("One", "Two"):
        say(window, qtbot, text)
    window.editor.setPlainText("Next")
    for height, scrolls in ((720, False), (440, True), (720, False)):
        window.resize(980, height)
        bar = window.history.area.verticalScrollBar()
        qtbot.waitUntil(lambda bar=bar, scrolls=scrolls: (bar.maximum() > 0) is scrolls)
        lines = list(window.history.lines)
        qtbot.waitUntil(lambda shown=lines: all(line.more.isVisible() for line in shown))
        stops = _tab(window, qtbot)
        expected = [
            *(window.change, window.sound, window.record),
            *(window.nav.button(HISTORY), window.history.query, window.history.options),
            *([window.history.area] if scrolls else []),  # The arrow keys do something there.
            *(button for line in lines for button in (line.listen, line.copy, line.more)),
            *(window.editor, window.open_file, window.speak),
        ]
        assert [stop for stop in stops if stop in expected] == expected
        if not scrolls:
            say(window, qtbot, "Three")  # A new line joins in its place.
            window.editor.setPlainText("Next")


def test_the_list_shows_that_the_keyboard_is_there(desktop, speaker, qtbot):
    window = desktop()
    for text in ("One", "Two", "Three"):
        say(window, qtbot, text)
    window.resize(980, 440)
    area = window.history.area
    qtbot.waitUntil(lambda: area.focusPolicy() == Qt.FocusPolicy.TabFocus)
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow)
    window.history.options.setFocus(Qt.FocusReason.TabFocusReason)

    def edge():
        shot = window.history.grab().toImage()
        ratio = shot.devicePixelRatio()
        side = area.geometry()
        spots = ((side.left() - 8 + step / 4, side.center().y()) for step in range(-2, 7))
        return {shot.pixelColor(round(x * ratio), round(y * ratio)).name() for x, y in spots}

    before = edge()
    qtbot.keyClick(window.history.options, Qt.Key.Key_Tab)
    assert area.hasFocus()
    ring, plain = edge() - before, QColor(style.finish().panel)
    assert max(_contrast(QColor(color), plain) for color in ring) >= 3
    top = area.verticalScrollBar()
    top.setValue(top.maximum())
    qtbot.keyClick(area, Qt.Key.Key_Up)
    assert top.value() < top.maximum()
    qtbot.keyClick(area, Qt.Key.Key_Tab)
    assert edge() == before


def test_the_pages_are_one_choice_to_a_screen_reader(desktop):
    window = desktop(speak=False)
    for group in (window.nav, window.settings.nav):
        group.button(1).click()
        faces = [QAccessible.queryAccessibleInterface(tab) for tab in group.buttons()]
        assert {face.role() for face in faces} == {QAccessible.Role.RadioButton}
        assert [bool(face.state().checked) for face in faces[:3]] == [False, True, False]


def _nameless(window):
    """What takes the focus on this page, but tells a screen reader nothing about itself."""
    found = []
    for widget in window.findChildren(QWidget):
        takes = widget.focusPolicy() & Qt.FocusPolicy.TabFocus and not widget.focusProxy()
        if not takes or not widget.isVisible():
            continue
        shown = {
            getattr(widget, read)()
            for read in ("placeholderText", "currentText", "toPlainText")
            if hasattr(widget, read)
        }
        prompt = isinstance(widget, QLineEdit) and widget.accessibleName()
        name = _name(widget)
        if not name.strip() or (name in shown and not prompt):
            found.append(f"{type(widget).__name__} showing {shown or widget.toolTip()!r}")
    return found


def test_everything_that_takes_the_focus_has_a_name(desktop, speaker, account, qtbot):
    window = desktop(voice_id="a", voice_name="Ada")
    nameless = {}

    def check(where):
        qtbot.wait(5)
        if found := _nameless(window):
            nameless[where] = found

    check("empty History")
    say(window, qtbot, "One")
    window.editor.setPlainText("Next")
    check("History")
    window.show_side(VOICES)
    qtbot.waitUntil(lambda: bool(window.voices.voices))
    check("Voices")
    window.voices.change_key()
    check("Connect")
    window._save({"provider": "sixtydb"})
    check("60dB")
    for recognizer in ("whisper", "hex", "elevenlabs"):
        window._save({"recognizer": recognizer})
        for section, name in enumerate(SECTIONS):
            window.preferences(section)
            check(f"{name}, {recognizer}")
    window._save({"provider": "elevenlabs"})
    window.preferences(VOICE)
    check("Voice, ElevenLabs")
    assert not nameless


def test_scrolling_a_page_of_settings_changes_nothing_on_it(desktop, qtbot):
    window = desktop(speak=False)
    checked = 0
    for section in range(len(SECTIONS)):
        window.preferences(section)
        page = window.settings.pages.currentWidget()
        for control in [*page.findChildren(QComboBox), *page.findChildren(QSlider)]:
            if not control.isVisible():
                continue
            read = control.currentIndex if isinstance(control, QComboBox) else control.value
            for turn in (-120, 120):
                before, spot = read(), QPointF(5, 5)
                event = QWheelEvent(
                    spot,
                    control.mapToGlobal(spot),
                    QPoint(),
                    QPoint(0, turn),
                    Qt.MouseButton.NoButton,
                    Qt.KeyboardModifier.NoModifier,
                    Qt.ScrollPhase.NoScrollPhase,
                    False,
                )
                event.accept()
                control.wheelEvent(event)
                assert read() == before
                assert not event.isAccepted()  # So the page scrolls instead.
                checked += 1
    assert checked > 10


# How it is drawn


def _luminance(color):
    parts = (color.redF(), color.greenF(), color.blueF())
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(a, b):
    high, low = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def _drawn(window, widget, inner, outer):
    """The contrast on screen between two points, given from the widget's top left corner.

    At 125 % a point is on two pixels, and the clearest one counts."""
    shot = window.grab().toImage()
    ratio, corner = shot.devicePixelRatio(), widget.mapTo(window, QPoint())

    def pixels(at):
        x, y = (corner + QPoint(*at)).toTuple()
        columns = range(int(x * ratio), math.ceil((x + 1) * ratio))
        return [shot.pixelColor(column, round((y + 0.5) * ratio - 0.5)) for column in columns]

    return max(_contrast(a, pixels(outer)[0]) for a in pixels(inner))


@pytest.mark.skipif("QT_SCALE_FACTOR" in os.environ, reason="This is the other scale")
def test_outlines_can_be_seen_at_125_percent():
    """Qt only reads the scale when it starts."""
    result = subprocess.run(
        [
            *(sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"),
            f"{__file__}::test_outlines_can_be_seen_as_drawn",
        ],
        check=False,
        capture_output=True,
        text=True,
        env=os.environ | {"QT_SCALE_FACTOR": "1.25"},
        cwd=Path(__file__).resolve().parents[1],
        timeout=60,
    )
    assert result.returncode == 0 and "2 passed" in result.stdout, result.stdout[-2000:]


def test_outlines_can_be_seen_as_drawn(look, desktop, qtbot):
    window = desktop(vocabulary=[f"Word {n}" for n in range(30)])
    window.resize(980, 600)
    window.show_side(HISTORY)
    qtbot.wait(20)
    checked = set()
    assert _drawn(window, window.composer, (0, 20), (-4, 20)) >= 3
    for section in (VOICE, SHORTCUT, RECOGNITION, TEXT):
        window.preferences(section)
        qtbot.wait(20)
        page = window.settings.pages.currentWidget()
        for widget in page.widget().findChildren(QWidget):
            middle = widget.height() // 2
            if not widget.isVisible():
                continue
            spots = None
            if isinstance(widget, (QComboBox, QPlainTextEdit, QKeySequenceEdit)) or (
                isinstance(widget, QLineEdit)
                and not isinstance(widget.parent(), QKeySequenceEdit)
                and widget.isEnabled()
            ):
                spots = (0, middle), (-4, middle)
            elif isinstance(widget, QSlider):
                widget.setValue(widget.minimum())
                spots = (widget.width() - 20, middle), (widget.width() - 20, middle - 8)
            elif isinstance(widget, Switch):
                widget.setChecked(False)
                spots = (widget.width() - 41, middle), (widget.width() - 45, middle)
            if spots:
                page.ensureWidgetVisible(widget)
                contrast = _drawn(window, widget, *spots)
                assert contrast >= 3, (type(widget).__name__, round(contrast, 2))
                checked.add(type(widget).__name__)
    assert checked >= {"Picker", "QLineEdit", "QPlainTextEdit", "QKeySequenceEdit", "Switch"}
    assert "QSlider" in checked
    window.preferences(RECOGNITION)
    qtbot.wait(20)
    page = window.settings.pages.currentWidget()
    for area in (page, window.settings.vocabulary):
        page.ensureWidgetVisible(window.settings.vocabulary)
        bar = area.verticalScrollBar()
        assert bar.isVisible()
        bar.setValue(bar.minimum())
        assert _drawn(window, bar, (4, 12), (4, bar.height() - 4)) >= 3


@pytest.mark.parametrize("words", ["Hold to talk", "Start talking"])
def test_the_shortcut_is_on_the_talk_key(desktop, words, qtbot):
    window = desktop(speak=False)
    key = window.record

    def drawn(keys):
        key.show_state(words, keys=keys)
        shown = key.grab().toImage()
        key.show_state(words)
        return shown != key.grab().toImage()

    for keys in ("⇧⌘Space", "F2", "Ctrl+Shift+Space"):  # The last one is the default.
        assert drawn(keys)
        key.show_state(words, keys=keys)
        assert not key.toolTip() and key.accessibleDescription() == f"Shortcut: {keys}"
    long = "Ctrl+Shift+Alt+Meta+Backspace"
    assert not drawn(long)
    key.show_state(words, keys=long)
    assert key.toolTip() == key.accessibleDescription() == f"Shortcut: {long}"
    key.show_state(words)
    assert not key.toolTip() and not key.accessibleDescription()


@pytest.mark.parametrize("speak", [True, False])
def test_the_hint_says_how_to_finish(desktop, monkeypatch, speak):
    monkeypatch.setenv("ELEVENLABS_API_KEY", KEY)
    window = desktop(speak=speak, voice_id="a", voice_name="Ada")
    assert window.status.text().startswith("Let go when you're done")
    window._save({"activation": "toggle"})
    assert window.record.text() == "Start talking"
    assert window.status.text().startswith("Press again when you're done")


@pytest.mark.parametrize("scribe", ["refused", "fixed"])
def test_a_refused_key_is_replaced_where_its_field_is(desktop, monkeypatch, qtbot, scribe):
    """ElevenLabs only recognizes speech here, so the Voices page is about 60dB."""

    def refuse(_):
        raise eleven.RejectedKeyError

    monkeypatch.setattr(eleven, "list_voices", refuse)
    if scribe == "fixed":
        monkeypatch.setenv("ELEVENLABS_API_KEY", KEY)
    window = desktop(recognizer="elevenlabs", voice_id="a", voice_name="Ada")
    window._commit(
        window.cfg, {"sixtydb": KEY} | ({"elevenlabs": KEY} if scribe == "refused" else {})
    )
    window.show_side(VOICES)
    qtbot.waitUntil(lambda: window.voices.refused)
    window._save({"provider": "sixtydb"})
    window.show_side(HISTORY)
    qtbot.mouseClick(window.record, MOUSE)
    field = window.settings.secret["elevenlabs"]
    assert window.stack.currentIndex() == SETTINGS and field.isVisible()
    assert window.focusWidget() is field or scribe == "fixed"


# The sound menu


@pytest.fixture
def popups(monkeypatch):
    spots = []
    monkeypatch.setattr("s4ts.window.Menu.popup", lambda _, spot: spots.append(spot))
    return spots


def test_the_sound_menu_opens_on_the_display_of_its_button(desktop, popups, monkeypatch, qtbot):
    window = desktop(speak=False)
    monkeypatch.setattr(audio, "devices", lambda kind: [(str(n), f"{kind} {n}") for n in range(20)])
    top = window.sound.mapToGlobal(QPoint()).y() - 100  # Another display is above that.
    screen = SimpleNamespace(availableGeometry=lambda: QRect(0, top, 1280, 672))
    monkeypatch.setattr(window.sound, "screen", lambda: screen)
    qtbot.mouseClick(window.sound, MOUSE)
    qtbot.waitUntil(lambda: bool(popups))
    assert popups[0].y() == top


@pytest.mark.parametrize("how", ["hidden", "minimized", "stays"])
def test_the_sound_menu_only_opens_for_someone_who_waits(desktop, popups, held, qtbot, how):
    window = desktop(speak=False)
    gate = held(audio, "devices", [("x", "Desk")])
    qtbot.mouseClick(window.sound, MOUSE)
    if how == "hidden":
        window.hide()
    elif how == "minimized":
        window.showMinimized()
        qtbot.wait(20)
    window.show_window()
    gate.set()
    qtbot.waitUntil(window.sound.isEnabled)
    assert len(popups) == (how == "stays")


def test_white_stays_clear_on_the_red_key_under_the_pointer(look, qapp, qtbot, monkeypatch):
    style.setup(qapp)
    key = TalkKey()
    qtbot.addWidget(key)
    key.resize(304, 62)
    monkeypatch.setattr(key, "underMouse", lambda: True)
    key.show()
    key.show_state("", live=True)
    shot = key.grab().toImage()
    ratio = shot.devicePixelRatio()
    for y in range(16, 50):
        red = shot.pixelColor(round(150 * ratio), round(y * ratio))
        assert _contrast(QColor("white"), red) >= 4.5


def test_the_talk_key_stays_put_whatever_the_voice_is(desktop, monkeypatch, qtbot):
    window = desktop()
    qtbot.wait(20)
    place = window.record.geometry()
    window._commit(window.cfg, {"elevenlabs": KEY})
    long = "Donaudampfschifffahrtsgesellschaftskapitän " * 4
    for name, about in (("Bo", ""), ("Bo", "British male, calm"), (long, long)):
        window.voices.voices = [Voice("b", name, about)]
        window._save({"voice_id": "b", "voice_name": name})
        window._describe()
        qtbot.wait(20)
        assert window.record.geometry() == place
    for part in (window.voice, window.about):
        assert part.text().endswith("…")
        assert part.fontMetrics().horizontalAdvance(part.text()) <= part.width()
    assert window.voice.toolTip() == long
    assert window.editor.placeholderText() == "Type something to say"


def test_a_small_plate_is_not_covered_in_sand(qapp):
    sand = plate.Sand(7000)
    image = sand.image(100, 1, QColor("white"))
    shown = sum(image.pixelColor(x, y).alpha() > 0 for x in range(100) for y in range(100))
    assert 0.1 < shown / 100**2 < 0.3


def test_sand_stays_loose_until_there_is_a_voice(qapp, qtbot):
    def lines(widget, wave):
        height = np.abs(plate._waves(wave, plate.GRID)[0])
        x, y = (widget._sand.at * plate.GRID).astype(int)
        return height[y, x].mean()

    widget = Plate(grains=3000)
    qtbot.addWidget(widget)
    shape = figure("Sarah")
    widget.show_voice(LOOSE)
    widget.show()
    loose = lines(widget, shape.wave)
    widget.show_voice(shape)
    qtbot.waitUntil(lambda: not widget.moving, timeout=5000)
    assert lines(widget, shape.wave) < loose / 3
    widget.hide()
    widget.show_voice(LOOSE)
    widget.show()
    assert lines(widget, shape.wave) > loose * 0.9
    assert LOOSE != RULED


@pytest.mark.skipif(not hasattr(Qt, "MotionPreference"), reason="Needs Qt 6.12")
def test_the_plate_rests_when_the_system_asks_for_less_motion(qapp, qtbot, monkeypatch):
    asked = [Qt.MotionPreference.NoPreference]
    hints = SimpleNamespace(
        accessibility=lambda: SimpleNamespace(motionPreference=lambda: asked[0])
    )
    monkeypatch.setattr(style, "QApplication", SimpleNamespace(styleHints=lambda: hints))
    widget = Plate(grains=300)
    qtbot.addWidget(widget)
    widget.show_voice(figure("Sarah"))
    widget.show()
    widget.show_mode("seek")

    before = widget._sand.at.copy()
    qtbot.waitUntil(lambda: widget._frame > 3)
    assert not np.array_equal(before, widget._sand.at)
    asked[0] = Qt.MotionPreference.ReducedMotion
    qtbot.waitUntil(lambda: not widget.moving)  # It settles into the figure at once.
    for mode in ("record", "play"):
        widget.show_mode(mode)
        qtbot.waitUntil(lambda: widget._rested)
        before, frame = widget._sand.at.copy(), widget._frame
        qtbot.waitUntil(lambda frame=frame: widget._frame > frame + 3)
        assert np.array_equal(before, widget._sand.at)
    widget.show_mode("idle")
    qtbot.waitUntil(lambda: not widget.moving)


@pytest.mark.parametrize("platform", ["darwin", "win32", "linux"])
def test_the_menu_bar_icon_suits_its_bar(qapp, monkeypatch, platform):
    monkeypatch.setattr(style.sys, "platform", platform)
    tile = QIcon(QPixmap(32, 32))
    icon = style.tray_icon(tile)
    if platform != "darwin":
        assert icon is tile
        return
    assert icon.isMask()  # macOS then draws it dark or light, to suit the bar.
    shot = icon.pixmap(18, 18).toImage()
    seen = [shot.pixelColor(x, y) for x in range(shot.width()) for y in range(shot.height())]
    assert {color.name() for color in seen if color.alpha()} == {"#000000"}
    assert 0.2 < np.mean([color.alphaF() for color in seen]) < 0.6


def test_nothing_is_freed_while_qt_restyles_the_widgets(qapp, monkeypatch):
    """Python deleting an old window at that moment crashes Qt."""
    collecting = []

    class App:
        def __getattr__(self, name):
            return getattr(qapp, name)

        def setPalette(self, _):
            collecting.append(style.gc.isenabled())

        def setStyleSheet(self, _):
            collecting.append(style.gc.isenabled())
            raise RuntimeError

    assert style.gc.isenabled()
    with pytest.raises(RuntimeError):
        style._dress(App())
    assert collecting == [False, False]
    assert style.gc.isenabled()
