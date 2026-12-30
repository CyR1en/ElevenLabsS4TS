import ctypes.util
import importlib.util
import io
import math
import sys
import threading
import time
import tracemalloc
from types import SimpleNamespace

import numpy as np
import pytest
import sounddevice
import soundfile as sf

from s4ts import audio

CORE, WASAPI, ALSA = "Core Audio", "Windows WASAPI", "ALSA"


class FakeStream:
    def __init__(self, backend, kind, **options):
        self.backend, self.kind, self.options = backend, kind, options
        self.channels = options["channels"]
        self.latency = backend.latency
        self.log = []
        self.played = []
        self.halt = threading.Event()
        self.thread = None

    def start(self):
        self.log.append("start")
        if self.backend.start_error:
            raise self.backend.start_error
        if self.kind == "output" and self.backend.blocks != 0:
            self.thread = threading.Thread(target=self.pump, daemon=True)
            self.thread.start()

    def pump(self):
        """Stand in for PortAudio's thread asking for output."""
        count = 0
        while not self.halt.is_set() and count != self.backend.blocks:
            count += 1
            block = np.full((512, self.channels), np.nan, np.float32)
            try:
                self.options["callback"](block, 512, None, None)
            except sounddevice.CallbackStop:
                self.played.append(block)
                break
            self.played.append(block)
            time.sleep(self.backend.pace)
        self.options["finished_callback"]()

    def feed(self, samples):
        """Deliver captured samples as PortAudio would, reusing its buffer."""
        block = np.asarray(samples, np.int16).reshape(-1, self.channels).copy()
        self.options["callback"](block, len(block), None, None)
        block[:] = 0

    def stop(self):
        self.log.append("stop")

    def abort(self):
        self.log.append("abort")
        self.halt.set()

    def close(self):
        self.log.append("close")
        self.halt.set()
        self.backend.live -= 1

    @property
    def output(self):
        return np.concatenate(self.played)


class FakeBackend:
    """The part of sounddevice that s4ts.audio uses."""

    PortAudioError = sounddevice.PortAudioError
    CallbackStop = sounddevice.CallbackStop

    def __init__(self):
        self.default = SimpleNamespace(hostapi=0)
        self.apis, self.table = [], []
        self.streams, self.attempts = [], []
        self.live = self.refreshes = 0
        self.accepts = lambda rate, channels: True
        self.start_error = None
        self.blocks = None  # Output blocks requested before the device dies.
        self.pace = 0
        self.latency = 0.1

    def setup(self, *entries, default_input=-1, default_output=-1):
        """Each entry is (host API, name, inputs, outputs, native rate)."""
        names = list(dict.fromkeys(entry[0] for entry in entries))
        self.table = [
            {
                "index": index,
                "name": name,
                "hostapi": names.index(api),
                "max_input_channels": inputs,
                "max_output_channels": outputs,
                "default_samplerate": float(rate),
            }
            for index, (api, name, inputs, outputs, rate) in enumerate(entries)
        ]
        self.apis = [
            {
                "name": name,
                "default_input_device": default_input,
                "default_output_device": default_output,
            }
            for name in names
        ]

    def query_devices(self, index=None):
        return self.table if index is None else self.table[index]

    def query_hostapis(self, index=None):
        return self.apis if index is None else self.apis[index]

    def _terminate(self):
        assert self.live == 0, "refreshing would kill an open stream"

    def _initialize(self):
        self.refreshes += 1

    def WasapiSettings(self, **options):
        return options

    def _stream(self, kind, options):
        self.attempts.append((options["samplerate"], options["channels"]))
        if not self.accepts(*self.attempts[-1]):
            raise sounddevice.PortAudioError("Invalid sample rate", -9997)
        self.live += 1
        self.streams.append(FakeStream(self, kind, **options))
        return self.streams[-1]

    def InputStream(self, **options):
        return self._stream("input", options)

    def OutputStream(self, **options):
        return self._stream("output", options)


@pytest.fixture(autouse=True)
def backend(monkeypatch):
    """Replace sounddevice everywhere, so no test can reach real hardware."""
    fake = FakeBackend()
    fake.setup(
        (CORE, "Mic", 1, 0, 48000),
        (CORE, "Speakers", 0, 2, 48000),
        (CORE, "Headset", 1, 2, 24000),
        default_input=0,
        default_output=1,
    )
    monkeypatch.setattr(audio, "sd", fake)
    monkeypatch.setattr(audio, "_live", 0)
    yield fake
    assert fake.live == audio._live == 0, "a stream was left open"


def tone(seconds, rate, channels=1, hertz=440, peak=0.5):
    wave = peak * np.sin(2 * np.pi * hertz * np.arange(int(seconds * rate)) / rate)
    return np.repeat(wave[:, None], channels, axis=1).astype(np.float32)


def pcm(*args, **kwargs):
    return (tone(*args, **kwargs) * 32767).astype(np.int16)


def encode(samples, rate, format="WAV"):
    buffer = io.BytesIO()
    sf.write(buffer, samples, rate, format=format)
    return buffer.getvalue()


def device_id(kind, label):
    return next(key for key, text in audio.devices(kind) if text == label)


def pitch(samples, rate):
    spectrum = np.abs(np.fft.rfft(samples))
    return np.argmax(spectrum) * rate / len(samples)


def fail_after(monkeypatch, stream, name):
    """Let a call do its work, then report an error, as for an unplugged device."""
    work = getattr(stream, name)

    def fail():
        work()
        raise sounddevice.PortAudioError("Unanticipated host error", -9999)

    monkeypatch.setattr(stream, name, fail)


def play(data, output_id="", volume=1.0, cancel=None):
    audio.play(data, output_id, volume, cancel or threading.Event())


# What only you should hear


@pytest.mark.parametrize("private", [True, False])
def test_a_sample_never_opens_a_cable(backend, private):
    """The system's output can change after it was looked at, such as during a download."""
    backend.setup(
        (CORE, "Headphones", 0, 2, 48000), (CORE, "BlackHole 2ch", 0, 2, 48000), default_output=1
    )
    clip = encode(tone(0.05, 48000), 48000)
    if not private:
        audio.play(clip, "", 1.0, threading.Event())
        assert len(backend.streams) == 1
        return
    with pytest.raises(RuntimeError, match="A call could hear this sample.*BlackHole 2ch"):
        audio.play(clip, "", 1.0, threading.Event(), private=True)
    assert not backend.attempts
    backend.apis[0]["default_output_device"] = 0
    audio.play(clip, "", 1.0, threading.Event(), private=True)
    assert [stream.options["device"] for stream in backend.streams] == [0]


# Devices


def test_devices_are_split_by_kind():
    assert [label for _, label in audio.devices("input")] == ["Mic", "Headset"]
    assert [label for _, label in audio.devices("output")] == ["Speakers", "Headset"]
    with pytest.raises(ValueError):
        audio.devices("both")


def test_ids_survive_reordering_and_open_the_same_device(backend):
    headset = device_id("output", "Headset")
    backend.setup(
        (CORE, "Headset", 1, 2, 24000),
        (CORE, "New", 0, 2, 48000),
        (CORE, "Speakers", 0, 2, 48000),
    )
    play(encode(tone(0.1, 24000), 24000), headset)
    assert backend.streams[0].options["device"] == 0


def test_twins_are_distinct_and_never_swapped(backend):
    twin = (CORE, "USB Mic", 1, 0, 48000)
    backend.setup(twin, twin)
    listed = audio.devices("input")
    assert [label for _, label in listed] == ["USB Mic (1)", "USB Mic (2)"]

    recorder = audio.Recorder()
    recorder.start(listed[1][0])
    assert backend.streams[0].options["device"] == 1
    recorder.cancel()

    backend.setup(twin)  # Which one is left is unknowable, so neither ID may match.
    for key, _ in listed:
        with pytest.raises(RuntimeError, match="not available: USB Mic"):
            recorder.start(key)


def test_windows_lists_and_defaults_to_wasapi_only(backend):
    backend.setup(
        ("MME", "Speakers (Realtek High Definiti", 0, 2, 44100),
        (WASAPI, "Speakers (Realtek High Definition Audio)", 0, 2, 48000),
        ("Windows WDM-KS", "Speakers", 0, 2, 48000),
        default_output=0,
    )
    backend.apis[1]["default_output_device"] = 1
    labels = [label for _, label in audio.devices("output")]
    assert labels == ["Speakers (Realtek High Definition Audio)"]
    play(encode(tone(0.1, 48000), 48000))
    assert backend.streams[0].options["device"] == 1
    assert backend.streams[0].options["extra_settings"] == {"auto_convert": True}


def test_com_is_initialised_once_per_thread_on_windows(monkeypatch):
    calls = []
    ole32 = SimpleNamespace(CoInitialize=lambda _: calls.append(threading.get_ident()))
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(ole32=ole32), raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(audio, "_com", threading.local())

    def use():
        for _ in range(3):
            audio.devices("input")

    use()
    worker = threading.Thread(target=use)
    worker.start()
    worker.join()
    assert calls == [threading.get_ident(), worker.ident]


def test_linux_labels_host_apis_and_ignores_card_numbers(backend):
    backend.setup((ALSA, "USB: - (hw:1,0)", 1, 0, 48000), ("JACK", "sys", 2, 0, 48000))
    before = audio.devices("input")
    assert [label for _, label in before] == ["USB: - (hw:1,0) - ALSA", "sys - JACK"]
    backend.setup((ALSA, "USB: - (hw:3,0)", 1, 0, 48000), ("JACK", "sys", 2, 0, 48000))
    assert [key for key, _ in audio.devices("input")] == [key for key, _ in before]


def test_device_table_refreshes_only_while_idle(backend):
    recorder = audio.Recorder()
    recorder.start("")
    count = backend.refreshes
    audio.devices("output")  # _terminate() asserts that nothing is open.
    assert backend.refreshes == count
    recorder.cancel()
    audio.devices("output")
    assert backend.refreshes == count + 1


def test_refresh_recovers_after_a_failed_one(backend, monkeypatch):
    def fail():
        raise sounddevice.PortAudioError("PortAudio not initialized", -10000)

    monkeypatch.setattr(backend, "_terminate", fail)
    assert audio.devices("input")
    monkeypatch.setattr(backend, "_initialize", fail)
    with pytest.raises(RuntimeError, match="audio service"):
        audio.devices("input")


@pytest.mark.parametrize(
    ("error", "message"),
    [
        ("OSError('PortAudio library not found')", "libportaudio2"),
        ("PortAudioError('Error initializing PortAudio')", "audio service"),
    ],
)
def test_failed_audio_start_is_explained_and_retried(
    backend, monkeypatch, tmp_path, error, message
):
    broken = f"class PortAudioError(Exception): pass\nraise {error}\n"
    (tmp_path / "sounddevice.py").write_text(broken)
    monkeypatch.syspath_prepend(tmp_path)
    monkeypatch.delitem(sys.modules, "sounddevice")
    spec = importlib.util.find_spec("s4ts.audio")
    fresh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fresh)  # As at launch: this must not raise.
    assert fresh.sd is None  # s4ts.selftest relies on this.

    clip = encode(tone(0.1, 48000), 48000)
    for call in (
        lambda: fresh.devices("input"),
        lambda: fresh.Recorder().start(""),
        lambda: fresh.play(clip, "", 1.0, threading.Event()),
    ):
        with pytest.raises(RuntimeError, match=message):
            call()

    monkeypatch.setitem(sys.modules, "sounddevice", backend)
    assert [label for _, label in fresh.devices("input")] == ["Mic", "Headset"]
    assert fresh.sd is backend


def test_the_packaged_app_finds_the_portaudio_it_brings(monkeypatch, tmp_path):
    """On Linux only: elsewhere sounddevice brings the library itself."""
    asked = "from ctypes.util import find_library\nfound = find_library('portaudio')\n"
    package, modules = tmp_path / "package", tmp_path / "modules"
    package.mkdir()
    modules.mkdir()
    (modules / "sounddevice.py").write_text(asked + "other = find_library('asound')\n")
    monkeypatch.syspath_prepend(modules)
    monkeypatch.setattr(ctypes.util, "find_library", system := lambda name: f"system {name}")
    monkeypatch.setattr(audio, "sd", None)

    def found():
        monkeypatch.delitem(sys.modules, "sounddevice", raising=False)
        audio._load()
        assert ctypes.util.find_library is system
        return audio.sd.found, audio.sd.other

    assert found() == ("system portaudio", "system asound")
    monkeypatch.setattr(sys, "_MEIPASS", str(package), raising=False)
    assert found() == ("system portaudio", "system asound")
    (package / "libportaudio.so.2").touch()
    assert found() == (str(package / "libportaudio.so.2"), "system asound")


# Recording


def test_recorder_returns_native_rate_mono_wav_and_is_reusable(backend):
    recorder = audio.Recorder()
    for key, rate in (("", 48000), (device_id("input", "Headset"), 24000)):
        recorder.start(key)
        stream = backend.streams[-1]
        clip = pcm(0.5, rate)
        for part in np.array_split(clip, 7):
            stream.feed(part)
        wav = recorder.stop()
        assert stream.log == ["start", "stop", "close"]
        info = sf.info(io.BytesIO(wav))
        assert (info.format, info.subtype) == ("WAV", "PCM_16")
        samples, got = sf.read(io.BytesIO(wav), dtype="int16", always_2d=True)
        assert got == rate
        np.testing.assert_array_equal(samples, clip)


def test_recorder_falls_back_to_a_supported_format_and_downmixes(backend):
    backend.setup((CORE, "Desk", 2, 0, 96000), default_input=0)
    backend.accepts = lambda rate, channels: (rate, channels) == (44100, 2)
    recorder = audio.Recorder()
    recorder.start("")
    assert backend.attempts[0] == (96000, 1)
    left = pcm(0.5, 44100)
    backend.streams[0].feed(np.hstack([left, np.zeros_like(left)]))
    samples, rate = sf.read(io.BytesIO(recorder.stop()), dtype="int16")
    assert (rate, samples.ndim) == (44100, 1)
    np.testing.assert_allclose(samples, left[:, 0] / 2, atol=1)


def test_level_tracks_loudness_and_resets(backend):
    recorder = audio.Recorder()
    assert recorder.level == 0
    recorder.start("")
    levels = []
    for peak in (0, 0.01, 0.1, 1):
        backend.streams[0].feed(pcm(0.05, 48000, peak=peak))
        levels.append(recorder.level)
    assert levels[0] == 0 and levels == sorted(set(levels)) and 0.9 < levels[-1] <= 1
    assert type(recorder.level) is float
    recorder.cancel()
    assert recorder.level == 0


def test_recording_memory_is_capped(backend, monkeypatch):
    monkeypatch.setattr(audio, "MAX_SECONDS", 1)
    recorder = audio.Recorder()
    recorder.start("")
    for _ in range(5):
        backend.streams[0].feed(pcm(0.3, 48000))
    assert sum(map(len, recorder._chunks)) == 48000
    assert sf.info(io.BytesIO(recorder.stop())).frames == 48000


@pytest.mark.parametrize(
    ("clip", "message"),
    [
        (None, "sent no audio"),
        (pcm(0.1, 48000), "too short"),
        (np.zeros(48000), "silent"),
        (np.full(48000, 3000), "silent"),  # A DC offset is not sound.
    ],
)
def test_unusable_clips_are_rejected_and_closed(backend, clip, message):
    recorder = audio.Recorder()
    recorder.start("")
    if clip is not None:
        backend.streams[0].feed(clip)
    with pytest.raises(RuntimeError, match=message):
        recorder.stop()
    assert backend.streams[0].log[-1] == "close"
    recorder.start("")
    recorder.cancel()


def test_cancel_is_idempotent_and_discards(backend):
    recorder = audio.Recorder()
    recorder.cancel()
    recorder.start("")
    old = backend.streams[0]
    old.feed(pcm(1, 48000))
    recorder.cancel()
    recorder.cancel()
    assert old.log == ["start", "abort", "close"]
    with pytest.raises(RuntimeError, match="No recording"):
        recorder.stop()

    recorder.start("")
    old.feed(pcm(1, 48000))  # A late callback must not leak into the next clip.
    with pytest.raises(RuntimeError, match="sent no audio"):
        recorder.stop()


@pytest.mark.parametrize("broken", [("stop",), ("close",), ("stop", "close")])
def test_a_microphone_that_vanishes_keeps_what_it_heard(backend, monkeypatch, broken):
    recorder = audio.Recorder()
    recorder.start("")
    stream = backend.streams[0]
    clip = pcm(0.5, 48000)
    stream.feed(clip)
    for name in broken:
        fail_after(monkeypatch, stream, name)
    samples, _ = sf.read(io.BytesIO(recorder.stop()), dtype="int16", always_2d=True)
    np.testing.assert_array_equal(samples, clip)
    assert stream.log[-1] == "close" and recorder.level == 0
    recorder.start("")
    recorder.cancel()


def test_a_microphone_that_vanishes_can_be_cancelled(backend, monkeypatch):
    recorder = audio.Recorder()
    recorder.start("")
    for name in ("abort", "close"):
        fail_after(monkeypatch, backend.streams[0], name)
    recorder.cancel()
    recorder.start("")
    recorder.cancel()


def test_second_start_leaves_the_first_recording_alone(backend):
    recorder = audio.Recorder()
    recorder.start("")
    with pytest.raises(RuntimeError, match="already"):
        recorder.start("")
    backend.streams[0].feed(pcm(0.5, 48000))
    assert recorder.stop()


def test_recorder_open_and_start_failures(backend):
    recorder = audio.Recorder()
    backend.accepts = lambda rate, channels: False
    with pytest.raises(RuntimeError, match="could not be opened: Mic"):
        recorder.start("")
    backend.accepts = lambda rate, channels: True
    backend.start_error = sounddevice.PortAudioError("Unanticipated host error", -9999)
    with pytest.raises(RuntimeError, match="could not be started"):
        recorder.start("")
    assert backend.streams[0].log == ["start", "close"]
    backend.start_error = None
    recorder.start("")
    recorder.cancel()


# Playback


@pytest.mark.parametrize("format", ["WAV", "MP3"])
def test_play_resamples_to_native_format(backend, format):
    play(encode(tone(0.5, 44100, hertz=1000), 44100, format), volume=0.5)
    stream = backend.streams[0]
    assert stream.options["device"] == 1
    assert backend.attempts == [(48000, 2)]
    assert stream.log == ["start", "close"]
    output = stream.output
    assert not np.isnan(output).any()
    np.testing.assert_array_equal(output[:, 0], output[:, 1])
    assert pitch(output[:24000, 0], 48000) == pytest.approx(1000, abs=3)
    assert np.abs(output[4800:19200]).max() == pytest.approx(0.25, abs=0.01)


@pytest.mark.parametrize(("source", "target"), [(22050, 48000), (48000, 16000)])
def test_resampling_is_accurate_and_does_not_alias(backend, source, target):
    backend.setup((CORE, "Out", 0, 1, target), default_output=0)
    clip = tone(3.3, source, hertz=1000)
    assert len(clip) > audio.BLOCK  # The blocks must join without a click.
    if target < source:
        clip += tone(3.3, source, hertz=11000)  # Above the target's limit: must go.
    play(encode(clip, source))
    output, expected = backend.streams[0].output, tone(3.3, target, hertz=1000)
    assert 0 <= len(output) - len(expected) < 512
    assert not output[len(expected) :].any()
    middle = slice(target // 10, len(expected) - target // 10)
    np.testing.assert_allclose(output[middle], expected[middle], atol=0.001)


def test_long_clips_take_little_memory_beyond_their_samples(backend):
    backend.setup((CORE, "Out", 0, 8, 48000), default_output=0)
    backend.accepts = lambda rate, channels: channels == 8
    backend.start_error = sounddevice.PortAudioError("Unanticipated host error", -9999)
    clip = encode(tone(60, 44100, channels=2), 44100)
    tracemalloc.start()
    try:
        with pytest.raises(RuntimeError, match="could not be started"):
            play(clip)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    decoded, resampled = (60 * rate * 2 * 4 for rate in (44100, 48000))
    assert resampled < peak < 1.2 * (decoded + resampled)


@pytest.mark.parametrize(
    ("host", "latency", "silence"),
    [(WASAPI, 0.25, 0.35), (WASAPI, 60, 1), (CORE, 0.25, 0)],
)
def test_wasapi_playback_ends_on_silence_that_outlasts_its_buffer(backend, host, latency, silence):
    backend.setup((host, "Out", 0, 2, 48000), default_output=0)
    backend.latency = latency
    clip = tone(0.1, 48000, channels=2)
    play(encode(clip, 48000))
    output = backend.streams[0].output
    np.testing.assert_allclose(output[: len(clip)], clip, atol=1e-4)
    assert not output[len(clip) :].any()
    assert 0 <= len(output) - len(clip) - math.ceil(silence * 48000) <= 512


@pytest.mark.parametrize("format", ["WAV", "MP3"])
def test_play_keeps_samples_intact_at_the_native_rate(backend, format):
    data = encode(tone(3, 48000, channels=2) * [1, 0.5], 48000, format)
    clip, _ = sf.read(io.BytesIO(data))
    play(data)
    output = backend.streams[0].output
    np.testing.assert_allclose(output[: len(clip)], clip, atol=1e-6)
    assert not output[len(clip) :].any()


def test_play_falls_back_to_the_clip_rate(backend):
    backend.accepts = lambda rate, channels: rate == 22050
    play(encode(tone(0.1, 22050), 22050))
    assert backend.attempts[-1] == (22050, 2)


@pytest.mark.parametrize(("outputs", "used"), [(1, 1), (8, 8)])
def test_play_fits_other_speaker_layouts(backend, outputs, used):
    backend.setup((CORE, "Out", 0, outputs, 48000), default_output=0)
    backend.accepts = lambda rate, channels: channels == used
    clip = tone(0.1, 48000, channels=2)
    play(encode(clip, 48000))
    output = backend.streams[0].output[: len(clip)]
    np.testing.assert_allclose(output[:, :2], clip[:, :used], atol=1e-4)
    assert not output[:, 2:].any()


@pytest.mark.parametrize(("volume", "peak"), [(0, 0), (-1, 0), (1, 0.5), (9, 0.5)])
def test_volume_is_clamped(backend, volume, peak):
    play(encode(tone(0.1, 48000), 48000), volume=volume)
    assert np.abs(backend.streams[0].output).max() == pytest.approx(peak, abs=0.001)


def test_cancel_before_play_opens_nothing(backend):
    cancel = threading.Event()
    cancel.set()
    play(b"", cancel=cancel)
    assert not backend.attempts


def test_cancel_during_play_aborts_quickly(backend):
    backend.pace = 0.005
    cancel = threading.Event()
    clip = encode(tone(30, 48000), 48000)
    worker = threading.Thread(target=play, args=(clip, "", 1.0, cancel))
    worker.start()
    while not (backend.streams and backend.streams[0].played):
        time.sleep(0.001)
    begin = time.monotonic()
    cancel.set()
    worker.join(2)
    assert not worker.is_alive() and time.monotonic() - begin < 0.5
    assert backend.streams[0].log == ["start", "abort", "close"]


def test_cancel_while_resampling_never_starts_the_speaker(backend):
    class Cancel(threading.Event):
        checks = 0

        def is_set(self):
            self.checks += 1
            return self.checks > 3

    cancel = Cancel()
    play(encode(tone(20, 44100), 44100), cancel=cancel)
    assert cancel.checks == 5  # Noticed between blocks, then before starting.
    assert backend.streams[0].log == ["close"]


@pytest.mark.parametrize("kind", ["input", "output"])
def test_missing_device_is_never_replaced_by_another(backend, kind):
    headset = device_id(kind, "Headset")
    backend.setup(
        (CORE, "Mic", 1, 0, 48000),
        (CORE, "Speakers", 0, 2, 48000),
        default_input=0,
        default_output=1,
    )
    for key in (headset, "from an older version", "7"):
        with pytest.raises(RuntimeError, match="not available"):
            if kind == "input":
                audio.Recorder().start(key)
            else:
                play(encode(tone(0.1, 48000), 48000), key)
    assert not backend.attempts


def test_no_default_device(backend):
    backend.setup((CORE, "Mic", 1, 0, 48000), default_input=0)
    with pytest.raises(RuntimeError, match="No speaker was found"):
        play(encode(tone(0.1, 48000), 48000))


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"", "could not be read"),
        (b'{"detail": "quota"}', "could not be read"),
        (encode(np.zeros((0, 1)), 48000), "no audio"),
    ],
)
def test_bad_audio_opens_nothing(backend, data, message):
    with pytest.raises(RuntimeError, match=message):
        play(data)
    assert not backend.attempts


@pytest.mark.parametrize("blocks", [0, 3])  # Goes quiet, or ends the stream early.
def test_speaker_lost_during_play(backend, monkeypatch, blocks):
    monkeypatch.setattr(audio, "STALL_SECONDS", 0.05)
    backend.blocks = blocks
    with pytest.raises(RuntimeError, match="stopped early"):
        play(encode(tone(1, 48000), 48000))
    assert backend.streams[0].log == ["start", "close"]


def test_speaker_start_failure(backend):
    backend.start_error = sounddevice.PortAudioError("Unanticipated host error", -9999)
    with pytest.raises(RuntimeError, match="could not be started"):
        play(encode(tone(0.1, 48000), 48000))
    assert backend.streams[0].log == ["start", "close"]


def test_a_speaker_that_closes_badly_still_finished_the_line(backend, monkeypatch):
    opened = backend.OutputStream

    def open_stream(**options):
        stream = opened(**options)
        fail_after(monkeypatch, stream, "close")
        return stream

    monkeypatch.setattr(backend, "OutputStream", open_stream)
    play(encode(tone(0.1, 48000), 48000))
    assert backend.streams[0].log == ["start", "close"]
