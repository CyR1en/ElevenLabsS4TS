"""Run desktop tests on Qt's private offscreen display, away from the user's own setup."""

import gc
import json
import os
import threading

import httpx
import pytest
from helpers import KEY, MP3, WAV
from PySide6.QtWidgets import QMessageBox

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["HF_HUB_OFFLINE"] = "1"  # No test may download a model.

from s4ts import audio, eleven, local, shortcuts
from s4ts.catalog import FIRST_VOICE, Voice
from s4ts.engine import Engine
from s4ts.storage import ENV_VARS, Store
from s4ts.style import setup
from s4ts.window import Window


@pytest.fixture
def desktop(qapp, qtbot, tmp_path, monkeypatch, caplog):
    """Keep tests isolated from the desktop, environment, credentials and network."""
    # Python may free old windows at any time, and Qt crashes if that happens while it
    # restyles them.
    gc.collect()
    setup(qapp)
    for name in ENV_VARS.values():
        monkeypatch.delenv(name, raising=False)
    store = Store(tmp_path)
    store._keyring = None
    windows = []
    unexpected = []

    def reject(*args, **kwargs):
        unexpected.append("Unexpected I/O")
        raise RuntimeError("Unexpected I/O")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", reject)
    monkeypatch.setattr(shortcuts, "modifiers_down", lambda: False)
    monkeypatch.setattr(shortcuts, "capture_target", reject)
    monkeypatch.setattr(shortcuts, "paste_text", reject)
    monkeypatch.setattr(audio, "play", reject)
    monkeypatch.setattr(audio.Recorder, "start", reject)
    monkeypatch.setattr(audio, "devices", lambda kind: [(kind, f"Test {kind}")])
    monkeypatch.setattr(audio, "default_output", lambda: "Test output")
    monkeypatch.setattr(eleven, "list_voices", lambda key: [Voice(FIRST_VOICE, "Eldrin")])
    # A question that a test doesn't expect gets the safe answer instead of waiting forever.
    monkeypatch.setattr(QMessageBox, "exec", lambda _: 0)
    monkeypatch.setattr(local, "whisper_downloaded", lambda model: True)
    monkeypatch.setattr(local, "transcribe_whisper", reject)
    monkeypatch.setattr(local, "transcribe_hex", reject)

    def open_window(**cfg):
        if cfg:
            store.write_settings(cfg)
        window = Window(Engine(), store, integrations=False)
        windows.append(window)
        qtbot.addWidget(window)
        window.show()
        return window

    yield open_window
    for window in windows:
        window.shutdown()
    assert not unexpected
    assert not caplog.records  # What went wrong while closing.


@pytest.fixture
def microphone(monkeypatch):
    log = []

    class Microphone:
        level = 0.6

        def start(self, device):
            log.append(("start", device))

        def stop(self):
            log.append("stop")
            return WAV

        def cancel(self):
            log.append("cancel")

    monkeypatch.setattr(audio, "Recorder", Microphone)
    return log


@pytest.fixture
def clip(tmp_path):
    path = tmp_path / "clip.wav"
    path.write_bytes(WAV)
    return path


@pytest.fixture
def speaker(monkeypatch):
    """Generate a different recording for every request, and note what is played where."""
    monkeypatch.setenv("ELEVENLABS_API_KEY", KEY)
    log = []

    def handle(_, request):
        said = json.loads(request.read())["text"]
        log.append(("say", said))
        return httpx.Response(200, content=MP3 + said.encode())

    def play(sound, output, volume, cancel, meter):
        meter(0.5)
        log.append(("play", sound.removeprefix(MP3).decode(), output))

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    monkeypatch.setattr(audio, "play", play)
    return log


@pytest.fixture
def held(monkeypatch):
    """Make a step wait until the test lets it go on."""
    gates = []

    def hold(owner, name, result=None):
        gate = threading.Event()
        gates.append(gate)

        def wait(*args, **kwargs):
            gate.wait(5)
            return result

        monkeypatch.setattr(owner, name, wait)
        return gate

    yield hold
    for gate in gates:
        gate.set()
