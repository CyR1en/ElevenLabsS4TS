"""Check the packaged engine, Qt, local audio decoder and SDK without external I/O."""

import io
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

import faster_whisper
import numpy as np
import soundfile as sf
from elevenlabs.client import ElevenLabs
from PySide6.QtGui import QFontDatabase

from . import audio, local
from .engine import Engine
from .speech import read_audio
from .storage import Store
from .window import Window


class _IsolatedStore(Store):
    """It has no keys, and never asks the system or the environment for any."""

    _keyring = None

    def _lookup(self, provider):
        return "", "none"


def run(app, sample: Path | None = None):
    if audio.sd is None:
        raise RuntimeError("PortAudio is missing or could not start.")
    package = getattr(sys, "_MEIPASS", None)
    if package and sys.platform == "linux" and not audio.sd._libname.startswith(package):
        raise RuntimeError("The packaged app did not use its own PortAudio.")
    data = io.BytesIO()
    sf.write(data, np.zeros(1600, dtype=np.int16), 16000, format="WAV")
    data.seek(0)
    if len(faster_whisper.decode_audio(data)) != 1600:
        raise RuntimeError("The bundled audio decoder failed.")
    if sample is not None:
        text = local.transcribe_whisper(
            read_audio(sample),
            model="base",
            language="",
            vocabulary=[],
            device="cpu",
            cancel=Event(),
        )
        if not text:
            raise RuntimeError("Whisper did not detect speech in the test recording.")
    client = ElevenLabs(api_key="offline")
    if not all(
        (client.voices.search, client.speech_to_text.convert, client.text_to_speech.convert)
    ):
        raise RuntimeError("The bundled ElevenLabs SDK is incomplete.")

    with Engine() as engine, TemporaryDirectory() as folder:
        window = Window(engine, _IsolatedStore(Path(folder)), integrations=False)
        try:
            window.show()
            app.processEvents()
            if window.voices.quiet.isChecked() or window.record.text() != "Connect ElevenLabs":
                raise RuntimeError("Expected a new profile to speak and to ask for a key.")
            if "Mona Sans" not in QFontDatabase.families():
                raise RuntimeError("The bundled fonts are missing.")
            command = engine.send("file", access={"elevenlabs": True})
            for expected, result, text in (
                ("transcribe", "transcribed", "Hello."),
                ("synthesize", "synthesized", ""),
                ("play", "played", ""),
            ):
                if command["action"] != expected:
                    raise RuntimeError(f"Expected engine action {expected}.")
                command = engine.send(result, job=command["job"], text=text)
            window.history.refresh()
            if command["action"] != "done" or [
                line.text.text() for line in window.history.lines
            ] != ["Hello."]:
                raise RuntimeError("The speech engine did not finish the test.")
        finally:
            window.close()
