"""Qt host for the Blood session. Worker threads only do blocking I/O."""

import threading
from concurrent.futures import Future, ThreadPoolExecutor, wait
from pathlib import Path

from PySide6.QtCore import QDeadlineTimer, QObject, Qt, QTimer, Signal, Slot

from . import audio, shortcuts
from .engine import Engine
from .speech import Speech, read_audio


class Tasks(QObject):
    """Move results back to Qt before touching a widget or the engine."""

    _finished = Signal(object, object, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._finished.connect(self._return, Qt.ConnectionType.QueuedConnection)

    @Slot(object, object, object)
    def _return(self, callback, value, error):
        callback(value, error)

    def run(self, work, callback, *, executor=None):
        def run():
            value = error = None
            try:
                value = work()
            except RuntimeError as exc:
                error = str(exc)
            except OSError as exc:
                error = exc.strerror or "Could not access the requested file or device."
            except Exception:  # noqa: BLE001 - sanitize unexpected provider errors
                # An SDK or transport exception can include headers or submitted text.
                error = "This operation failed. Check the selected model, device and connection."
            try:
                self._finished.emit(callback, value, error)
            except RuntimeError:
                pass  # The window has already closed.

        if executor is not None:
            executor.submit(run)
        else:
            threading.Thread(target=run, daemon=True).start()


class Controller(QObject):
    changed = Signal(dict)
    recording_started = Signal()
    restarted = Signal()
    refused = Signal(str)  # A press came too early. From where?

    def __init__(self, engine: Engine, settings: dict, keys: dict, parent=None):
        super().__init__(parent)
        self.engine = engine
        self.cfg = settings
        self.keys = keys
        self.tasks = Tasks(self)
        # Serialize microphone open, stop, and abort. A quick key-up can arrive
        # before an OS microphone permission prompt or a device open completes.
        self._mic = ThreadPoolExecutor(1, "microphone")
        self._limit = QTimer(self, singleShot=True, interval=audio.MAX_SECONDS * 1000)
        self._limit.timeout.connect(lambda: self.send("stop"))
        self._speech: Speech | None = None
        self._recorder: audio.Recorder | None = None
        self._target = None
        self._path: Path | None = None
        self._again = False
        self._closed = False
        self._next_hold = self._missed = False
        self._loudness = 0.0  # Written by the audio thread during playback.
        self._last: Future | None = None  # Done once the microphone is.
        self.audio: bytes | None = None  # What this job plays, once it has a sound.
        self.unheard: bytes | None = None  # A recording that still has to be recognized.
        self.older = False  # Whether that recording is from before the latest job.
        self._earlier: bytes | None = None  # The one from before, in case this job is cancelled.
        self.action = "idle"

    @property
    def busy(self):
        return self._speech is not None

    @property
    def level(self) -> float:
        """The loudness of the microphone while recording, or of the voice while it plays."""
        if self.action == "play":
            return self._loudness
        return self._recorder.level if self._recorder else 0.0

    def _meter(self, value: float):
        self._loudness = value

    def _restart(self):
        self._reset()
        self.engine.restart(self.cfg)
        self.restarted.emit()

    def configure(self, settings: dict):
        try:
            return self.engine.configure(settings)
        except RuntimeError:
            if self._closed:
                raise
            self._restart()
            return self.engine.configure(settings)

    def try_again(self):
        """Recognize the last recording with the settings of now."""
        if self.unheard and not self.busy:
            self._again = True
            self.send("file")

    def send(self, kind: str, *, path: Path | None = None, clip: bytes | None = None, **fields):
        """Pass an event to the engine. `path` is for a file, `clip` is the audio to replay."""
        if self._closed:
            return
        if kind == "cancel":
            self._next_hold = self._missed = False
        elif kind == "release" and fields.get("origin") == "shortcut":
            self._next_hold = False
        if (
            kind == "press"
            and fields.get("origin") == "shortcut"
            and self.action == "capture"
            and self.cfg["activation"] == "hold"
        ):
            # A quick tap can still be closing when the next real hold begins.
            self._next_hold = self._missed = True
            return
        if kind in {"press", "toggle"} and self.busy and self.action != "record":
            self.refused.emit(fields.get("origin", "button"))
            return
        if kind in {"press", "toggle", "file", "speak", "replay"} and not self.busy:
            self._speech = Speech(self.cfg, self.keys.copy())
            self._path, self.audio = path, clip
            if kind == "replay":
                fields["audio"] = clip is not None
            if kind == "speak":
                self.unheard = None  # Typed instead. Others replace it once they have sound.
            self.older = self.unheard is not None and not self._again
            self._earlier = self.unheard if self.older else None
            fields["access"] = self._speech.access(kind)
            if fields.get("origin") == "shortcut" and self.cfg["delivery"] == "paste":
                self._target = shortcuts.capture_target()
        try:
            cmd = self.engine.send(kind, **fields)
            if cmd["action"] == "invalid":
                self.engine.send("cancel")
        except (ValueError, RuntimeError) as exc:
            message = str(exc)
            try:
                self._restart()
            except (ValueError, RuntimeError):
                message = "Could not restart the speech engine. Reopen S4TS."
            self.changed.emit({"action": "error", "message": message})
            return
        self._dispatch(cmd)

    def _reset(self):
        self._limit.stop()
        if self._speech:
            self._speech.cancel.set()
        if self._recorder:
            self._mic.submit(self._recorder.cancel)
        self._speech = self._recorder = self._target = self._path = None
        self._next_hold = self._missed = self._again = False
        self.action = "idle"

    def _dispatch(self, cmd: dict):
        action = cmd["action"]
        if action == "ignore":
            return
        if cmd.get("original"):
            self.unheard = None
        elif action == "cancelled" and self.action == "transcribe" and not self._again:
            self.unheard = self._earlier  # As if this one had never been made.
            self.older = self.unheard is not None
        if action in {"error", "cancelled", "done", "replayed", "invalid"}:
            retry_hold = self._next_hold and action == "error" and self.action == "capture"
            self._reset()
            self.changed.emit(cmd)
            self.audio = None  # History keeps it, unless the line was cancelled.
            if retry_hold:
                self.send("press", origin="shortcut")
            return

        self.action = action
        self.changed.emit(cmd)
        if action == "transcribe" and self._missed:
            self._next_hold = self._missed = False
            self.refused.emit("shortcut")
        job, speech, recorder = cmd["job"], self._speech, self._recorder
        cfg = speech.cfg

        def start(work, event, *, mic=False):
            def run():
                if not speech.cancel.is_set():
                    return work()
                return None

            def finish(value, error):
                if self._speech is not speech or speech.cancel.is_set():
                    return
                if error:
                    self.send("failed", job=job, text=error)
                elif event == "opened":
                    if self.action == "record":
                        self._limit.start()
                        self.recording_started.emit()
                elif event == "captured":
                    self.unheard, self.older = value, False
                    self._recorder = None
                    self.send(event, job=job)
                elif event == "read":
                    self.unheard, self.older = value, False
                    recognize()
                elif event == "synthesized":
                    self.audio = value
                    self.send(event, job=job)
                elif event == "transcribed":
                    self.send(event, job=job, text=value)
                else:
                    self.send(event, job=job)

            self.tasks.run(run, finish, executor=self._mic if mic else None)

        def recognize():
            recording = self.unheard
            start(lambda: speech.transcribe(recording), "transcribed")

        if action == "record":
            self._recorder = recorder = audio.Recorder()
            start(lambda: recorder.start(cfg["input_id"]), "opened", mic=True)
        elif action == "capture":
            self._limit.stop()
            start(recorder.stop, "captured", mic=True)
        elif action == "transcribe":
            if path := self._path:
                start(lambda: read_audio(path), "read")
            else:
                recognize()
        elif action == "synthesize":
            start(lambda: speech.synthesize(cmd["text"]), "synthesized")
        elif action == "play":
            clip = self.audio
            self._loudness = 0.0
            start(
                lambda: audio.play(
                    clip, cfg["output_id"], cfg["volume"], speech.cancel, self._meter
                ),
                "played",
            )
        elif action in {"copy", "paste"}:
            deadline = QDeadlineTimer(shortcuts.RELEASE_MS)

            def deliver():
                if self._speech is not speech:
                    return
                try:
                    if action == "copy":
                        shortcuts.copy_text(cmd["text"])
                    elif shortcuts.modifiers_down() and not deadline.hasExpired():
                        # Never block the UI or paste while shortcut modifiers are held.
                        QTimer.singleShot(20, self, deliver)
                        return
                    else:
                        shortcuts.paste_text(cmd["text"], self._target)
                except RuntimeError as exc:
                    self.send("failed", job=job, text=str(exc))
                else:
                    self.send("delivered", job=job)

            deliver()
        else:
            self.send("failed", job=job, text="Unexpected speech engine instruction.")

    def close(self):
        if not self._closed:
            self._closed = True
            self._reset()
            self.audio = self.unheard = self._earlier = None
            self._last = self._mic.submit(lambda: None)
            self._mic.shutdown(wait=False)
            self.engine.close()

    def ended(self, seconds: float) -> bool:
        """After closing, give the microphone time to close too. False if its driver hangs."""
        return self._last is None or bool(wait([self._last], seconds).done)
