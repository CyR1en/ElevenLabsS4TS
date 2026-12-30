"""Blocking effects selected by Blood. Each job holds a snapshot of its routes."""

from pathlib import Path
from threading import Event

from . import local


def read_audio(path: Path) -> bytes:
    limit = 25 * 1024 * 1024
    with path.open("rb") as source:
        data = source.read(limit + 1)
    if len(data) > limit:
        raise RuntimeError("Choose a WAV or MP3 file under 25 MiB.")
    if not data:
        raise RuntimeError("The recording is empty.")
    return data


class Speech:
    def __init__(self, settings: dict, keys: dict[str, str]):
        self.cfg = settings
        self.keys = keys
        self.cancel = Event()

    def access(self, kind: str) -> dict:
        return {
            "elevenlabs": bool(self.keys.get("elevenlabs")),
            "sixtydb": bool(self.keys.get("sixtydb")),
            "hex": kind not in {"speak", "replay"}
            and self.cfg["recognizer"] == "hex"
            and bool(local.find_hex()),
        }

    def _check_active(self):
        # A cancelled job may have spent its first few seconds importing an SDK.
        if self.cancel.is_set():
            raise RuntimeError("Cancelled")

    def transcribe(self, audio: bytes) -> str:
        c = self.cfg
        language = c["language"]
        if c["recognizer"] == "hex":
            return local.transcribe_hex(
                audio, model=c["hex_model"], language=language, cancel=self.cancel
            )
        if c["recognizer"] == "whisper":
            return local.transcribe_whisper(
                audio,
                model=c["whisper_model"],
                language=language,
                vocabulary=c["vocabulary"],
                device=c["whisper_device"],
                cancel=self.cancel,
            )
        from . import eleven

        self._check_active()
        return eleven.transcribe(
            self.keys["elevenlabs"],
            audio,
            model=c["scribe_model"],
            language=language,
            vocabulary=c["vocabulary"],
        )

    def synthesize(self, text: str) -> bytes:
        c = self.cfg
        if c["provider"] == "sixtydb":
            from . import sixtydb

            self._check_active()
            return sixtydb.synthesize(self.keys["sixtydb"], text, voice_id=c["sixtydb_voice_id"])
        from . import eleven

        self._check_active()
        return eleven.synthesize(
            self.keys["elevenlabs"],
            text,
            voice_id=c["voice_id"],
            model=c["tts_model"],
            stability=c["stability"],
            similarity=c["similarity"],
            speed=c["speed"],
        )
