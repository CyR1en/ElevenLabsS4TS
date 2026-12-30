"""Speech recognition on this computer, with the Hex CLI or Whisper.

Audio never leaves the machine and neither function falls back to another service. The
one network use is faster-whisper fetching a model's weights the first time it is used.

Hex: https://github.com/anomalyco/hex/blob/HEAD/docs/cli.md
"""

import contextlib
import ctypes
import io
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from concurrent.futures import Future, wait
from pathlib import Path

# Where faster-whisper gets each model, and the size of the files it needs, in bytes.
_WHISPER = {
    "tiny": ("Systran/faster-whisper-tiny", 78_203_619),
    "base": ("Systran/faster-whisper-base", 147_882_941),
    "small": ("Systran/faster-whisper-small", 486_212_372),
    "medium": ("Systran/faster-whisper-medium", 1_530_571_735),
    "large-v3": ("Systran/faster-whisper-large-v3", 3_090_835_702),
    "turbo": ("mobiuslabsgmbh/faster-whisper-large-v3-turbo", 1_621_665_983),
}
_WHISPER_FILES = ("config.json", "model.bin", "tokenizer.json", "vocabulary.*")
_LARGE_FILES = ("preprocessor_config.json",)  # Only the large models have it.
WHISPER_MODELS = tuple(_WHISPER)
WHISPER_DEVICES = ("cpu", "cuda", "mps")

_POLL_SECONDS = 0.1
_STOP_SECONDS = 2
# Loading a model can take minutes the first time. After that, allow about four times
# the length of a 16 kHz mono recording, since large models are slow without a GPU.
_HEX_BASE_SECONDS = 300
_HEX_BYTES_PER_SECOND = 8_000
# Whisper has 448 tokens per 30-second window for the vocabulary and the transcript
# together, so a long vocabulary would cut off the text.
_MAX_VOCABULARY_CHARS = 400
_MAX_ERROR_CHARS = 300

_log = logging.getLogger(__name__)
_whisper_lock = threading.Lock()
_launch_lock = threading.Lock()
# The model in use, or being loaded, and its (size, device).
_whisper: tuple[tuple[str, str] | None, Future] = (None, Future())
_download_locks = {size: threading.Lock() for size in _WHISPER}
_downloads: dict[str, type] = {}  # The meter of each model being downloaded.


class LocalTranscriptionError(RuntimeError):
    """A message that is safe to show to the user."""


class TranscriptionCancelled(Exception):
    """The caller set ``cancel``. This is not a failure to report."""


def find_hex() -> str | None:
    """Return the absolute path of the installed Hex CLI, or None.

    Looks where Hex installs itself, then on PATH. Relative PATH entries are skipped so
    that a program in the current directory is never run.
    """
    # hex.com is the console program; hex.exe beside it is the app.
    names = ("hex.com", "hex.exe") if sys.platform == "win32" else ("hex",)
    path = os.environ.get("PATH", "").split(os.pathsep)
    for folder in [*_hex_folders(), *(entry.strip('"') for entry in path)]:
        if not os.path.isabs(folder):
            continue
        for name in names:
            candidate = os.path.join(folder, name)
            if (
                os.path.isfile(candidate)
                and os.access(candidate, os.X_OK)
                and _same_case(folder, name)
            ):
                return candidate
    return None


def _hex_folders() -> list[str]:
    home = os.path.expanduser("~")
    if sys.platform == "win32":
        return [os.path.join(os.environ.get("APPDATA", ""), "hex", "bin")]
    if sys.platform == "darwin":
        return [
            "/Applications/Hex.app/Contents/MacOS",
            f"{home}/Applications/Hex.app/Contents/MacOS",
        ]
    # Apps started from a Linux desktop often lack the per-user folders on PATH.
    return [
        f"{home}/.local/bin",
        f"{home}/.nix-profile/bin",
        "/usr/local/bin",
        "/usr/bin",
        "/run/current-system/sw/bin",
        "/home/linuxbrew/.linuxbrew/bin",
    ]


def _same_case(folder: str, name: str) -> bool:
    """Tell the CLI from an unrelated Hex.app whose GUI binary is ``Hex``.

    Mac disks usually ignore case, so opening ``hex`` would launch that app.
    """
    if sys.platform != "darwin":
        return True
    try:
        return name in os.listdir(folder)
    except OSError:
        return False


def transcribe_hex(audio: bytes, *, model: str, language: str, cancel: threading.Event) -> str:
    """Transcribe a WAV or MP3 recording with the installed Hex.

    A blank ``model`` or ``language`` uses the one selected in Hex. Returns "" when Hex
    hears no speech. Hex never downloads a model here: it reports the missing one.
    Raises LocalTranscriptionError, or TranscriptionCancelled soon after ``cancel``.
    """
    suffix = _audio_suffix(audio)
    executable = find_hex()
    if executable is None:
        raise LocalTranscriptionError(
            "Hex is not installed. Install it or choose another recognizer."
        )
    _check(cancel)

    try:
        with _private_file(audio, suffix) as path:
            command = [executable, "transcribe", "--json"]
            if model.strip():
                command.append(f"--model={model.strip()}")
            if language.strip():
                command.append(f"--language={language.strip()}")
            timeout = _HEX_BASE_SECONDS + len(audio) / _HEX_BYTES_PER_SECOND
            code, output = _run([*command, path], timeout, cancel)
            return _hex_text(code, output, path)
    except (OSError, ValueError) as error:  # ValueError: a null byte in an argument
        raise LocalTranscriptionError(f"Could not run Hex: {_clean(error)}") from error


def _hex_text(code: int, output: bytes, path: str) -> str:
    try:
        reply = json.loads(output)
    except ValueError:
        reply = None
    if not isinstance(reply, dict):
        reply = {}
    if code == 0 and isinstance(reply.get("text"), str):
        return reply["text"].strip()
    if reply.get("code") == "no-speech":
        return ""
    if code == 2:  # The command line was not understood.
        raise LocalTranscriptionError(
            "This version of Hex cannot transcribe recordings. Update Hex and try again."
        )
    # Only the reply's own message is shown. stderr can hold anything.
    message = reply.get("message")
    if isinstance(message, str) and message.strip():
        message = message.replace(path, "the recording")
        message = message.replace(os.path.basename(path), "the recording")
        raise LocalTranscriptionError(f"Hex: {_clean(message)}")
    raise LocalTranscriptionError(f"Hex could not transcribe (exit code {code}).")


@contextlib.contextmanager
def _external_loader() -> Iterator[None]:
    """Keep the frozen app's private DLL directory out of the Hex child process."""
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        yield
        return
    with _launch_lock:
        set_directory = ctypes.windll.kernel32.SetDllDirectoryW
        if not set_directory(None):
            raise OSError("Windows could not reset the library path for Hex.")
        try:
            yield
        finally:
            set_directory(sys._MEIPASS)


def _run(command: list[str], timeout: float, cancel: threading.Event) -> tuple[int, bytes]:
    """Return the exit code and stdout, stopping the program on cancel or timeout."""
    environment = dict(os.environ)
    environment.pop("ELEVENLABS_API_KEY", None)
    environment.pop("SIXTYDB_API_KEY", None)
    if getattr(sys, "frozen", False):  # PyInstaller points this at its own libraries.
        original = environment.pop("LD_LIBRARY_PATH_ORIG", None)
        environment.pop("LD_LIBRARY_PATH", None)
        if original is not None:
            environment["LD_LIBRARY_PATH"] = original

    deadline = time.monotonic() + timeout
    with _external_loader():
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=os.path.dirname(command[0]),  # Windows also loads DLLs from the cwd.
            env=environment,
            start_new_session=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    with process:
        try:
            while True:
                try:
                    output, _ = process.communicate(timeout=_POLL_SECONDS)
                    return process.returncode, output
                except subprocess.TimeoutExpired:
                    _check(cancel)
                    if time.monotonic() > deadline:
                        raise LocalTranscriptionError(
                            "Hex took too long to transcribe the recording."
                        ) from None
        finally:
            if process.poll() is None:
                _stop(process)


def _stop(process: subprocess.Popen) -> None:
    """Stop Hex and the private service it starts when the Hex app is not running."""
    if sys.platform == "win32":
        system = os.environ.get("SystemRoot", r"C:\Windows")
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run(
                [
                    os.path.join(system, "System32", "taskkill.exe"),
                    *("/T", "/F", "/PID", str(process.pid)),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
    else:
        # Ctrl-C is how Hex documents ending both. The kill catches anything left.
        # PermissionError is how macOS reports a group that has only just exited.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGINT)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(_STOP_SECONDS)
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
    process.kill()


@contextlib.contextmanager
def _private_file(audio: bytes, suffix: str) -> Iterator[str]:
    """Hold ``audio`` in a folder only this user can open, deleted on the way out."""
    folder = tempfile.mkdtemp(prefix="s4ts-")
    try:
        path = os.path.join(folder, "recording" + suffix)
        with open(path, "wb") as file:
            file.write(audio)
        yield path
    finally:
        # Windows refuses to delete a file until the last program closes it.
        for _ in range(20):
            shutil.rmtree(folder, ignore_errors=True)
            if not os.path.exists(folder):
                break
            time.sleep(_POLL_SECONDS)
        else:
            _log.warning("Could not delete the temporary recording in %s", folder)


def transcribe_whisper(
    audio: bytes,
    *,
    model: str,
    language: str,
    vocabulary: list[str],
    device: str,
    cancel: threading.Event,
) -> str:
    """Transcribe a WAV or MP3 recording of any length with faster-whisper.

    ``model`` defaults to "base" and a blank ``language`` detects
    it. ``device`` is "cpu", "cuda" or "mps". The model stays loaded for the next call. Its
    weights are downloaded the first time, and that goes on after a cancel so the next
    call can use them. Raises LocalTranscriptionError, or TranscriptionCancelled after
    ``cancel``: at once while loading, otherwise at the next piece of text.
    """
    _audio_suffix(audio)
    whisper = prepare_whisper(model, device, cancel)

    pieces = []
    try:
        segments, _ = whisper.transcribe(
            io.BytesIO(audio),
            language=language.strip() or None,
            hotwords=_hotwords(vocabulary),
            # Carried-over text would share the token limit described above.
            condition_on_previous_text=False,
        )
        _check(cancel)
        for segment in segments:  # Each step transcribes more of the recording.
            _check(cancel)
            pieces.append(segment.text)
    except TranscriptionCancelled:
        raise
    except Exception as error:
        raise LocalTranscriptionError(f"Whisper could not transcribe: {_clean(error)}") from error
    _check(cancel)
    return "".join(pieces).strip()


def _hotwords(vocabulary: list[str]) -> str | None:
    """Join the terms Whisper should expect, dropping those past the limit."""
    text = ""
    for term in vocabulary:
        term = " ".join(term.split())
        longer = f"{text}, {term}" if text else term
        if term and len(longer) <= _MAX_VOCABULARY_CHARS:
            text = longer
    return text or None


def prepare_whisper(model: str, device: str, cancel: threading.Event):
    """Return the cached model, or load it on a thread so that cancel works."""
    global _whisper
    size, device = model.strip() or "base", device.strip() or "cpu"
    if size not in WHISPER_MODELS:
        raise LocalTranscriptionError(f"Choose a Whisper model from: {', '.join(WHISPER_MODELS)}.")
    if device not in WHISPER_DEVICES:
        raise LocalTranscriptionError(
            f"Choose a Whisper device from: {', '.join(WHISPER_DEVICES)}."
        )
    _check(cancel)
    with _whisper_lock:
        key, loading = _whisper
        failed = loading.done() and loading.exception() is not None
        if key != (size, device) or failed:
            loading = Future()
            _whisper = (size, device), loading
            threading.Thread(target=_fill, args=(loading, size, device), daemon=True).start()
    while not loading.done():
        _check(cancel)
        wait([loading], timeout=_POLL_SECONDS)
    return loading.result()


def _fill(loading: Future, size: str, device: str) -> None:
    try:
        loading.set_result(_open_whisper(size, device))
    except BaseException as error:  # noqa: BLE001 - callers wait for either result
        loading.set_exception(error)


def _open_whisper(size: str, device: str):
    try:
        import faster_whisper
    except Exception as error:
        raise LocalTranscriptionError(
            f"Whisper needs the optional faster-whisper package: {_clean(error)}"
        ) from error
    try:
        folder = _whisper_folder(size)
    except Exception as error:
        # A lost connection has many names, depending on what was being fetched. Only the
        # disk's errors have a number.
        lost = isinstance(error, ConnectionError | TimeoutError)
        if isinstance(error, OSError) and error.errno and not lost:
            reason = f": {_clean(error.strerror)}."
        else:
            reason = ". Check your internet connection and free disk space, then try again."
        raise LocalTranscriptionError(
            f"Could not download the Whisper {size} model{reason}"
        ) from error
    try:
        return faster_whisper.WhisperModel(
            folder,
            device=device,
            compute_type="int8" if device == "cpu" else "auto",
        )
    except Exception as error:
        raise LocalTranscriptionError(
            f"Could not start Whisper {size} on {device}: {_clean(error)}"
        ) from error


def whisper_size(model: str) -> int:
    """The size of a model's download in bytes."""
    return _WHISPER[model][1]


def whisper_started(model: str, device: str) -> bool:
    """Whether a model is in memory, ready for the next recording."""
    key, loading = _whisper
    return key == (model, device) and loading.done() and loading.exception() is None


def whisper_downloaded(model: str) -> bool:
    """Is the whole model on this computer? Only looks at the disk."""
    return _saved_whisper(model) is not None


def whisper_progress(model: str) -> float | None:
    """How much of a download is done, from 0 to 1, or None if there is none going on."""
    meter = _downloads.get(model)
    return None if meter is None else min(1.0, meter.received / whisper_size(model))


def _saved_whisper(size: str) -> str | None:
    """Return the folder of a model that is complete on this computer, or None."""
    if size not in _WHISPER:
        return None
    try:
        from huggingface_hub import constants

        name = "models--" + _WHISPER[size][0].replace("/", "--")
        cache = Path(constants.HF_HUB_CACHE, name)
        folder = cache / "snapshots" / (cache / "refs" / "main").read_text("utf-8").strip()
        # An interrupted download leaves a folder without some of these.
        wanted = _WHISPER_FILES + (_LARGE_FILES if size in {"large-v3", "turbo"} else ())
        if all(any(path.is_file() for path in folder.glob(file)) for file in wanted):
            return str(folder)
    except (ImportError, OSError, ValueError):
        pass
    return None


def _whisper_folder(size: str) -> str:
    """Return the model's folder, going online only when it is not already complete.

    WhisperModel("base") would instead open a folder named "base" in the current
    directory, and contact Hugging Face on every start.
    """
    with _download_locks[size]:  # Chosen again while it downloads: wait for that download.
        if folder := _saved_whisper(size):
            return folder
        import huggingface_hub

        _downloads[size] = meter = _meter()
        try:
            return huggingface_hub.snapshot_download(
                _WHISPER[size][0],
                allow_patterns=[*_WHISPER_FILES, *_LARGE_FILES],
                tqdm_class=meter,
            )
        finally:
            del _downloads[size]


def _meter() -> type:
    """A progress bar for Hugging Face that shows nothing and counts the bytes received.

    The files on disk can't tell: some downloads are written only at the end.
    """
    from tqdm.auto import tqdm

    class Meter(tqdm):
        received = 0

        def __init__(self, *args, **options):
            super().__init__(*args, **options | {"disable": True})
            self.counted = 0 if options.get("unit") == "B" else None  # Others count files.

        def update(self, n=1):
            # The same bytes are counted as they arrive and again as they are written.
            if self.counted is not None:
                self.counted += n or 0
                Meter.received = max(Meter.received, self.counted)

    return Meter


def _audio_suffix(audio: bytes) -> str:
    if audio[:4] == b"RIFF" and audio[8:12] == b"WAVE":
        return ".wav"
    if audio[:3] == b"ID3" or (audio[:1] == b"\xff" and audio[1:2] >= b"\xe0"):
        return ".mp3"
    raise LocalTranscriptionError("The recording is empty or is not WAV or MP3 audio.")


def _check(cancel: threading.Event) -> None:
    if cancel.is_set():
        raise TranscriptionCancelled


def _clean(text: object) -> str:
    """Make a program's message fit to display: one short line, no control characters."""
    line = "".join(char if char.isprintable() else " " for char in str(text))
    return " ".join(line.split())[:_MAX_ERROR_CHARS]
