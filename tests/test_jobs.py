"""One line from start to end: its words, its audio and its place in History."""

import json
import os
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
from helpers import CABLE, KEY, MOUSE, MP3, WAV, said, say
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox

from s4ts import audio, controller, eleven, engine, history, local
from s4ts.engine import Engine
from s4ts.plate import RULED, figure
from s4ts.preferences import CALLS, RECOGNITION
from s4ts.window import HISTORY, SETTINGS, UNFINISHED, VOICES


def finish(window, qtbot):
    qtbot.waitUntil(lambda: not window.session.busy)


def reach(window, qtbot, action):
    qtbot.waitUntil(lambda: window.session.action == action)


def saved(root, *texts, ago=60, voice="Sarah"):
    now = int(time.time())
    entries = [
        {"at": now - ago * n, "text": text, "original": text, "spoken": text, "voice": voice}
        for n, text in enumerate(reversed(texts), 1)
    ]
    (root / "history.json").write_text(json.dumps({"entries": entries}), "utf-8")


@pytest.fixture
def answer(monkeypatch, qtbot):
    """Answer the next questions with a button, or with Enter. Return those that were asked."""

    def prepare(name=None):
        asked = []

        def respond(box):
            asked.append(box.text())
            box.show()
            if name:
                next(b for b in box.buttons() if b.text().replace("&", "") == name).click()
            else:
                qtbot.keyClick(box, Qt.Key.Key_Return)
            return 0

        monkeypatch.setattr(QMessageBox, "exec", respond)
        return asked

    return prepare


@pytest.fixture
def broken(monkeypatch):
    return lambda: monkeypatch.setattr(
        httpx.HTTPTransport, "handle_request", lambda *_: httpx.Response(500)
    )


# Audio


def test_a_failed_line_has_no_audio(desktop, speaker, broken, qtbot):
    window = desktop()
    say(window, qtbot, "One")
    broken()
    say(window, qtbot, "Two")
    assert said(window) == ["One", "Two"]
    assert [bool(line.clip) for line in window.history.lines] == [True, False]
    assert not window.history.lines[1].save.isEnabled()
    speaker.clear()
    window.tray_replay.trigger()
    finish(window, qtbot)
    assert speaker == [("play", "One", "")]


def test_cancelled_audio_stays_private(desktop, speaker, broken, held, qtbot):
    window = desktop()
    held(audio, "play")
    window.editor.setPlainText("Private")
    qtbot.mouseClick(window.speak, MOUSE)
    reach(window, qtbot, "play")
    qtbot.mouseClick(window.cancel, MOUSE)
    assert said(window) == []
    assert window.session.audio is None
    assert not window.tray_replay.isEnabled()
    broken()
    say(window, qtbot, "Public")
    assert window.history.lines[0].clip is None
    assert not window.tray_replay.isEnabled()


def test_text_that_is_too_long_leaves_other_lines_alone(desktop, speaker, qtbot):
    window = desktop()
    say(window, qtbot, "One")
    say(window, qtbot, "x" * 5001)
    assert "5000" in window.status.text()
    assert said(window) == ["One"]
    assert window.history.lines[0].clip == MP3 + b"One"
    assert len(window.editor.toPlainText()) == 5001


def test_audio_is_limited_by_its_size_oldest_first(desktop, speaker, monkeypatch, qtbot):
    monkeypatch.setattr(history, "MAX_AUDIO", 2 * len(MP3) + 10)
    window = desktop()
    for text in ("One", "Two", "Three"):
        say(window, qtbot, text)
    assert [bool(line.clip) for line in window.history.lines] == [False, True, True]
    for text in ("4", "5"):
        say(window, qtbot, text)
    assert [bool(line.clip) for line in window.history.lines] == [False, False, False, True, True]


def test_many_short_lines_all_keep_their_audio(desktop, speaker, qtbot):
    window = desktop()
    for n in range(50):
        window.session.send("speak", text=str(n))
        finish(window, qtbot)
    assert all(line.clip for line in window.history.lines)


def test_new_audio_looks_different_and_names_who_would_speak(desktop, speaker, qtbot, tmp_path):
    saved(tmp_path, "Earlier", voice="Rachel")
    window = desktop(history_days=7, voice_id="b", voice_name="Bill - Wise")
    say(window, qtbot, "Now")
    paid, free = (line.listen for line in window.history.lines)
    assert paid.toolTip() == "Say again as Bill. Uses voice credits."
    assert free.toolTip() == "Play again"
    icons = [button.icon().pixmap(18, 18).toImage() for button in (paid, free)]
    assert icons[0] != icons[1]
    window._choose_voice("e", "Emma")
    assert paid.toolTip() == paid.accessibleName() == "Say again as Emma. Uses voice credits."
    window._save({"provider": "sixtydb", "sixtydb_voice_id": "x"})
    assert paid.toolTip() == "Say again. Uses voice credits."  # No key for it yet.


def test_the_tray_plays_the_newest_audio_that_is_left(desktop, speaker, qtbot):
    window = desktop()
    for text in ("Old", "New"):
        say(window, qtbot, text)
    qtbot.mouseClick(window.history.lines[0].listen, MOUSE)
    finish(window, qtbot)
    window.history.lines[0].remove.trigger()
    assert window.tray_replay.isEnabled()
    speaker.clear()
    window.tray_replay.trigger()
    finish(window, qtbot)
    assert speaker == [("play", "New", "")]
    window.history.lines[0].remove.trigger()
    assert not window.tray_replay.isEnabled()
    assert not window.history.clips


def test_a_replay_shows_the_voice_that_is_heard(desktop, speaker, held, qtbot):
    window = desktop(voice_id="r", voice_name="Rachel - Calm")
    say(window, qtbot, "Hello")
    window._choose_voice("e", "Emma")
    say(window, qtbot, "Hello")
    gate = held(audio, "play")
    window._overlay_active = True
    qtbot.mouseClick(window.history.lines[0].listen, MOUSE)
    reach(window, qtbot, "play")
    assert window.stage.text() == "Rachel is speaking"
    assert window.voice.text() == "Rachel"
    for plate in (window.plate, window.overlay.plate):
        assert plate.shape == figure("Rachel - Calm")
    gate.set()
    finish(window, qtbot)
    assert window.voice.text() == "Emma"
    for plate in (window.plate, window.overlay.plate):
        assert plate.shape == figure("Emma")


def test_audio_is_saved_under_a_plain_name(desktop, speaker, monkeypatch, qtbot, tmp_path, answer):
    window = desktop()
    say(window, qtbot, "Hello")
    save = window.history.lines[0].save
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(tmp_path / "take"), ""))
    save.trigger()
    file = tmp_path / "take.mp3"
    assert file.read_bytes() == MP3 + b"Hello"
    # The dialog didn't know that this file exists.
    file.write_bytes(b"Mine")
    asked = answer()
    save.trigger()
    assert "take.mp3" in asked[0]
    assert file.read_bytes() == b"Mine"
    answer("Replace")
    save.trigger()
    assert file.read_bytes() == MP3 + b"Hello"


# Typing


def test_what_you_type_meanwhile_is_kept(desktop, speaker, held, qtbot):
    window = desktop()
    gate = held(audio, "play")
    window.editor.setPlainText("First")
    qtbot.mouseClick(window.speak, MOUSE)
    reach(window, qtbot, "play")
    window.editor.selectAll()
    qtbot.keyClicks(window.editor, "My next line")
    gate.set()
    finish(window, qtbot)
    assert window.editor.toPlainText() == "My next line"


def test_text_that_was_said_leaves_the_box_but_can_come_back(desktop, speaker, qtbot):
    window = desktop()
    say(window, qtbot, "Said")
    assert window.editor.toPlainText() == ""
    window.editor.undo()
    assert window.editor.toPlainText() == "Said"


@pytest.mark.parametrize("draft", ["An unrelated draft", "Earlier"])
def test_saying_an_old_line_keeps_the_draft(desktop, speaker, qtbot, tmp_path, draft):
    saved(tmp_path, "Earlier")
    window = desktop(history_days=7)
    window.editor.setPlainText(draft)
    qtbot.mouseClick(window.history.lines[0].listen, MOUSE)
    finish(window, qtbot)
    assert ("say", "Earlier") in speaker
    assert window.editor.toPlainText() == draft


def test_editing_an_old_line_can_be_undone(desktop, speaker, qtbot, tmp_path):
    saved(tmp_path, "Earlier")
    window = desktop(history_days=7)
    window.history.lines[0].edit.trigger()
    assert window.editor.toPlainText() == "Earlier"
    assert "replaced" not in window.status.text()
    window.editor.setPlainText("A long draft")
    window.history.lines[0].edit.trigger()
    assert window.editor.toPlainText() == "Earlier"
    keys = QKeySequence(QKeySequence.StandardKey.Undo)
    assert keys.toString(QKeySequence.SequenceFormat.NativeText) in window.status.text()
    window.editor.undo()
    assert window.editor.toPlainText() == "A long draft"


def test_no_scroll_bar_lies_over_the_text(desktop, speaker, qtbot):
    window = desktop()
    words = "So I was thinking we could push the left side first and wait for them " * 4
    window.editor.setPlainText(words[:150])
    window._use_text(words)
    assert not window.editor.horizontalScrollBar().isVisible()
    assert window.editor.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff


# Recognition that fails


@pytest.fixture
def deaf(monkeypatch):
    """Recognition fails until the test gives it words. Return what it was asked to hear."""
    heard, words = [], []

    def transcribe(sound, *, model, **_):
        heard.append((sound, model))
        if not words:
            raise RuntimeError("The connection failed.")
        return words[0]

    monkeypatch.setattr(local, "transcribe_whisper", transcribe)
    return heard, words


@pytest.mark.parametrize("source", ["microphone", "file"])
def test_a_recording_can_be_tried_again_with_other_settings(
    desktop, microphone, deaf, qtbot, clip, source
):
    heard, words = deaf
    window = desktop(speak=False, whisper_model="base")
    if source == "file":
        window.session.send("file", path=clip)
    else:
        qtbot.mouseClick(window.record, MOUSE)
    finish(window, qtbot)
    clip.unlink()
    assert window.status.text() == "The connection failed."
    assert window.again.isVisible()
    window._save({"whisper_model": "small"})
    assert "wasn't recognized" in window.status.text()
    words.append("Kept")
    qtbot.mouseClick(window.again, MOUSE)
    finish(window, qtbot)
    assert heard == [(WAV, "base"), (WAV, "small")]
    assert said(window) == ["Kept"]
    assert not window.again.isVisible() and window.session.unheard is None
    assert not list(window.store.root.glob("*.wav"))


def test_a_recording_is_kept_until_it_is_replaced(
    desktop, microphone, deaf, held, monkeypatch, qtbot
):
    window = desktop(speak=False)
    qtbot.mouseClick(window.record, MOUSE)
    finish(window, qtbot)
    held(local, "transcribe_whisper")
    qtbot.mouseClick(window.again, MOUSE)
    reach(window, qtbot, "transcribe")
    window._escape()
    assert window.again.isVisible()  # Trying again was cancelled, not the recording.
    qtbot.mouseClick(window.record, MOUSE)
    reach(window, qtbot, "transcribe")
    window._escape()  # As if it had never been made, so the one before is back.
    assert window.again.isVisible() and "earlier" in window.again.text()
    monkeypatch.setattr(local, "transcribe_whisper", lambda *_, **__: "Words")
    qtbot.mouseClick(window.record, MOUSE)
    finish(window, qtbot)
    assert not window.again.isVisible() and window.session.unheard is None


def test_a_quick_tap_does_not_lose_the_recording(desktop, microphone, deaf, monkeypatch, qtbot):
    words = deaf[1]
    window = desktop(speak=False)
    qtbot.mouseClick(window.record, MOUSE)
    finish(window, qtbot)
    assert window.again.text() == "Try again"

    def stop(_):
        raise RuntimeError("The recording is too short.")

    with monkeypatch.context() as patch:
        patch.setattr(audio.Recorder, "stop", stop)
        window._press_shortcut()
        window.session.send("release", origin="shortcut")
        finish(window, qtbot)
    assert window.status.text() == "The recording is too short."
    assert "earlier" in window.again.text()  # "Try again" alone would mean the tap.
    assert window.overlay.title.text() == "Something went wrong. Open S4TS"
    words.append("Kept")
    qtbot.mouseClick(window.again, MOUSE)
    finish(window, qtbot)
    assert said(window) == ["Kept"] and not window.again.isVisible()


@pytest.mark.parametrize("when", ["reading", "recognizing"])
def test_a_cancelled_file_does_not_lose_the_recording(
    desktop, microphone, deaf, held, clip, monkeypatch, qtbot, when
):
    window = desktop(speak=False)
    session = window.session
    qtbot.mouseClick(window.record, MOUSE)
    finish(window, qtbot)
    if when == "reading":
        gate = held(controller, "read_audio", b"file")
    else:
        monkeypatch.setattr(controller, "read_audio", lambda _: b"file")
        gate = held(local, "transcribe_whisper")
    session.send("file", path=clip)
    if when == "recognizing":
        qtbot.waitUntil(lambda: session.unheard != WAV)
    window._escape()
    gate.set()
    assert not session.busy and session.unheard == WAV and session.older


def test_typing_a_line_gives_up_the_recording(desktop, microphone, speaker, deaf, qtbot):
    window = desktop(voice_id="c", voice_name="Cy")
    qtbot.mouseClick(window.record, MOUSE)
    finish(window, qtbot)
    assert window.again.isVisible()
    say(window, qtbot, "Typed")
    assert not window.again.isVisible() and window.session.unheard is None


def test_a_file_that_cannot_be_read_is_not_offered_again(desktop, qtbot, tmp_path):
    window = desktop(speak=False)
    window.session.send("file", path=tmp_path / "missing.wav")
    finish(window, qtbot)
    assert window.status.objectName() == "warn"
    assert not window.again.isVisible()


def test_words_that_were_not_used_stay_in_history(desktop, microphone, monkeypatch, held, qtbot):
    monkeypatch.setattr(local, "transcribe_whisper", lambda *a, **k: "Um")
    window = desktop(speak=False, replacements=[{"phrase": "Um", "replacement": ""}])
    qtbot.mouseClick(window.record, MOUSE)
    finish(window, qtbot)
    window.history.unused[0]["at"] -= 5  # The next line isn't said within the same second.
    gate = held(local, "transcribe_whisper", "Next")
    for cancel in (True, False):
        qtbot.mouseClick(window.record, MOUSE)
        reach(window, qtbot, "transcribe")
        line = window.history.lines[0]
        assert (line.text.text(), line.meta.text()) == ("Um", "Not used")
        if cancel:
            window._escape()
            assert said(window) == ["Um"]
    gate.set()
    finish(window, qtbot)
    assert said(window) == ["Um", "Next"]
    window.history.query.setText("um")
    assert said(window) == ["Um"]
    window.history.query.clear()
    window.history.lines[0].remove.trigger()
    assert said(window) == ["Next"]


def test_the_first_download_is_explained(desktop, microphone, monkeypatch, held, qtbot):
    asked = []
    monkeypatch.setattr(local, "whisper_downloaded", lambda model: asked.append(model))
    held(local, "transcribe_whisper", "x")
    window = desktop(speak=False, whisper_model="small")
    window.hotkeys.pressed.emit()
    window.hotkeys.released.emit()
    reach(window, qtbot, "transcribe")
    assert asked[-1] == "small"
    assert "download" in window.wait.text()
    assert window.overlay.hint.text() == window.wait.text()


def test_a_slow_line_is_not_called_a_download(desktop, microphone, held, qtbot):
    held(local, "transcribe_whisper", "x")
    window = desktop(speak=False)
    window.slow.setInterval(10)
    qtbot.mouseClick(window.record, MOUSE)
    qtbot.waitUntil(lambda: bool(window.wait.text()))
    assert "Still working" in window.wait.text()


# Pressing while a line is in progress


@pytest.mark.parametrize("how", ["key", "shortcut", "enter"])
def test_a_press_that_comes_too_early_is_answered(desktop, speaker, held, qtbot, how):
    window = desktop()
    words = window.record.text(), window.record.keys
    gate = held(audio, "play")
    window.editor.setPlainText("Kept")
    qtbot.mouseClick(window.speak, MOUSE)
    reach(window, qtbot, "play")
    assert (window.record.text(), window.record.keys) == words and window.record.quiet
    assert not window.wait.text()
    if how == "key":
        qtbot.mouseClick(window.record, MOUSE)
    elif how == "enter":
        qtbot.keyClick(window.editor, Qt.Key.Key_Return)
    else:
        window.hotkeys.pressed.emit()
        window.hotkeys.released.emit()
    assert window.wait.text() == UNFINISHED
    assert window.overlay.isVisible() == (how == "shortcut")
    if how == "shortcut":
        assert window.overlay.hint.text() == UNFINISHED
    gate.set()
    finish(window, qtbot)
    assert said(window) == ["Kept"]
    assert not window.record.quiet


def test_a_hold_during_the_end_of_a_tap_is_answered(desktop, monkeypatch, held, qtbot):
    closing = threading.Event()

    class Slow:
        level = 0

        def start(self, _):
            pass

        def stop(self):
            closing.wait(5)
            return WAV

        def cancel(self):
            pass

    monkeypatch.setattr(audio, "Recorder", Slow)
    held(local, "transcribe_whisper", "x")
    window = desktop(speak=False)
    for _ in range(2):
        window.hotkeys.pressed.emit()
        window.hotkeys.released.emit()
    closing.set()
    reach(window, qtbot, "transcribe")
    assert window.wait.text() == UNFINISHED


def test_the_stage_and_cancel_stay_in_place(desktop, microphone, speaker, held, qtbot):
    window = desktop()
    gates = [held(local, "transcribe_whisper", "x"), held(audio, "play")]
    places = []

    def look():
        qtbot.wait(20)
        assert window.cancel.isVisible()
        for part in (window.stage, window.cancel):
            places.append((part.mapTo(window, QPoint()).toTuple(), part.height()))

    qtbot.mousePress(window.record, MOUSE)
    qtbot.waitUntil(lambda: window.stage.text() == "Listening")
    look()
    qtbot.mouseRelease(window.record, MOUSE)
    for gate, action in zip(gates, ("transcribe", "play"), strict=True):
        reach(window, qtbot, action)
        look()
        gate.set()
    finish(window, qtbot)
    assert len(set(places)) == 2


def test_a_shortcut_job_shows_over_other_apps(desktop, microphone, held, qtbot):
    gate = held(local, "transcribe_whisper", "Hello")
    window = desktop(speak=False)
    window.hotkeys.pressed.emit()
    qtbot.waitUntil(lambda: window.overlay.title.text() == "Listening")
    assert window.overlay.isVisible()
    window.hotkeys.released.emit()
    reach(window, qtbot, "transcribe")
    assert window.overlay.title.text() == window.stage.text()
    gate.set()
    finish(window, qtbot)
    assert window.overlay.title.text() == "Done"


# Before a job starts


def test_edits_in_settings_apply_to_the_next_line(desktop, microphone, monkeypatch, qtbot):
    asked = []
    monkeypatch.setattr(
        local, "transcribe_whisper", lambda *a, vocabulary, **k: asked.append(vocabulary) or "x"
    )
    window = desktop(speak=False)
    window.preferences(RECOGNITION)
    window.settings.vocabulary.setPlainText("Anomaly")
    assert not window.cfg["vocabulary"]
    qtbot.mouseClick(window.record, MOUSE)
    finish(window, qtbot)
    assert asked == [["Anomaly"]]


@pytest.mark.parametrize("how", ["tray", "shortcut"])
def test_the_tray_and_the_shortcut_lead_to_the_missing_key(desktop, qtbot, how):
    window = desktop()
    window.show_side(HISTORY)
    window.hide()
    if how == "tray":
        window.tray_record.trigger()
    else:
        window.hotkeys.pressed.emit()
    assert window.isVisible() and not window.session.busy
    assert window.stack.currentIndex() == VOICES


def test_the_shortcut_waits_behind_an_open_question(desktop, microphone, qtbot):
    window = desktop(speak=False)
    asked = QDialog(window)
    asked.setModal(True)
    asked.show()
    window.hotkeys.pressed.emit()
    window.tray_record.trigger()
    assert not window.session.busy
    asked.close()


# Closing and quitting


@pytest.fixture
def tray(desktop, monkeypatch):
    """Open windows with a tray icon. Return also what the tray said."""
    told = []

    def open_window(**cfg):
        window = desktop(**cfg)
        monkeypatch.setattr(window.tray, "isVisible", lambda: True)
        monkeypatch.setattr(window.tray, "showMessage", lambda *args: told.append(args))
        monkeypatch.setattr(window.tray, "supportsMessages", lambda: True)
        return window

    return open_window, told


def test_closing_to_the_tray_lets_a_line_finish(tray, speaker, held, qtbot):
    window = tray[0]()
    gate = held(audio, "play")
    window.editor.setPlainText("Hello")
    qtbot.mouseClick(window.speak, MOUSE)
    reach(window, qtbot, "play")
    window.close()
    assert window.isHidden() and window.session.action == "play"
    assert window.overlay.isVisible()
    gate.set()
    finish(window, qtbot)
    assert said(window) == ["Hello"]


@pytest.mark.parametrize("shortcut", [False, True])
def test_a_hidden_window_does_not_keep_listening(tray, microphone, qtbot, shortcut):
    window = tray[0](speak=False)
    if shortcut:
        window.hotkeys.pressed.emit()
    else:
        qtbot.mousePress(window.record, MOUSE)
    qtbot.waitUntil(lambda: window.stage.text() == "Listening")
    window.close()
    assert (window.session.action == "record") == shortcut
    qtbot.waitUntil(lambda: ("cancel" in microphone) != shortcut)


def test_closing_to_the_tray_is_explained_once(tray, qtbot):
    open_window, told = tray
    first = open_window(speak=False)
    first.close()
    title, text, *_ = told[0]
    assert "still running" in title
    assert first.record.keys in text and "Quit S4TS" in text
    first.show_window()
    first.close()
    first.quit()
    assert "tray-explained" not in first.store.read_settings()
    open_window().close()
    assert len(told) == 1


def test_a_message_that_the_system_cannot_show_does_not_count(tray, monkeypatch):
    open_window, told = tray
    window = open_window(speak=False)
    monkeypatch.setattr(window.tray, "supportsMessages", lambda: False)
    window.close()
    assert not told
    monkeypatch.setattr(window.tray, "supportsMessages", lambda: True)
    window.show_window()
    window.close()
    assert len(told) == 1


@pytest.mark.parametrize("step", ["settings", "clipboard"])
def test_closing_finishes_even_if_a_step_fails(desktop, monkeypatch, caplog, step):
    window = desktop(speak=False)

    def fail(*_):
        raise OSError("odd")

    if step == "settings":
        monkeypatch.setattr(window.settings, "leave", fail)
    else:
        monkeypatch.setattr("s4ts.window.restore_clipboard", fail)
    window.close()  # Qt can crash later if an error leaves closeEvent.
    assert "did not close properly" in caplog.text
    assert window.engine.process.processId() == 0 and not window.isVisible()
    caplog.clear()


def test_a_microphone_that_hangs_does_not_keep_the_app_open(desktop, monkeypatch, qtbot):
    window, stuck = desktop(speak=False), threading.Event()

    class Hangs:
        level = 0.0

        def start(self, _):
            stuck.wait(5)

        def cancel(self):
            pass

    monkeypatch.setattr(audio, "Recorder", Hangs)
    qtbot.mousePress(window.record, MOUSE)
    window.quit()
    assert not window.session.ended(0.05)
    stuck.set()
    assert window.session.ended(5)


def test_quitting_does_not_start_the_engine_again(desktop, monkeypatch, qtbot):
    window = desktop(speak=False)
    window.preferences(RECOGNITION)
    window.settings.language.setText("english")
    window.settings.flush()
    monkeypatch.setattr(Engine, "_start", lambda _: pytest.fail("The engine started again."))
    window.close()
    with pytest.raises(RuntimeError):
        window.session.configure(window.cfg)
    assert window.engine.process.processId() == 0


def test_quitting_gives_the_clipboard_back(desktop, monkeypatch):
    log = []
    monkeypatch.setattr("s4ts.window.restore_clipboard", lambda: log.append("restored"))
    window = desktop(speak=False)
    window.quit()
    assert log == ["restored"]


# The list


def scrolled(window, qtbot, place):
    bar = window.history.area.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 500 and bar.value() == bar.maximum())
    qtbot.waitUntil(lambda: not window.history._following.isActive())
    bar.setValue(place)
    return bar


def test_the_list_only_moves_for_a_new_line(desktop, speaker, monkeypatch, qtbot, tmp_path):
    monkeypatch.setattr("s4ts.window.copy_text", lambda _: None)
    saved(tmp_path, *(f"Line {n}" for n in range(30)))
    window = desktop(history_days=30)
    say(window, qtbot, "Fresh")
    bar = scrolled(window, qtbot, 200)
    window.history.lines[4].remove.trigger()
    qtbot.mouseClick(window.history.lines[4].copy, MOUSE)
    qtbot.mouseClick(window.history.lines[-1].listen, MOUSE)
    finish(window, qtbot)
    window.show_side(VOICES)
    window.show_side(HISTORY)
    qtbot.wait(200)
    assert bar.value() == 200
    window.history.query.setText("Line 2")
    qtbot.wait(200)
    assert bar.value() == bar.maximum()
    window.history.query.clear()
    qtbot.wait(200)
    assert bar.value() == 200
    say(window, qtbot, "Newest")
    qtbot.waitUntil(lambda: bar.value() == bar.maximum())
    newest = window.history.lines[-1]
    bottom = newest.mapTo(window.history.area, QPoint(0, newest.height())).y()
    qtbot.waitUntil(lambda: bottom <= window.history.area.height())


def test_the_list_follows_a_line_that_is_only_written_down(
    desktop, monkeypatch, qtbot, tmp_path, clip
):
    monkeypatch.setattr(local, "transcribe_whisper", lambda *a, **k: "Newest")
    saved(tmp_path, *(f"Line {n}" for n in range(30)))
    window = desktop(speak=False, history_days=30)
    bar = scrolled(window, qtbot, 200)
    window.session.send("file", path=clip)
    finish(window, qtbot)
    qtbot.waitUntil(lambda: bar.value() == bar.maximum())
    assert said(window)[-1] == "Newest"


def test_clearing_history_asks_and_enter_keeps_it(desktop, qtbot, tmp_path, answer):
    saved(tmp_path, "Keep me")
    window = desktop(history_days=7)
    window.history.show_unused("Um")
    asked = answer()
    window.history.clear.trigger()
    assert len(asked) == 1
    assert said(window) == ["Keep me", "Um"]
    answer("Clear history")
    window.history.clear.trigger()
    assert said(window) == []
    assert not (tmp_path / "history.json").exists()


@pytest.mark.skipif(os.name == "nt", reason="Windows has no such permissions")
def test_only_the_owner_can_read_saved_history(desktop, speaker, qtbot):
    window = desktop(history_days=7)
    say(window, qtbot, "Secret")
    assert window.history.path.stat().st_mode & 0o777 == 0o600


def test_long_text_is_marked_and_can_be_shown_in_full(desktop):
    window = desktop(speak=False)
    window.history.show_pending("Short", "word " * 200, "", "Copying the text")
    line = window.history.lines[0]
    assert "…" in line.heard.text()
    line.whole.click()
    assert line.heard.text() == f"You said “{'word ' * 200}”"
    assert line.whole.isHidden()


def test_nothing_in_a_line_is_cut_without_a_mark(desktop, qtbot, tmp_path):
    word = "Donaudampfschifffahrt" * 8
    text = f"Hi 😀 {word} there"
    saved(tmp_path, text, voice="Maximilian the Extraordinarily Patient Storyteller of Old " * 3)
    window = desktop(speak=False, history_days=7)
    window.resize(window.minimumSize())
    line = window.history.lines[0]
    qtbot.waitUntil(lambda: "…" in line.text.text())
    assert line.text.text().startswith("Hi 😀 Donau") and line.text.text().endswith("… there")
    clock = history._clock(history._when(line.entry))
    assert line.meta.text().endswith(f"…, {clock}")
    for part in (line.text, line.meta):
        for shown in part.text().split():
            assert part.fontMetrics().horizontalAdvance(shown) <= part.width()
    copied = []
    window.history.copied.connect(copied.append)
    line.copy.click()
    assert text in copied


def test_a_stopped_line_still_shows_its_time(desktop, speaker, broken, qtbot):
    window = desktop()
    broken()
    say(window, qtbot, "Lost")
    line = window.history.lines[0]
    clock = history._clock(history._when(line.entry))
    assert clock in [part.text() for part in line.findChildren(type(line.meta))]


def test_the_empty_page_leads_to_the_calls_guide(desktop, monkeypatch, qtbot):
    monkeypatch.setenv("ELEVENLABS_API_KEY", KEY)
    window = desktop()
    assert window.history.guide.isVisible()
    qtbot.mouseClick(window.history.guide, MOUSE)
    assert window.stack.currentIndex() == SETTINGS
    assert window.settings.pages.currentIndex() == CALLS
    window.show_side(HISTORY)
    window._save({"output_id": CABLE})
    assert not window.history.guide.isVisible()


# Text only


def test_text_only_never_offers_new_audio(desktop, speaker, monkeypatch, qtbot, tmp_path):
    saved(tmp_path, "Earlier")
    window = desktop(history_days=7)
    say(window, qtbot, "Now")
    window.editor.setPlainText("Draft")
    window._save({"speak": False})
    earlier, now = window.history.lines
    assert not window.composer.isVisible()
    qtbot.waitUntil(now.listen.isVisible)  # Qt shows a new line a moment later.
    assert not earlier.listen.isVisible()
    assert not earlier.edit.isVisible() and not now.edit.isVisible()
    qtbot.mouseClick(now.listen, MOUSE)
    finish(window, qtbot)
    assert speaker[-1] == ("play", "Now", "")
    assert window.plate.shape == RULED and window.voice.text() == "Text only"
    opened = []
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: opened.append(1) or ("", ""))
    qtbot.mouseClick(window.use_file, MOUSE)
    assert opened
    window._save({"speak": True})
    assert window.composer.isVisible() and not window.use_file.isVisible()
    assert window.editor.toPlainText() == "Draft"
    assert earlier.listen.isVisible()


def test_history_that_cannot_be_saved_is_said(desktop, speaker, monkeypatch, qtbot, tmp_path):
    copied = []
    monkeypatch.setattr("s4ts.shortcuts.copy_text", copied.append)
    window = desktop(history_days=7, delivery="none")
    say(window, qtbot, "One")
    assert window.status.objectName() == "hint"

    def full(_):
        raise OSError("No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(type(window.history), "_save", full)
        for delivery in ("none", "copy"):
            window._save({"delivery": delivery})
            say(window, qtbot, "Two")
            assert "History can't be saved" in window.status.text()
            assert window.status.objectName() == "warn"
    say(window, qtbot, "Three")
    assert "History" not in window.status.text()
    assert said(window) == ["One", "Two", "Two", "Three"]


def test_a_deletion_that_cannot_be_saved_is_said(desktop, speaker, monkeypatch, qtbot):
    window = desktop(history_days=7)
    say(window, qtbot, "One")

    def full(_):
        raise OSError("No space left on device")

    monkeypatch.setattr(type(window.history), "_save", full)
    window.history.clips.clear()
    window.history.lines[0].remove.trigger()
    assert not said(window) and "History can't be saved" in window.status.text()


def test_the_way_to_calls_goes_with_a_deleted_line(desktop, speaker, qtbot):
    window = desktop(voice_id="c", voice_name="Cy")
    say(window, qtbot, "One")
    assert window.fix.isVisible()
    window.history.lines[0].remove.trigger()
    assert not window.fix.isVisible() and "Let go when you're done" in window.status.text()


def test_the_way_to_calls_goes_with_the_last_line(desktop, speaker, monkeypatch, qtbot):
    window = desktop(history_days=1, voice_id="c", voice_name="Cy")
    say(window, qtbot, "One")
    assert window.fix.isVisible()
    monkeypatch.setattr(window.history, "refresh", lambda: window.history.entries.clear())
    window.expiry.timeout.emit()
    assert not window.fix.isVisible() and "Let go when you're done" in window.status.text()


def test_a_restarted_engine_keeps_the_audio(desktop, speaker, qtbot):
    window = desktop()
    say(window, qtbot, "Paid")
    window.engine.process.kill()
    window.engine.process.waitForFinished(1000)
    window._save({"volume": 0.4})
    assert window.engine.process.processId() and said(window) == ["Paid"]
    for replay in (window.history.lines[0].listen.click, window.tray_replay.trigger):
        speaker.clear()
        replay()
        finish(window, qtbot)
        assert speaker == [("play", "Paid", "")]


def test_the_same_words_within_a_second_stay_apart(desktop, speaker, monkeypatch, qtbot):
    clock = SimpleNamespace(time=lambda: 1_893_000_000, monotonic=time.monotonic, sleep=time.sleep)
    monkeypatch.setattr(engine, "time", clock)
    sounds = iter([b"Ada's", b"Bill's"])
    monkeypatch.setattr(eleven, "synthesize", lambda *a, **k: MP3 + next(sounds))
    window = desktop(voice_id="a", voice_name="Ada")
    say(window, qtbot, "Hi")
    window._choose_voice("b", "Bill")
    say(window, qtbot, "Hi")
    lines = window.history.lines
    assert [line.entry["voice"] for line in lines] == ["Ada", "Bill"]
    assert [line.clip for line in lines] == [MP3 + b"Ada's", MP3 + b"Bill's"]
    speaker.clear()
    lines[0].listen.click()
    finish(window, qtbot)
    assert speaker == [("play", "Ada's", "")]
    window.history.lines[1].remove.trigger()
    assert [line.entry["voice"] for line in window.history.lines] == ["Ada"]
    assert window.history.latest() == (MP3 + b"Ada's", "Ada")


def test_lines_of_two_sessions_never_share_a_sound(desktop, speaker, qtbot, tmp_path):
    first = desktop(history_days=7)
    say(first, qtbot, "Hi")
    first.close()
    kept = json.loads((tmp_path / "history.json").read_text("utf-8"))["entries"]
    assert kept[0]["id"] == 1
    (tmp_path / "settings.json").unlink()
    second = desktop()  # Its own lines are numbered from one again.
    say(second, qtbot, "Hi")
    second._save({"history_days": 7})
    lines = second.history.lines
    assert len({line.entry["id"] for line in lines}) == 2
    assert [bool(line.clip) for line in lines] == [False, True]
