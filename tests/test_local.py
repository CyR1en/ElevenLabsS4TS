import errno
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import types
import wave
from concurrent.futures import Future
from fnmatch import fnmatch
from pathlib import Path

import huggingface_hub
import pytest
from huggingface_hub.errors import LocalEntryNotFoundError

from s4ts import local

posix_only = pytest.mark.skipif(
    sys.platform == "win32", reason="the fake Hex is a script with a #! line"
)


def make_wav(seconds=0.1):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(b"\x01\x02" * int(16000 * seconds))
    return buffer.getvalue()


WAV = make_wav()
MP3 = b"ID3\x04" + bytes(100)


@pytest.fixture
def cancel():
    return threading.Event()


@pytest.fixture(autouse=True)
def temp(tmp_path, monkeypatch):
    """Send temporary recordings to a folder the tests can inspect."""
    folder = tmp_path / "temp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


def executable(path, text="#!/bin/sh\n"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)
    return path


# find_hex


@pytest.fixture
def hex_name(monkeypatch):
    monkeypatch.setattr(local, "_hex_folders", list)
    monkeypatch.setenv("PATH", "")
    return "hex.com" if sys.platform == "win32" else "hex"


def test_find_hex_prefers_the_install_folder_to_path(tmp_path, monkeypatch, hex_name):
    installed = executable(tmp_path / "installed" / hex_name)
    on_path = executable(tmp_path / "bin" / hex_name)
    monkeypatch.setenv("PATH", str(on_path.parent))
    assert local.find_hex() == str(on_path)
    monkeypatch.setattr(local, "_hex_folders", lambda: [str(installed.parent)])
    assert local.find_hex() == str(installed)


def test_find_hex_never_uses_the_current_directory(tmp_path, monkeypatch, hex_name):
    executable(tmp_path / hex_name)
    executable(tmp_path / "bin" / hex_name)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", os.pathsep.join(["", ".", "bin", "./bin"]))
    assert local.find_hex() is None


@posix_only
def test_find_hex_skips_files_that_cannot_run(tmp_path, monkeypatch, hex_name):
    executable(tmp_path / "a" / hex_name).chmod(0o644)
    (tmp_path / "b" / hex_name).mkdir(parents=True)
    monkeypatch.setenv("PATH", f"{tmp_path / 'a'}{os.pathsep}{tmp_path / 'b'}")
    assert local.find_hex() is None


@pytest.mark.skipif(sys.platform != "darwin", reason="Mac disks ignore case")
def test_find_hex_ignores_a_gui_app_named_hex(tmp_path, monkeypatch, hex_name):
    executable(tmp_path / "Hex")
    monkeypatch.setenv("PATH", str(tmp_path))
    assert local.find_hex() is None


@pytest.mark.parametrize(
    ("platform", "expected"),
    [
        ("darwin", "/Applications/Hex.app/Contents/MacOS"),
        ("linux", "/home/me/.local/bin"),
        ("win32", os.path.join("/home/me/AppData", "hex", "bin")),
    ],
)
def test_install_folders(monkeypatch, platform, expected):
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(os.path, "expanduser", lambda _: "/home/me")
    monkeypatch.setenv("APPDATA", "/home/me/AppData")
    assert local._hex_folders()[0] == expected


# transcribe_hex


@pytest.fixture
def fake_hex(tmp_path, monkeypatch):
    """Install a Python script as Hex. It sees the recording's path as ``path``."""

    def install(body):
        script = executable(
            tmp_path / "app" / "hex",
            f"#!{sys.executable}\n"
            "import json, os, signal, subprocess, sys, time\n"
            "path = sys.argv[-1]\n"
            f"here = {str(tmp_path)!r}\n"
            "def reply(status=0, /, **fields):\n"
            "    print(json.dumps(fields))\n"
            "    sys.exit(status)\n"
            f"{body}\n",
        )
        monkeypatch.setattr(local, "find_hex", lambda: str(script))

    return install


def run_hex(cancel, audio=WAV, model="", language=""):
    return local.transcribe_hex(audio, model=model, language=language, cancel=cancel)


@posix_only
@pytest.mark.parametrize(("audio", "suffix"), [(WAV, ".wav"), (MP3, ".mp3")])
def test_hex_reads_a_private_copy_that_is_then_deleted(
    fake_hex, cancel, tmp_path, temp, audio, suffix
):
    fake_hex(
        "import shutil; shutil.copy(path, here + '/seen')\n"
        "mode = os.stat(os.path.dirname(path)).st_mode\n"
        "json.dump([sys.argv[1:], mode, sys.stdin.read()], open(here + '/log', 'w'))\n"
        "reply(status='transcript', text=' h\\u00e9llo \\n')"
    )
    assert run_hex(cancel, audio) == "héllo"
    arguments, mode, stdin = json.loads((tmp_path / "log").read_text())
    assert arguments[:-1] == ["transcribe", "--json"]
    assert arguments[-1].endswith(suffix)
    assert stat.S_IMODE(mode) == 0o700
    assert stdin == ""
    assert (tmp_path / "seen").read_bytes() == audio
    assert list(temp.iterdir()) == []


@posix_only
def test_hex_gets_the_model_and_language(fake_hex, cancel):
    fake_hex("reply(text=' '.join(sys.argv[2:-1]))")
    text = run_hex(cancel, model=" --help ", language="en")
    assert text == "--json --model=--help --language=en"


@posix_only
def test_hex_handles_more_output_than_a_pipe_holds(fake_hex, cancel):
    fake_hex("sys.stderr.write('e' * 300_000); reply(text='word ' * 100_000)")
    assert len(run_hex(cancel).split()) == 100_000


@posix_only
def test_hex_without_speech_returns_nothing(fake_hex, cancel):
    fake_hex("reply(4, status='error', code='no-speech', message='no speech')")
    assert run_hex(cancel) == ""


@posix_only
@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            "reply(1, code='x', message=f'bad\\x1b\\n {path}: \\u202eno')",
            "Hex: bad the recording: no",
        ),
        ("reply(1, code='x', message='m' * 5000)", "Hex: " + "m" * 300),
        (
            "sys.stderr.write('secret'); sys.exit(1)",
            "Hex could not transcribe (exit code 1).",
        ),
        ("reply(0, text=None)", "Hex could not transcribe (exit code 0)."),
        ("print('[1]')", "Hex could not transcribe (exit code 0)."),
        (
            "sys.stderr.write('secret'); sys.exit(2)",
            "This version of Hex cannot transcribe recordings. Update Hex and try again.",
        ),
    ],
)
def test_hex_errors_are_safe_to_show(fake_hex, cancel, temp, body, expected):
    fake_hex(body)
    with pytest.raises(local.LocalTranscriptionError) as caught:
        run_hex(cancel)
    assert str(caught.value) == expected
    assert list(temp.iterdir()) == []


# Starts a child that, like Hex's private service, would outlive a killed parent.
SERVICE = (
    "child = subprocess.Popen(['/bin/sleep', '60'])\n"
    "open(here + '/pid.part', 'w').write(str(child.pid))\n"
    "os.rename(here + '/pid.part', here + '/pid')\n"
)


def child_pid(tmp_path):
    deadline = time.monotonic() + 10
    while not (tmp_path / "pid").exists():
        assert time.monotonic() < deadline
        time.sleep(0.01)
    return int((tmp_path / "pid").read_text())


def assert_gone(pid):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.01)
    pytest.fail("the child process is still running")


@posix_only
@pytest.mark.parametrize("ignore", ["", "signal.signal(signal.SIGINT, signal.SIG_IGN)"])
def test_hex_cancel_stops_every_process(fake_hex, cancel, tmp_path, temp, monkeypatch, ignore):
    monkeypatch.setattr(local, "_STOP_SECONDS", 0.2)
    fake_hex(f"{ignore}\n{SERVICE}time.sleep(60)")

    def cancel_once_started():
        child_pid(tmp_path)
        cancel.set()

    threading.Thread(target=cancel_once_started).start()
    started = time.monotonic()
    with pytest.raises(local.TranscriptionCancelled):
        run_hex(cancel)
    assert time.monotonic() - started < 15
    assert_gone(child_pid(tmp_path))
    assert list(temp.iterdir()) == []


@posix_only
def test_hex_timeout_stops_it(fake_hex, cancel, temp, monkeypatch):
    monkeypatch.setattr(local, "_HEX_BASE_SECONDS", 0)
    fake_hex("time.sleep(60)")
    with pytest.raises(local.LocalTranscriptionError, match="took too long"):
        run_hex(cancel)
    assert list(temp.iterdir()) == []


def test_hex_already_cancelled_starts_nothing(monkeypatch, cancel, temp):
    monkeypatch.setattr(local, "find_hex", lambda: "/nonexistent/hex")
    cancel.set()
    with pytest.raises(local.TranscriptionCancelled):
        run_hex(cancel)
    assert list(temp.iterdir()) == []


def test_hex_that_cannot_start(monkeypatch, cancel, temp):
    monkeypatch.setattr(local, "find_hex", lambda: "/nonexistent/hex")
    with pytest.raises(local.LocalTranscriptionError, match="Could not run Hex"):
        run_hex(cancel)
    assert list(temp.iterdir()) == []


def test_hex_not_installed(monkeypatch, cancel):
    monkeypatch.setattr(local, "find_hex", lambda: None)
    with pytest.raises(local.LocalTranscriptionError, match="not installed"):
        run_hex(cancel)


@pytest.mark.parametrize("audio", [b"", b"RIFF", b"fLaC" + bytes(50)])
def test_unknown_audio_is_refused(cancel, audio):
    with pytest.raises(local.LocalTranscriptionError, match="WAV or MP3"):
        run_hex(cancel, audio)
    with pytest.raises(local.LocalTranscriptionError, match="WAV or MP3"):
        run_whisper(cancel, audio)


# transcribe_whisper


FILES = ["config.json", "model.bin", "tokenizer.json", "vocabulary.txt"]


class FakeWhisper(types.ModuleType):
    """Stands in for the faster_whisper package, and for the site its models come from."""

    def __init__(self, cache):
        super().__init__("faster_whisper")
        self.cache = cache
        self.opened = []
        self.calls = []
        self.downloads = []
        self.segments = lambda: iter([" Hello", " world."])
        self.ready = threading.Event()
        self.ready.set()
        self.report = lambda meter: None

    def folder(self, repo):
        return self.cache / f"models--{repo.replace('/', '--')}"

    def download(self, repo, *, allow_patterns, tqdm_class):
        self.downloads.append(repo.partition("faster-whisper-")[2])
        self.report(tqdm_class)
        snapshot = self.folder(repo) / "snapshots" / "1"
        snapshot.mkdir(parents=True, exist_ok=True)
        (self.folder(repo) / "refs").mkdir(exist_ok=True)
        (self.folder(repo) / "refs" / "main").write_text("1")
        for name in FILES + (["preprocessor_config.json"] if "large" in repo else []):
            assert any(fnmatch(name, pattern) for pattern in allow_patterns)
            (snapshot / name).touch()
        return str(snapshot)

    def WhisperModel(self, folder, **options):
        assert self.ready.wait(10)
        repo = Path(folder).parents[1].name
        self.opened.append((repo.partition("faster-whisper-")[2], options))
        return types.SimpleNamespace(transcribe=self.transcribe)

    def transcribe(self, audio, **options):
        self.calls.append((audio.read(), options))
        texts = self.segments()
        return (types.SimpleNamespace(text=text) for text in texts), None


@pytest.fixture
def whisper(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    cache.mkdir()
    fake = FakeWhisper(cache)
    monkeypatch.setitem(sys.modules, "faster_whisper", fake)
    monkeypatch.setattr(huggingface_hub, "snapshot_download", fake.download)
    monkeypatch.setattr(huggingface_hub.constants, "HF_HUB_CACHE", str(cache))
    monkeypatch.setattr(local, "_whisper", (None, Future()))
    return fake


def run_whisper(cancel, audio=WAV, **options):
    options = {
        "model": "",
        "language": "",
        "vocabulary": [],
        "device": "cpu",
        **options,
    }
    return local.transcribe_whisper(audio, cancel=cancel, **options)


def test_whisper_defaults(whisper, cancel, temp):
    assert run_whisper(cancel) == "Hello world."
    assert whisper.opened == [("base", {"device": "cpu", "compute_type": "int8"})]
    [(audio, options)] = whisper.calls
    assert audio == WAV
    assert options == {
        "language": None,
        "hotwords": None,
        "condition_on_previous_text": False,
    }
    assert list(temp.iterdir()) == []


def test_whisper_options(whisper, cancel):
    run_whisper(
        cancel,
        MP3,
        model="medium",
        language="de",
        vocabulary=["S4TS", " ", "Eleven\nLabs"],
        device="cuda",
    )
    assert whisper.opened == [("medium", {"device": "cuda", "compute_type": "auto"})]
    [(audio, options)] = whisper.calls
    assert audio == MP3
    assert options["language"] == "de"
    assert options["hotwords"] == "S4TS, Eleven Labs"


def test_whisper_vocabulary_leaves_room_for_the_text(whisper, cancel):
    run_whisper(cancel, vocabulary=["x" * 500, *["term"] * 500, "end"])
    hotwords = whisper.calls[0][1]["hotwords"]
    assert hotwords.startswith("term, term")
    assert len(hotwords) <= 400


def test_whisper_keeps_all_of_a_long_recording(whisper, cancel):
    whisper.segments = lambda: (f" {number}" for number in range(1000))
    assert run_whisper(cancel).split() == [str(number) for number in range(1000)]


def test_whisper_keeps_the_model_loaded(whisper, cancel):
    run_whisper(cancel)
    run_whisper(cancel, model="base")
    assert len(whisper.opened) == 1
    run_whisper(cancel, model="medium")
    assert [name for name, _ in whisper.opened] == ["base", "medium"]


@pytest.mark.parametrize("model", local.WHISPER_MODELS)
def test_whisper_downloads_only_an_incomplete_model(whisper, cancel, monkeypatch, model):
    assert not local.whisper_downloaded(model)
    run_whisper(cancel, model=model)
    assert local.whisper_downloaded(model)
    [name] = whisper.downloads
    for file in whisper.cache.glob("*/snapshots/1/*"):
        file.unlink()
        assert not local.whisper_downloaded(model), file.name
        file.touch()
    monkeypatch.setattr(local, "_whisper", (None, Future()))
    run_whisper(cancel, model=model)
    assert whisper.downloads == [name]


def test_whisper_models_are_the_ones_faster_whisper_downloads():
    code = (
        "from faster_whisper.utils import _MODELS; from s4ts import local; "
        "assert all(_MODELS[size] == local._WHISPER[size][0] for size in local.WHISPER_MODELS)"
    )
    root = Path(local.__file__).parents[1]
    subprocess.run([sys.executable, "-c", code], cwd=root, check=True)


def test_an_unknown_whisper_model_is_not_on_this_computer(whisper):
    assert not local.whisper_downloaded("../evil")
    assert local.whisper_progress("../evil") is None


def test_whisper_download_reports_how_far_it_is(whisper, cancel):
    seen = []

    def report(meter):
        def arrive(bar, share):
            bar.update(int(local.whisper_size("tiny") * share))
            seen.append(round(local.whisper_progress("tiny"), 2))

        files, written, received = meter(total=4), meter(unit="B"), meter(unit="B", total=0)
        files.update(4)
        for bar, share in ((received, 0.25), (received, 0.25), (written, 0.5), (written, 0.5)):
            arrive(bar, share)
        arrive(received, 9)  # More than expected must not become more than everything.

    whisper.report = report
    run_whisper(cancel, model="tiny")
    assert seen == [0.25, 0.5, 0.5, 1, 1]
    assert local.whisper_progress("tiny") is None


def test_whisper_going_back_to_a_model_joins_its_download(whisper, cancel):
    started, go = threading.Event(), threading.Event()

    def report(_):
        if whisper.downloads == ["base"]:
            started.set()
            assert go.wait(10)

    whisper.report = report
    first = threading.Thread(target=run_whisper, args=(threading.Event(),))
    first.start()
    assert started.wait(10)
    run_whisper(cancel, model="tiny")  # Another model doesn't have to wait.
    assert local.whisper_progress("base") == 0
    second = threading.Thread(target=run_whisper, args=(threading.Event(),))
    second.start()
    go.set()
    first.join(10)
    second.join(10)
    assert whisper.downloads == ["base", "tiny"]
    assert local.whisper_progress("base") is None


def test_whisper_tells_which_model_has_started(whisper, cancel, monkeypatch):
    assert not local.whisper_started("base", "cpu")
    run_whisper(cancel)
    assert local.whisper_started("base", "cpu") and not local.whisper_started("base", "cuda")

    def broken(*_, **__):
        raise RuntimeError("no CUDA")

    monkeypatch.setattr(whisper, "WhisperModel", broken)
    with pytest.raises(local.LocalTranscriptionError):
        run_whisper(cancel, device="cuda")
    assert not local.whisper_started("base", "cuda")


def test_whisper_progress_ends_with_a_failed_download(whisper, cancel, monkeypatch):
    def offline(_):
        raise ConnectionError("offline")

    whisper.report = offline
    with pytest.raises(local.LocalTranscriptionError, match="Could not download"):
        run_whisper(cancel)
    assert local.whisper_progress("base") is None
    assert not local.whisper_downloaded("base")


def test_whisper_cancel_while_loading_keeps_the_load(whisper, cancel):
    whisper.ready.clear()
    timer = threading.Timer(0.2, cancel.set)
    timer.start()
    started = time.monotonic()
    with pytest.raises(local.TranscriptionCancelled):
        run_whisper(cancel)
    assert time.monotonic() - started < 5
    whisper.ready.set()
    assert run_whisper(threading.Event()) == "Hello world."
    assert len(whisper.opened) == 1


def test_whisper_cancel_between_segments(whisper, cancel):
    produced = []

    def segments():
        for number in range(100):
            produced.append(number)
            if number == 2:
                cancel.set()
            yield " text"

    whisper.segments = segments
    with pytest.raises(local.TranscriptionCancelled):
        run_whisper(cancel)
    assert produced == [0, 1, 2]


def test_whisper_already_cancelled_loads_nothing(whisper, cancel):
    cancel.set()
    with pytest.raises(local.TranscriptionCancelled):
        run_whisper(cancel)
    assert whisper.opened == []


def test_whisper_retries_a_failed_load(whisper, cancel, monkeypatch):
    def broken(*_, **__):
        raise RuntimeError("no\nCUDA")

    with monkeypatch.context() as patch:
        patch.setattr(whisper, "WhisperModel", broken)
        with pytest.raises(local.LocalTranscriptionError, match="on cuda: no CUDA$"):
            run_whisper(cancel, device="cuda")
    assert run_whisper(cancel, device="cuda") == "Hello world."


def test_whisper_failures_are_reported(whisper, cancel, monkeypatch):
    def broken():
        raise ValueError("bad audio")
        yield

    whisper.segments = broken
    with pytest.raises(local.LocalTranscriptionError, match="transcribe: bad audio"):
        run_whisper(cancel)

    def full(*_, **__):
        raise OSError(errno.ENOSPC, "No space left on device", "/cache/blob")

    monkeypatch.setattr(huggingface_hub, "snapshot_download", full)
    with pytest.raises(local.LocalTranscriptionError, match="medium model: No space left on dev"):
        run_whisper(cancel, model="medium")


@pytest.mark.parametrize(
    "error",
    [
        LocalEntryNotFoundError("Got: ConnectError: [Errno 8]"),
        # What the library raises when the connection drops, and what its Xet part does.
        Exception("peer closed connection without sending complete message body [Errno 54]"),
        RuntimeError("Reqwest error: [Errno 61]"),
        ConnectionResetError(errno.ECONNRESET, "[Errno 54]"),
        TimeoutError(errno.ETIMEDOUT, "[Errno 60]"),
    ],
    ids=lambda error: type(error).__name__,
)
def test_whisper_without_a_connection_says_what_to_do(whisper, cancel, monkeypatch, error):
    def offline(*_, **__):
        raise error

    monkeypatch.setattr(huggingface_hub, "snapshot_download", offline)
    with pytest.raises(local.LocalTranscriptionError, match="internet connection") as caught:
        run_whisper(cancel)
    assert "Errno" not in str(caught.value)


def test_whisper_not_installed(whisper, cancel, monkeypatch):
    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    with pytest.raises(local.LocalTranscriptionError, match="optional faster-whisper"):
        run_whisper(cancel)


@pytest.mark.parametrize("options", [{"model": "../evil"}, {"device": "tpu"}])
def test_whisper_refuses_unknown_choices(whisper, cancel, options):
    with pytest.raises(local.LocalTranscriptionError, match="Choose a Whisper"):
        run_whisper(cancel, **options)
    assert whisper.opened == []


def test_importing_the_module_does_not_import_whisper():
    code = "import sys, s4ts.local; sys.exit('faster_whisper' in sys.modules)"
    root = Path(local.__file__).parents[1]
    subprocess.run([sys.executable, "-c", code], cwd=root, check=True)


def test_windows_bundled_launch_restores_library_path_on_failure(monkeypatch):
    import ctypes

    commands = []

    def set_directory(folder):
        commands.append(folder)
        return True

    fake = types.SimpleNamespace(kernel32=types.SimpleNamespace(SetDllDirectoryW=set_directory))
    monkeypatch.setattr(ctypes, "windll", fake, raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", r"C:\app\_internal", raising=False)
    with pytest.raises(OSError, match="launch"), local._external_loader():
        commands.append("launch")
        raise OSError("launch")
    assert commands == [None, "launch", sys._MEIPASS]


def test_preparing_apple_gpu_loads_once_and_no_audio_is_needed(whisper, cancel):
    local.prepare_whisper("base", "mps", cancel)
    assert whisper.opened == [("base", {"device": "mps", "compute_type": "auto"})]
    assert not whisper.calls
    assert run_whisper(cancel, device="mps") == "Hello world."
    assert len(whisper.opened) == 1
