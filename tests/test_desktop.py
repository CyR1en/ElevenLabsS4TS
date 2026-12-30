"""Exercise the Qt controls, worker threads, real Blood executable and official SDK together."""

import json
import re
import threading
import time
from pathlib import Path

import httpx
import pytest
from helpers import CABLE, KEY, MOUSE, MP3, WAV, said, say
from PySide6.QtCore import QObject, QPoint, Qt, SignalInstance
from PySide6.QtWidgets import QApplication, QFileDialog

from s4ts import audio, eleven, local, shortcuts
from s4ts.catalog import Voice
from s4ts.preferences import CALLS, MODELS, RECOGNITION, TEXT, VOICE
from s4ts.window import HISTORY, SETTINGS, VOICES

# From speech to speech


def test_speak_transcribes_once_plays_and_pastes_the_same_text(
    desktop, microphone, monkeypatch, qtbot, tmp_path
):
    events = []
    target = object()
    monkeypatch.setenv("ELEVENLABS_API_KEY", KEY)
    monkeypatch.setattr(shortcuts, "capture_target", lambda: target)
    monkeypatch.setattr(
        shortcuts, "paste_text", lambda text, app: events.append(("paste", text, app))
    )
    monkeypatch.setattr(
        audio,
        "play",
        lambda sound, output, volume, *_: events.append(("play", sound, output, volume)),
    )

    def handle(_, request):
        data = request.read()
        if request.headers["xi-api-key"] != KEY:
            raise RuntimeError("Wrong key")
        if request.url.path == "/v1/speech-to-text":
            source = "wav" if WAV in data else "mp3" if MP3 in data else "unknown"
            events.append(("scribe", source))
            return httpx.Response(
                200,
                json={"text": "Try blood lang", "language_code": "en", "language_probability": 1},
            )
        payload = json.loads(data)
        events.append((request.url.path, payload["text"], payload["model_id"]))
        return httpx.Response(200, content=MP3, headers={"content-type": "audio/mpeg"})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    window = desktop(
        recognizer="elevenlabs",
        delivery="paste",
        voice_id="mine",
        tts_model="eleven_v4_turbo",
        replacements=[{"phrase": "blood lang", "replacement": "Blood"}],
        input_id="usb",
        output_id="headphones",
        volume=0.68,
        overlay=False,
    )
    assert not window.voices.quiet.isChecked()
    window.hotkeys.pressed.emit()
    assert window.session.busy
    # The job keeps the settings it started with, so nothing offers to change them.
    for part in (window.change, window.sound, window.voices, window.settings):
        assert not part.isEnabled()
    qtbot.waitUntil(lambda: window.stage.text() == "Listening")
    assert window.record.live and window.plate.mode == "record"
    window.hotkeys.released.emit()
    qtbot.waitUntil(lambda: not window.session.busy, timeout=5000)
    assert window.status.text() == "Pasted"
    assert window.plate.mode == "idle" and not window.record.live
    assert microphone == [("start", "usb"), "stop"]
    assert events == [
        ("scribe", "wav"),
        ("/v1/text-to-speech/mine", "Try Blood", "eleven_v4_turbo"),
        ("play", MP3, "headphones", 0.68),
        ("paste", "Try Blood", target),
    ]
    assert said(window) == ["Try Blood"]
    line = window.history.lines[0]
    assert line.heard.text() == "You said “Try blood lang”"
    assert not (tmp_path / "history.json").exists()

    qtbot.mouseClick(line.listen, MOUSE)
    qtbot.waitUntil(lambda: not window.session.busy)
    assert events[4:] == [("play", MP3, "headphones", 0.68)]
    assert said(window) == ["Try Blood"]
    path = tmp_path / "generated.mp3"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(path), ""))
    window.history.lines[0].save.trigger()
    assert path.read_bytes() == MP3
    monkeypatch.setattr("s4ts.history.confirm", lambda *_: True)
    window.history.clear.trigger()
    assert said(window) == []
    assert window.history.latest() is None
    assert not window.tray_replay.isEnabled()


@pytest.mark.parametrize("activation", ["hold", "toggle"])
def test_button_records_locally_and_releases_once(
    desktop, microphone, qtbot, monkeypatch, activation
):
    monkeypatch.setattr(local, "transcribe_whisper", lambda *args, **kw: "Bonjour.")
    window = desktop(speak=False, activation=activation)
    assert window.record.text() == ("Hold to talk" if activation == "hold" else "Start talking")
    qtbot.mousePress(window.record, MOUSE)
    qtbot.waitUntil(lambda: window.stage.text() == "Listening")
    assert window.record.text() == ("Let go to finish" if activation == "hold" else "Stop")
    qtbot.mouseRelease(window.record, MOUSE)
    if activation == "toggle":
        assert window.session.action == "record"
        qtbot.mouseClick(window.record, MOUSE)
    qtbot.waitUntil(lambda: not window.session.busy)
    assert microphone == [("start", ""), "stop"]
    assert said(window) == ["Bonjour."]
    assert re.fullmatch(
        r"Text only, \d{1,2}[:.]\d\d(\s?[AP]M)?", window.history.lines[0].meta.text()
    )
    assert not window.history.lines[0].save.isEnabled()
    assert window.history.latest() is None


def test_quick_key_up_waits_for_the_device_to_open(desktop, monkeypatch, qtbot):
    ready = threading.Event()
    order = []

    class Slow:
        level = 0

        def start(self, device):
            ready.wait(3)
            order.append("open")

        def stop(self):
            order.append("close")
            return WAV

        def cancel(self):
            order.append("cancel")

    monkeypatch.setattr(audio, "Recorder", Slow)
    monkeypatch.setattr(local, "transcribe_whisper", lambda *a, **kw: "Quick")
    window = desktop(speak=False)
    qtbot.mouseClick(window.record, MOUSE)
    assert window.session.action == "capture"
    ready.set()
    qtbot.waitUntil(lambda: not window.session.busy)
    assert order == ["open", "close"]
    assert said(window) == ["Quick"]


def test_pointer_can_move_out_and_back_without_losing_the_take(
    desktop, microphone, qtbot, monkeypatch
):
    monkeypatch.setattr(local, "transcribe_whisper", lambda *a, **kw: "Still recording.")
    window = desktop(speak=False)
    button = window.record
    outside = QPoint(-30, -30)
    qtbot.mousePress(button, MOUSE)
    qtbot.waitUntil(lambda: window.stage.text() == "Listening")
    qtbot.mouseMove(button, outside)
    qtbot.mouseMove(button, button.rect().center())
    assert window.session.action == "record"
    qtbot.mouseRelease(button, MOUSE, pos=outside)
    qtbot.waitUntil(lambda: not window.session.busy)
    assert microphone == [("start", ""), "stop"]
    assert said(window) == ["Still recording."]


def test_failed_tap_reopens_only_if_shortcut_still_held(desktop, monkeypatch, qtbot):
    stopped = threading.Event()
    starts = []

    class Tap:
        level = 0

        def start(self, device):
            starts.append(device)

        def stop(self):
            if len(starts) == 1:
                stopped.wait(2)
                raise RuntimeError("Too short.")
            return WAV

        def cancel(self):
            pass

    monkeypatch.setattr(audio, "Recorder", Tap)
    monkeypatch.setattr(local, "transcribe_whisper", lambda *a, **kw: "Kept.")
    window = desktop(speak=False, overlay=False)
    window.hotkeys.pressed.emit()
    window.hotkeys.released.emit()
    assert window.session.action == "capture"
    window.hotkeys.pressed.emit()
    stopped.set()
    qtbot.waitUntil(lambda: len(starts) == 2)
    window.hotkeys.released.emit()
    qtbot.waitUntil(lambda: not window.session.busy)
    assert said(window) == ["Kept."]


def test_cancelled_recognition_cannot_overwrite_newer_job(desktop, monkeypatch, qtbot, clip):
    release, started, stopped = threading.Event(), threading.Event(), threading.Event()

    def transcribe(sound, **options):
        if sound == WAV:
            started.set()
            release.wait(3)
            stopped.set()
            return "Old"
        return "New"

    monkeypatch.setattr(local, "transcribe_whisper", transcribe)
    window = desktop(speak=False)
    window.session.send("file", path=clip)
    qtbot.waitUntil(started.is_set)
    qtbot.mouseClick(window.cancel, MOUSE)
    assert window.status.text() == "Cancelled"
    clip.write_bytes(MP3)
    window.session.send("file", path=clip)
    qtbot.waitUntil(lambda: not window.session.busy)
    with qtbot.waitSignal(window.session.tasks._finished):
        release.set()
    qtbot.waitUntil(stopped.is_set)
    assert said(window) == ["New"]


def test_cancel_while_waiting_for_modifiers_does_not_paste(desktop, monkeypatch, microphone, qtbot):
    monkeypatch.setattr(shortcuts, "capture_target", lambda: object())
    monkeypatch.setattr(shortcuts, "modifiers_down", lambda: True)
    monkeypatch.setattr(local, "transcribe_whisper", lambda *a, **kw: "Do not paste.")
    window = desktop(speak=False, delivery="paste", overlay=False)
    window.hotkeys.pressed.emit()
    window.hotkeys.released.emit()
    qtbot.waitUntil(lambda: window.session.action == "paste")
    window.hotkeys.cancelled.emit()
    assert window.status.text() == "Cancelled"
    monkeypatch.setattr(shortcuts, "modifiers_down", lambda: False)
    qtbot.wait(50)
    assert not window.session.busy
    assert said(window) == []


def test_failed_playback_keeps_audio_and_spoken_text_without_paste(
    desktop, microphone, speaker, monkeypatch, qtbot
):
    monkeypatch.setattr(shortcuts, "capture_target", lambda: object())
    play = audio.play

    def fail(*args):
        raise RuntimeError("Playback failed.")

    monkeypatch.setattr(audio, "play", fail)
    monkeypatch.setattr(local, "transcribe_whisper", lambda *args, **opts: "Initial.")
    window = desktop(delivery="paste", overlay=False)
    window.hotkeys.pressed.emit()
    window.hotkeys.released.emit()
    qtbot.waitUntil(lambda: not window.session.busy)
    assert "Playback failed." in window.status.text()
    assert said(window) == ["Initial."]
    line = window.history.lines[0]
    assert line.meta.text() == "Stopped before it finished"
    # Trying again must not pay for the same words twice.
    monkeypatch.setattr(audio, "play", play)
    qtbot.mouseClick(line.listen, MOUSE)
    qtbot.waitUntil(lambda: not window.session.busy)
    assert speaker == [("say", "Initial."), ("play", "Initial.", "")]


def test_failed_replacements_show_original_text(desktop, microphone, qtbot, monkeypatch):
    monkeypatch.setattr(local, "transcribe_whisper", lambda *a, **kw: "Recovered")
    window = desktop(speak=False, replacements=[{"phrase": "Recovered", "replacement": ""}])
    qtbot.mouseClick(window.record, MOUSE)
    qtbot.waitUntil(lambda: not window.session.busy)
    assert "removed" in window.status.text()
    assert said(window) == ["Recovered"]
    assert window.history.lines[0].meta.text() == "Not used"
    assert not window.history.entries


def test_oversized_input_does_not_strand_or_bill_next_job(desktop, qtbot, monkeypatch, clip):
    window = desktop(speak=False)
    window.session.send("speak", text="x" * 1_048_576)
    assert not window.session.busy
    assert "too large" in window.status.text()
    monkeypatch.setattr(local, "transcribe_whisper", lambda *a, **kw: "Okay")
    window.session.send("file", path=clip)
    qtbot.waitUntil(lambda: not window.session.busy)
    assert said(window) == ["Okay"]


# Typing, and hearing lines again


def test_enter_speaks_and_a_draft_survives_failure_and_other_jobs(
    desktop, speaker, microphone, monkeypatch, qtbot
):
    window = desktop()
    window.editor.setPlainText("Typed")
    qtbot.keyClick(window.editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    assert not window.session.busy
    window.editor.setPlainText("Typed")
    qtbot.keyClick(window.editor, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: not window.session.busy)
    assert speaker == [("say", "Typed"), ("play", "Typed", "")]
    assert window.editor.toPlainText() == ""
    assert not window.speak.isEnabled()

    window.editor.setPlainText("Draft")
    monkeypatch.setattr(local, "transcribe_whisper", lambda *a, **kw: "Spoken")
    qtbot.mouseClick(window.record, MOUSE)
    qtbot.waitUntil(lambda: not window.session.busy)
    assert said(window) == ["Typed", "Spoken"]
    assert window.editor.toPlainText() == "Draft"
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda *_: httpx.Response(500))
    qtbot.keyClick(window.editor, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: not window.session.busy, timeout=15000)
    assert window.status.text()
    assert window.editor.toPlainText() == "Draft"


def test_every_line_keeps_its_own_audio_until_it_is_deleted(desktop, speaker, qtbot):
    window = desktop(history_days=1)
    say(window, qtbot, "One")
    say(window, qtbot, "Two")
    speaker.clear()
    for index in (0, 1, 0):
        qtbot.mouseClick(window.history.lines[index].listen, MOUSE)
        qtbot.waitUntil(lambda: not window.session.busy)
    assert speaker == [("play", "One", ""), ("play", "Two", ""), ("play", "One", "")]
    window.history.lines[1].remove.trigger()
    assert said(window) == ["One"]
    assert window.history.latest()[0] == MP3 + b"One"
    window.history.lines[0].remove.trigger()
    assert window.history.latest() is None
    assert not window.tray_replay.isEnabled()


def test_deleting_an_older_line_keeps_the_last_audio(desktop, speaker, qtbot, tmp_path):
    entry = {"at": int(time.time()) - 60, "text": "Saved earlier", "voice": "Sarah"}
    (tmp_path / "history.json").write_text(json.dumps({"entries": [entry]}), "utf-8")
    window = desktop(history_days=1)
    say(window, qtbot, "New")
    assert said(window) == ["Saved earlier", "New"]
    # Audio is never saved, so hearing an old line again has to be a new request.
    assert "voice credits" in window.history.lines[0].listen.toolTip()
    window.history.lines[0].remove.trigger()
    assert window.history.latest()[0] == MP3 + b"New"
    assert window.tray_replay.isEnabled()


# Setting up


def test_missing_key_leads_to_voices_and_text_only_persists(desktop, qtbot):
    window = desktop()
    assert window.stack.currentIndex() == VOICES
    assert window.record.text() == "Connect ElevenLabs"
    window.show_side(HISTORY)
    qtbot.mouseClick(window.record, MOUSE)
    assert not window.session.busy
    assert window.stack.currentIndex() == VOICES
    assert window.focusWidget() is window.voices.key
    assert "ElevenLabs API key" in window.status.text()
    for quiet in (True, False, True):
        qtbot.mouseClick(window.voices.quiet, MOUSE)
        assert window.store.read_settings()["speak"] is not quiet
        assert window.voice.text() == ("Text only" if quiet else "No voice yet")
        assert window.record.text() == ("Hold to talk" if quiet else "Connect ElevenLabs")


def test_shortcut_and_typing_also_lead_to_the_missing_step(desktop, monkeypatch, qtbot):
    window = desktop(speak=False, recognizer="elevenlabs")
    window.hotkeys.pressed.emit()
    assert not window.session.busy
    assert window.stack.currentIndex() == SETTINGS
    assert window.settings.pages.currentIndex() == VOICE
    window._save({"speak": True})
    window.show_side(HISTORY)
    window.editor.setPlainText("Hello")
    qtbot.keyClick(window.editor, Qt.Key.Key_Return)
    assert not window.session.busy
    assert window.stack.currentIndex() == VOICES
    assert window.editor.toPlainText() == "Hello"


def test_connecting_checks_the_key_before_saving_it(desktop, monkeypatch, qtbot, tmp_path):
    tried = []

    def list_voices(key):
        tried.append(key)
        if key != KEY:
            raise RuntimeError("ElevenLabs didn't accept this key.")
        return [Voice("a", "Ada - Calm, Clear"), Voice("b", "Bo", "British male")]

    monkeypatch.setattr(eleven, "list_voices", list_voices)
    window = desktop()
    panel = window.voices
    panel.key.setText("wrong")
    qtbot.keyClick(panel.key, Qt.Key.Key_Return)
    qtbot.waitUntil(panel.trouble.isVisible)
    assert "didn't accept" in panel.trouble.text()
    assert panel.anyway.isVisible()
    assert not window.keys["elevenlabs"]
    panel.key.setText(f" {KEY}\n")
    qtbot.mouseClick(panel.join, MOUSE)
    qtbot.waitUntil(lambda: window.keys["elevenlabs"] == KEY)
    assert tried == ["wrong", KEY]
    assert panel.pages.currentIndex() == 1
    assert not panel.key.text()
    # The first voice isn't in this account, so using it would fail.
    assert window.voice.text() == "Ada"
    assert window.about.text() == "Calm, Clear"
    assert KEY not in (tmp_path / "settings.json").read_text("utf-8")

    panel.search.setText("british")
    assert [voice.id for voice in panel.model.rows] == ["b"]
    qtbot.keyClick(panel.search, Qt.Key.Key_Return)
    assert (window.cfg["voice_id"], window.cfg["voice_name"]) == ("b", "Bo")
    assert window.voice.text() == "Bo"
    assert window.about.text() == "British male"
    assert window.record.text() == "Hold to talk"


def test_manual_voice_id_is_never_assigned_the_previous_voice_name(desktop, monkeypatch, qtbot):
    monkeypatch.setenv("ELEVENLABS_API_KEY", KEY)
    monkeypatch.setattr(eleven, "list_voices", lambda _: [Voice("example", "Another")])
    window = desktop(speak=False)
    window.show_side(VOICES)
    panel = window.voices
    qtbot.waitUntil(panel.reload.isEnabled)
    panel.search.setText("not a voice")
    assert not panel.model.rows
    for voice_id in ("NEWID123", "JBFqnCBsdRMkjVDRZzbx"):
        panel.search.setText(voice_id)
        qtbot.keyClick(panel.search, Qt.Key.Key_Return)
        assert window.cfg["voice_id"] == voice_id
        assert window.cfg["voice_name"] == ""
        assert window.cfg["speak"]


def test_samples_play_on_the_computer_and_stop_for_a_recording(
    desktop, microphone, monkeypatch, qtbot
):
    monkeypatch.setenv("ELEVENLABS_API_KEY", KEY)
    sample = "https://example.com/ada.mp3"
    voices = [Voice("a", "Ada", "", sample), Voice("b", "Bo")]
    monkeypatch.setattr(eleven, "list_voices", lambda _: voices)
    fetched, played = [], []
    monkeypatch.setattr(eleven, "fetch_sample", lambda url: fetched.append(url) or MP3)

    def play(sound, output, volume, cancel, meter, *, private):
        assert private
        played.append((sound, output))
        meter(0.7)
        cancel.wait(3)

    monkeypatch.setattr(audio, "play", play)
    monkeypatch.setattr(local, "transcribe_whisper", lambda *a, **kw: "Hello")
    window = desktop(speak=False, output_id=CABLE, voice_id="b", voice_name="Bo")
    window.show_side(VOICES)
    panel = window.voices
    qtbot.waitUntil(lambda: len(panel.model.rows) == 2)
    for _ in range(2):
        panel.play_sample(voices[0])
        qtbot.waitUntil(lambda: panel.level == 0.7)
        assert window.plate.mode == "play"
        panel.play_sample(voices[0])  # The same button stops it.
        assert not panel.playing_id and window.plate.mode == "idle"
    assert played == [(MP3, "")] * 2
    assert fetched == [sample]
    panel.play_sample(voices[0])
    qtbot.mouseClick(window.record, MOUSE)
    assert not panel.playing_id
    qtbot.waitUntil(lambda: not window.session.busy)
    assert window.cfg["voice_id"] == "b"


def test_connecting_keeps_a_voice_that_was_chosen(desktop, monkeypatch, qtbot):
    monkeypatch.setattr(eleven, "list_voices", lambda _: [Voice("a", "Ada")])
    window = desktop(voice_id="shared", voice_name="From the library")
    window.voices.key.setText(KEY)
    qtbot.mouseClick(window.voices.join, MOUSE)
    qtbot.waitUntil(lambda: window.keys["elevenlabs"] == KEY)
    assert window.cfg["voice_id"] == "shared"
    assert [voice.id for voice in window.voices.model.rows] == ["shared", "a"]


# Devices and calls


def test_devices_are_chosen_beside_the_talk_key(desktop, qtbot):
    window = desktop(speak=False, input_id="usb")
    assert window.sound.input == "usb" and window.sound.output == "System default"
    assert "Microphone: usb" in window.sound.accessibleName()
    menu = window.device_menu({"input": [("mic", "Desk & lamp")], "output": []})
    shown = [action for action in menu.actions() if action.text()]
    assert [action.text() for action in shown] == [
        *("Microphone", "System default", "Desk && lamp", "usb (not connected)"),
        *("Plays on", "System default", "Use in a call or game…"),
    ]
    assert [action.text() for action in shown if not action.isEnabled()] == [
        "Microphone",
        "Plays on",
    ]
    assert [action.isChecked() for action in shown[1:6]] == [False, False, True, False, True]
    shown[2].trigger()
    assert window.store.read_settings()["input_id"] == "mic"
    assert window.store.read_settings()["output_id"] == ""
    menu.actions()[-1].trigger()
    assert window.stack.currentIndex() == SETTINGS
    assert window.settings.pages.currentIndex() == CALLS


def test_trouble_with_the_microphone_leaves_the_speakers_to_choose(desktop, monkeypatch, qtbot):
    def devices(kind):
        if kind == "input":
            raise RuntimeError("No microphone was found.")
        return [("desk", "Speakers")]

    monkeypatch.setattr(audio, "devices", devices)
    window = desktop(speak=False)
    qtbot.mouseClick(window.sound, MOUSE)
    qtbot.waitUntil(lambda: bool(QApplication.activePopupWidget()))
    menu = QApplication.activePopupWidget()
    names = [action.text() for action in menu.actions()]
    assert "Speakers" in names and "Microphone" not in names
    menu.close()
    assert window.status.text() == "No microphone was found." and window.sound.isEnabled()


def test_call_guide_finds_the_cable_and_goes_back(desktop, monkeypatch, qtbot):
    monkeypatch.setenv("ELEVENLABS_API_KEY", KEY)
    found = [("desk", "Speakers")]
    monkeypatch.setattr(audio, "devices", lambda kind: found)
    window = desktop()
    guide = window.settings
    window.preferences(CALLS)
    qtbot.waitUntil(lambda: guide.outputs == [("desk", "Speakers")])
    assert guide.steps[0][0].text().endswith("a virtual cable")  # Linux can create one.
    assert not guide.steps[1][2].isEnabled()
    found.append((CABLE, "BlackHole 2ch"))
    guide.find_devices()
    qtbot.waitUntil(guide.steps[1][2].isEnabled)
    assert guide.steps[0][0].text() == "BlackHole 2ch is installed"
    qtbot.mouseClick(guide.steps[1][2], MOUSE)
    assert window.store.read_settings()["output_id"] == CABLE
    assert window.sound.output == "BlackHole 2ch"
    assert "BlackHole 2ch" in guide.steps[2][0].text()
    assert "won't hear" in window.status.text()
    guide.steps[2][2].click()
    assert window.store.read_settings()["output_id"] == ""


# Settings


def test_settings_apply_at_once_and_share_the_scribe_key(desktop, qtbot, tmp_path):
    assert set(MODELS) == set(eleven.TTS_MODELS)
    window = desktop(recognizer="elevenlabs", provider="sixtydb", tts_model="eleven_v4_turbo")
    settings = window.settings
    window.preferences(VOICE)
    assert settings.collect() == window.cfg
    assert settings.secret["elevenlabs"].isVisible() and settings.secret["sixtydb"].isVisible()
    settings.secret["elevenlabs"].setText(KEY)
    assert not window.keys["elevenlabs"]  # Never saves half a key.
    settings.secret["elevenlabs"].editingFinished.emit()
    assert window.keys["elevenlabs"] == KEY
    assert "until you quit" in window.status.text()

    window.preferences(RECOGNITION)
    settings.vocabulary.setPlainText("Anomaly\nHex\nHex")
    settings.rules.setPlainText("blood lang => Blood")
    settings.language.setText("EN")
    window.show_side(HISTORY)
    saved = window.store.read_settings()
    assert saved == window.cfg
    assert saved["vocabulary"] == ["Anomaly", "Hex"]
    assert saved["language"] == "en"
    assert saved["replacements"][0]["replacement"] == "Blood"
    assert KEY not in (tmp_path / "settings.json").read_text("utf-8")


def test_dragging_a_slider_saves_once_it_rests(desktop, monkeypatch, qtbot):
    window = desktop(speak=False, volume=1.0)
    window.preferences(VOICE)
    writes = []
    write = window.store.write_settings
    monkeypatch.setattr(
        window.store, "write_settings", lambda cfg: writes.append(cfg["volume"]) or write(cfg)
    )
    settings = window.settings
    for value in (0.9, 0.7, 0.5):
        settings.fields["volume"](value)
    assert not writes
    qtbot.waitUntil(lambda: writes == [0.5])


def test_an_unfinished_setting_waits_without_holding_back_others(desktop, qtbot):
    window = desktop(speak=False)
    settings = window.settings
    window.preferences(RECOGNITION)
    settings.rules.setPlainText("eleven")
    settings.apply(typing=True)
    reason = settings.problems["replacements"][2]
    assert not reason.isVisible()  # Still typing.
    settings.flush()
    assert reason.isVisible() and "heard => said" in reason.text()
    window.preferences(TEXT)
    settings.delivery.setCurrentIndex(settings.delivery.findData("copy"))
    assert window.store.read_settings()["delivery"] == "copy"
    assert "Always change" in settings.warning.text()
    assert settings.rules.toPlainText() == "eleven"
    settings.rules.setPlainText("eleven labs => ElevenLabs")
    settings.flush()
    assert not settings.warning.isVisible() and not reason.text()
    assert window.cfg["replacements"] == [{"phrase": "eleven labs", "replacement": "ElevenLabs"}]


def test_old_mode_opens_as_speak_and_is_cleaned_up_on_save(desktop, qtbot):
    window = desktop(speak=True, post_stt=True, voice_id="mine", input_id="usb")
    assert not window.voices.quiet.isChecked()
    assert "post_stt" not in window.cfg
    qtbot.mouseClick(window.voices.quiet, MOUSE)
    cfg = window.store.read_settings()
    assert not cfg["speak"]
    assert "post_stt" not in cfg
    assert cfg["voice_id"] == "mine"
    assert cfg["input_id"] == "usb"


def test_bad_settings_stay_local_and_do_not_overwrite_saved_work(
    desktop, tmp_path, qtbot, monkeypatch, clip
):
    original = {"speak": False, "tts_model": "unknown", "vocabulary": ["Qt"], "history_days": 30}
    history = {"entries": [{"at": int(time.time()), "text": "Saved earlier"}]}
    (tmp_path / "history.json").write_text(json.dumps(history), "utf-8")
    monkeypatch.setenv("ELEVENLABS_API_KEY", KEY)
    monkeypatch.setattr(local, "transcribe_whisper", lambda *a, **kw: "New work")
    window = desktop(**original)
    assert not window.cfg["speak"] and window.cfg["recognizer"] == "whisper"
    assert "old settings are kept" in window.status.text()
    window.session.send("file", path=clip)
    qtbot.waitUntil(lambda: not window.session.busy)
    assert json.loads(window.history.path.read_text("utf-8")) == history
    window._commit(window.cfg | {"history_days": 30}, {})
    assert [e["text"] for e in window.history.entries] == ["New work", "Saved earlier"]
    assert json.loads((tmp_path / "settings.corrupt-1.json").read_text("utf-8")) == original


def test_saving_settings_recovers_an_idle_crashed_engine(desktop):
    window = desktop(speak=False)
    window.engine.close()
    window._commit(window.cfg | {"language": "en"}, {})
    assert window.cfg["language"] == "en"
    assert window.store.read_settings() == window.cfg


def test_whisper_download_uses_the_chosen_model_without_recording(desktop, monkeypatch, qtbot):
    calls = []
    monkeypatch.setattr(local, "whisper_downloaded", lambda model: (model, "cpu") in calls)
    monkeypatch.setattr(local, "prepare_whisper", lambda m, d, _: calls.append((m, d)))
    window = desktop(speak=False)
    settings = window.settings
    window.preferences(RECOGNITION)
    settings.whisper.setCurrentIndex(settings.whisper.findData("tiny"))
    qtbot.mouseClick(settings.prepare, MOUSE)
    qtbot.waitUntil(lambda: settings.prepared.text() == "This model is on this computer.")
    assert calls == [("tiny", "cpu")]
    assert not settings.prepare.isVisible()
    assert window.store.read_settings()["whisper_model"] == "tiny"


def test_shortcut_field_takes_the_keys_and_gives_them_back(desktop, monkeypatch, qtbot):
    window = desktop(speak=False)
    log = []
    window.integrations = True
    monkeypatch.setattr(window.hotkeys, "start", lambda keys: log.append(keys))
    monkeypatch.setattr(window.hotkeys, "stop", lambda: log.append("stop"))
    window._hold_binding(True)
    window.settings.bind.setKeySequence("Ctrl+Alt+K")
    assert log == ["stop"]
    window._hold_binding(False)
    assert log == ["stop", "Ctrl+Alt+K"]
    window.settings.bind.setKeySequence("K")
    assert "Not saved" in window.settings.problems["shortcut"][2].text()
    assert window.store.read_settings()["shortcut"] == "Ctrl+Alt+K"


# History


def test_history_restores_searches_and_removes_only_the_filtered_entry(
    desktop, monkeypatch, qtbot, clip
):
    values = iter(["First café", "Second"])
    monkeypatch.setattr(local, "transcribe_whisper", lambda *a, **kw: next(values))
    first = desktop(speak=False, history_days=7)
    for _ in range(2):
        first.session.send("file", path=clip)
        qtbot.waitUntil(lambda: not first.session.busy)
    assert first.history.path.exists()
    first.close()
    second = desktop()
    history = second.history
    assert said(second) == ["First café", "Second"]
    history.query.setText("CAFÉ")
    assert said(second) == ["First café"]
    history.lines[0].remove.trigger()
    assert history.empty_title.text() == "No matches"
    history.query.clear()
    assert said(second) == ["Second"]
    second._commit(second.cfg | {"history_days": 0}, {})
    assert not history.path.exists()
    second.close()
    assert said(desktop()) == []


def test_restart_after_engine_failure_preserves_the_log(desktop, qtbot, monkeypatch, clip):
    monkeypatch.setattr(local, "transcribe_whisper", lambda *a, **kw: "Survived")
    window = desktop(speak=False, history_days=1)
    window.session.send("file", path=clip)
    qtbot.waitUntil(lambda: not window.session.busy)
    window.engine.close()
    window.session.send("file", path=clip)
    assert "stopped responding" in window.status.text()
    window.history.refresh()
    assert said(window) == ["Survived"]
    assert "Survived" in window.history.path.read_text("utf-8")


def test_failed_history_unlink_stops_writing(desktop, qtbot, monkeypatch, clip):
    values = iter(["Old", "New"])
    monkeypatch.setattr(local, "transcribe_whisper", lambda *a, **kw: next(values))
    window = desktop(speak=False, history_days=7)
    window.session.send("file", path=clip)
    qtbot.waitUntil(lambda: not window.session.busy)
    orig = Path.unlink

    def locked(file, *args, **kwargs):
        if file == window.history.path:
            raise PermissionError
        return orig(file, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", locked)
    window._commit(window.cfg | {"history_days": 0}, {})
    assert "Could not remove" in window.status.text()
    window.session.send("file", path=clip)
    qtbot.waitUntil(lambda: not window.session.busy)
    assert said(window) == ["Old", "New"]
    assert "New" not in window.history.path.read_text("utf-8")


def test_corrupt_history_survives_until_explicit_clear(desktop, monkeypatch, tmp_path):
    path = tmp_path / "history.json"
    path.write_bytes(b"bad file")
    window = desktop(speak=False, history_days=7)
    window.history.refresh()
    assert path.read_bytes() == b"bad file"
    monkeypatch.setattr("s4ts.history.confirm", lambda *_: True)
    window.history.clear.trigger()
    assert not path.exists()


def test_history_keeps_its_rows_and_adds_only_what_is_new(desktop, speaker, qtbot):
    window = desktop()
    for text in ("Same", "Same", "Other"):
        say(window, qtbot, text)
    before = list(window.history.lines)
    say(window, qtbot, "Same")
    assert said(window) == ["Same", "Same", "Other", "Same"]
    assert window.history.lines[:3] == before
    window.history.query.setText("other")
    assert said(window) == ["Other"]
    window.history.query.clear()
    assert said(window) == ["Same", "Same", "Other", "Same"]
    qtbot.waitUntil(lambda: all(line.isVisible() for line in window.history.lines))


# Layout


def test_no_attribute_hides_a_qt_method(desktop):
    """PySide calls methods such as connect() by name, which fails on Linux if one is hidden."""
    window = desktop()
    for widget in [window, *window.findChildren(QObject), *window.overlay.findChildren(QObject)]:
        kind = type(widget)
        if kind.__module__.startswith("s4ts"):
            base = next(c for c in kind.__mro__ if c.__module__.startswith("PySide6"))
            for name, value in vars(widget).items():
                hidden = hasattr(base, name) and not isinstance(value, SignalInstance)
                assert not hidden, f"{kind.__name__}.{name}"


def test_messages_fit_under_the_key_in_the_smallest_window(desktop, qtbot):
    window = desktop(speak=False, voice_name="A long voice name that has to be shortened")
    window.resize(window.minimumSize())
    messages = [
        *(value for name, value in vars(shortcuts).items() if name.startswith("_ALLOW")),
        "Could not remove the saved history file. Check folder permissions.",
        (
            "There is saved history on this computer. Choose how long to keep it in Settings to "
            "open it, or clear it from History."
        ),
        (
            "Your ElevenLabs and 60dB key works until you quit. This computer's key store didn't "
            "accept it."
        ),
        (
            "macOS is blocking automatic paste. Allow S4TS (or the app you started it from) in System "
            "Settings > Privacy & Security > Accessibility. For now: paste it yourself with Cmd+V."
        ),
        (
            "The settings file /Users/someone-with-a-name/Library/Application Support/S4TS/"
            "settings.json is damaged. Saving new settings keeps a backup. S4TS is using text only "
            "for now. Your old settings are kept."
        ),
    ]
    assert len(messages) > 4
    qtbot.waitUntil(lambda: window.size() == window.minimumSize())
    for text in messages:
        window.notify(text, error=True)
        qtbot.wait(1)
        needed = window.status.heightForWidth(window.status.width())
        assert window.status.height() >= needed, text
        below = window.below.geometry()
        for part in (window.about, window.sound, window.record):
            assert not below.intersects(part.geometry())
    window._binding_failed(messages[0])
    assert window.fix.isVisible()
    qtbot.mouseClick(window.fix, MOUSE)
    assert window.settings.access_note.text() == messages[0]
