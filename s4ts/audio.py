"""Microphone capture and speaker playback on Windows, macOS and Linux.

Every failure a user can act on is raised as a RuntimeError with a readable message.
"""

import ctypes.util
import io
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable
from contextlib import contextmanager, suppress
from pathlib import Path

import numpy as np
import soundfile as sf

from . import cables

MAX_SECONDS = 120
MIN_SECONDS = 0.25
SILENCE_SPAN = 200  # Peak-to-peak 16-bit steps (about -50 dBFS); ignores DC offset.
STALL_SECONDS = 5
BLOCK = 65536  # Frames resampled at a time.
PULSE = "PulseAudio"  # Also what PortAudio calls it, where it was built with it.

_NOUN = {"input": "microphone", "output": "speaker"}
_lock = threading.RLock()  # Guards PortAudio's device table. Never taken in a callback.
_live = 0  # Open streams; re-initialising PortAudio would kill them.
_com = threading.local()
sd = None  # The sounddevice module, once it has loaded.


@contextmanager
def _own_portaudio():
    """Let sounddevice find the PortAudio that the packaged Linux app brings along.

    It asks Python where the library is, and Python only looks among the system's.
    """
    look = ctypes.util.find_library
    package = getattr(sys, "_MEIPASS", None)  # Set by PyInstaller.
    own = sorted(Path(package).glob("libportaudio.so*")) if package else []
    if own:
        ctypes.util.find_library = lambda name: str(own[0]) if name == "portaudio" else look(name)
    try:
        yield
    finally:
        ctypes.util.find_library = look


def _load() -> None:
    """Import sounddevice. That starts PortAudio, so it can fail now and work later."""
    global sd
    try:
        with _own_portaudio():
            import sounddevice
    except (ImportError, OSError) as exc:  # Linux wheels do not bundle PortAudio.
        raise RuntimeError(
            "Audio support is missing. Install the PortAudio library "
            "(on Debian or Ubuntu: libportaudio2) and try again."
        ) from exc
    except Exception as exc:  # PortAudioError has no name until the import succeeds.
        raise RuntimeError("The system's audio service is not available.") from exc
    sd = sounddevice


with suppress(RuntimeError):  # The app is useful without audio; _portaudio() retries.
    _load()


@contextmanager
def _portaudio():
    """Hold the device table, refreshed so hot-plugging and new defaults are seen."""
    with _lock:
        # WASAPI needs COM on each calling thread. Once is enough, and it is not undone:
        # PortAudio keeps COM objects that outlive the call, and often the thread.
        if sys.platform == "win32" and not hasattr(_com, "result"):
            _com.result = ctypes.windll.ole32.CoInitialize(None)
        if sd is None:
            _load()
        try:
            if not _live:
                try:
                    sd._terminate()
                except sd.PortAudioError:
                    pass  # An earlier refresh failed half way; initialise again.
                sd._initialize()
            yield
        except sd.PortAudioError as exc:
            raise RuntimeError("The system's audio service is not available.") from exc


def _wasapi(apis) -> int | None:
    """Windows repeats each device per host API; WASAPI has full names and mixing."""
    names = [api["name"] for api in apis]
    return names.index("Windows WASAPI") if "Windows WASAPI" in names else None


def _scan(kind: str) -> list[tuple[str, str, dict]]:
    """List (id, label, info). Identical devices also carry their position and count,
    so an ID stops matching, rather than moving to a twin, when one is unplugged."""
    apis = sd.query_hostapis()
    wasapi = _wasapi(apis)
    found = []
    for info in sd.query_devices():
        if info[f"max_{kind}_channels"] > 0 and wasapi in (None, info["hostapi"]):
            label = " ".join(info["name"].split())
            # ALSA card numbers change between boots.
            key = (apis[info["hostapi"]]["name"], re.sub(r"hw:\d+,", "hw:*,", label))
            found.append((key, label, info))
    return _identify(found)


def _identify(found: list) -> list:
    """Turn the (host API, name) of each device into its ID, and complete its label."""
    totals = Counter(key for key, _, _ in found)
    several_apis = len({api for api, _ in totals}) > 1
    seen = Counter()
    result = []
    for key, label, info in found:
        parts = list(key)
        if totals[key] > 1:
            seen[key] += 1
            parts += [seen[key], totals[key]]
            label += f" ({seen[key]})"
        if several_apis:
            label += f" - {key[0]}"
        result.append((json.dumps(parts, ensure_ascii=False), label, info))
    return result


def _scan_cables() -> list[tuple[str, str, str]]:
    """List (id, label, sink name) of the cables that only Linux's sound service knows."""
    return _identify([((PULSE, label), label, sink) for label, sink in cables.null_sinks()])


def _cable_sink(output_id: str) -> str:
    """The sink behind an ID from _scan_cables(), or ''."""
    if not sys.platform.startswith("linux") or json.dumps(PULSE) not in output_id:
        return ""
    if device_name(output_id) == cables.OWN:
        cables.create_cable()  # It is gone after a restart.
    return next((sink for key, _, sink in _scan_cables() if key == output_id), "")


def restore_cable(output_id: str) -> None:
    """Bring S4TS's own cable back at launch, so that other apps find their microphone.

    Playing does the same, and says what is wrong if it can't.
    """
    with suppress(RuntimeError):
        _cable_sink(output_id)


def device_name(device_id: str) -> str:
    """The label inside a stable ID, without asking the audio system."""
    try:
        return str(json.loads(device_id)[1])
    except (ValueError, LookupError, TypeError):
        return device_id


def devices(kind: str) -> list[tuple[str, str]]:
    """Return (stable_id, label) for each 'input' or 'output' device.

    The system default is not listed; pass '' as the ID to use it.
    """
    if kind not in _NOUN:
        raise ValueError(f"Unknown device kind: {kind!r}")
    found = _scan_cables() if kind == "output" else []
    names = [device_name(device_id) for device_id, *_ in found]
    with _portaudio():  # It may know the same cables through JACK.
        found = [entry for entry in _scan(kind) if device_name(entry[0]) not in names] + found
    return [(device_id, label) for device_id, label, _ in found]


def default_output() -> str:
    """The name of the device that the system plays on, or '' if there is none.

    This asks the audio system, which can take a moment, so keep it off the UI thread.
    """
    if label := cables.default_sink()[1]:  # To PortAudio, it is only called "default".
        return label
    try:
        with _portaudio():
            return str(_find("output", "")["name"])
    except RuntimeError:
        return ""


def check_private(output: str) -> None:
    """Refuse an output that feeds a call, for what only you should hear."""
    if cables.is_cable(output):
        raise RuntimeError(
            f"A call could hear this sample, because your computer plays sound on {output}. "
            "Choose your speakers or headphones in the system's sound settings first."
        )


def _find(kind: str, device_id: str) -> dict:
    if device_id:
        for candidate, _, info in _scan(kind):
            if candidate == device_id:
                return info
        raise RuntimeError(
            f"The selected {_NOUN[kind]} is not available: {device_name(device_id)}. "
            "Reconnect it or choose another one."
        )
    apis = sd.query_hostapis()
    wasapi = _wasapi(apis)
    api = apis[sd.default.hostapi if wasapi is None else wasapi]
    index = api[f"default_{kind}_device"]
    if index < 0:
        raise RuntimeError(f"No {_NOUN[kind]} was found. Connect one and try again.")
    return sd.query_devices(index)


def _open(kind: str, device_id: str, rates=(), *, private=False, **options):
    """Open the device in the first format it accepts, starting with its native rate.

    Return (stream, rate, channels, host API name). It stays with that device, even if the
    system's default changes, so `private` only has to be checked here.
    """
    global _live
    with _portaudio():
        info = _find(kind, device_id)
        if private:
            check_private(" ".join(info["name"].split()))
        stream_class = sd.InputStream if kind == "input" else sd.OutputStream
        host = sd.query_hostapis(info["hostapi"])["name"]
        if host == "Windows WASAPI":
            options["extra_settings"] = sd.WasapiSettings(auto_convert=True)
        most = info[f"max_{kind}_channels"]
        layouts = (1 if kind == "input" else min(2, most), min(2, most), most)
        error = None
        for rate in dict.fromkeys((round(info["default_samplerate"]), *rates, 48000, 44100, 16000)):
            for channels in dict.fromkeys(layouts):
                try:
                    stream = stream_class(
                        device=info["index"],
                        samplerate=rate,
                        channels=channels,
                        **options,
                    )
                except (sd.PortAudioError, ValueError) as exc:
                    error = error or exc
                else:
                    _live += 1
                    return stream, rate, channels, host
        raise RuntimeError(
            f"The {_NOUN[kind]} could not be opened: {info['name']}. It may be in use "
            "by another app or blocked by the system's privacy settings."
        ) from error


def _loudness(samples: np.ndarray) -> float:
    """0 at -60 dBFS or quieter, 1 at full scale."""
    rms = float(np.sqrt(np.mean(np.square(samples)))) if samples.size else 0.0
    return min(1.0, max(0.0, 1 + math.log10(max(rms, 1e-9)) / 3))


def _close(stream) -> None:
    global _live
    with _lock, suppress(sd.PortAudioError):  # An unplugged device may not close cleanly.
        _live -= 1
        stream.close()


class Recorder:
    """Records one mono clip at a time in memory. Poll `level` for a meter."""

    def __init__(self) -> None:
        self._lock = threading.Lock()  # Never taken in the audio callback.
        self._stream = None
        self._rate = 0
        self._chunks: list[np.ndarray] = []
        self._level = 0.0

    @property
    def level(self) -> float:
        """Current loudness: 0 at -60 dBFS or quieter, 1 at full scale."""
        return self._level

    def start(self, input_id: str) -> None:
        """Start capturing in the background and return."""
        with self._lock:
            if self._stream is not None:
                raise RuntimeError("A recording is already in progress.")
            chunks: list[np.ndarray] = []
            space = 0

            def callback(indata, _frames, _time, _status):
                nonlocal space
                mono = indata.mean(axis=1, dtype=np.float32)
                self._level = _loudness(mono / 32768)
                if space > 0:
                    chunks.append(mono[:space].astype(np.int16))
                    space -= len(chunks[-1])

            stream, rate, *_ = _open("input", input_id, dtype="int16", callback=callback)
            space = MAX_SECONDS * rate
            try:
                stream.start()
            except sd.PortAudioError as exc:
                _close(stream)
                raise RuntimeError(
                    "The microphone could not be started. Check that it is connected "
                    "and that this app may use it."
                ) from exc
            self._stream, self._rate, self._chunks = stream, rate, chunks

    def _finish(self, discard: bool) -> list[np.ndarray]:
        stream, chunks = self._stream, self._chunks
        self._stream, self._chunks = None, []
        try:
            stream.abort() if discard else stream.stop()
        except sd.PortAudioError:
            pass  # The microphone is gone, but what it heard until then is still good.
        finally:
            _close(stream)
            self._level = 0.0
        return chunks

    def stop(self) -> bytes:
        """Finish the clip and return it as a 16-bit mono WAV."""
        with self._lock:
            if self._stream is None:
                raise RuntimeError("No recording is in progress.")
            chunks = self._finish(discard=False)
            rate = self._rate
        if not chunks:
            raise RuntimeError(
                "The microphone sent no audio. Check that it is connected and that "
                "this app may use it."
            )
        samples = np.concatenate(chunks)
        if len(samples) < MIN_SECONDS * rate:
            raise RuntimeError("The recording was too short. Hold on a little longer.")
        if int(samples.max()) - int(samples.min()) < SILENCE_SPAN:
            raise RuntimeError(
                "The recording was silent. Check that the microphone is not muted and "
                "that this app may use it."
            )
        wav = io.BytesIO()
        sf.write(wav, samples, rate, format="WAV", subtype="PCM_16")
        return wav.getvalue()

    def cancel(self) -> None:
        """Discard the clip, if there is one."""
        with self._lock:
            if self._stream is not None:
                self._finish(discard=True)


def _convert(data, source_rate: int, rate: int, channels: int, cancel) -> np.ndarray:
    """Fit decoded audio to the opened rate, as mono or stereo.

    It works in blocks to save memory, and stops early once `cancel` is set.
    """
    if data.shape[1] > min(2, channels):
        data = data.mean(axis=1, keepdims=True)
    if rate == source_rate:
        return data
    import av  # Loads FFmpeg, which would slow the launch.

    width = data.shape[1]
    layout = "stereo" if width == 2 else "mono"
    resampler = av.AudioResampler("flt", layout, rate)
    result = np.zeros((math.ceil(len(data) * rate / source_rate), width), np.float32)
    done = 0
    for start in (*range(0, len(data), BLOCK), None):
        if cancel.is_set():
            break
        frame = None  # Flushes the resampler.
        if start is not None:
            block = data[start : start + BLOCK].reshape(1, -1)
            frame = av.AudioFrame.from_ndarray(block, "flt", layout)
            frame.sample_rate = source_rate
        for part in resampler.resample(frame):
            part = part.to_ndarray().reshape(-1, width)[: len(result) - done]
            result[done : done + len(part)] = part
            done += len(part)
    return result


def play(
    audio: bytes,
    output_id: str,
    volume: float,
    cancel: threading.Event,
    meter: Callable[[float], None] | None = None,
    *,
    private: bool = False,
) -> None:
    """Play WAV or MP3 bytes, blocking until they end or `cancel` is set.

    `meter` gets the loudness of each block, on the audio thread. What is `private` never
    plays into a cable.
    """
    if cancel.is_set():
        return
    try:
        # In one go: soundfile seeks after each partial read, which garbles MP3.
        data, source_rate = sf.read(io.BytesIO(audio), dtype="float32", always_2d=True)
    except sf.SoundFileError as exc:
        raise RuntimeError("The audio could not be read as WAV or MP3.") from exc
    if not len(data):
        raise RuntimeError("There is no audio to play.")

    volume = min(1.0, max(0.0, volume))
    sink = _cable_sink(output_id)
    if private and not output_id:  # On Linux, name the sink, or the sound could move with it.
        sink, output = cables.default_sink()
        check_private(output)
    if sink:
        data = _convert(data, source_rate, source_rate, 2, cancel) * np.float32(volume)
        _play_into_sink(sink, data, source_rate, cancel, meter)
        return

    position = tail = 0
    finished = threading.Event()

    def callback(outdata, frames, _time, _status):
        nonlocal position
        block = data[position : position + frames]
        outdata[:] = 0
        outdata[: len(block), :2] = block  # Mono goes to both front speakers.
        position += frames
        if meter:
            meter(_loudness(block))
        if position >= len(data) + tail:
            raise sd.CallbackStop

    stream, rate, channels, host = _open(
        "output",
        output_id,
        (source_rate,),
        private=private,
        dtype="float32",
        latency=0.1,  # Rides out a busy UI thread; aborting drops what is queued.
        callback=callback,
        finished_callback=finished.set,
    )
    try:
        data = _convert(data, source_rate, rate, channels, cancel)
        data *= volume
        if host == "Windows WASAPI":
            # It drops what is still queued when the callback ends, so end on silence.
            tail = math.ceil(rate * min(1.0, stream.latency + 0.1))
        if cancel.is_set():
            return
        stream.start()
        last, deadline = -1, 0.0
        while not finished.wait(0.02):
            if cancel.is_set():
                stream.abort()
                return
            if position != last:
                last, deadline = position, time.monotonic() + STALL_SECONDS
            elif time.monotonic() > deadline:
                break  # An unplugged device may simply stop asking for audio.
        if position < len(data):
            raise RuntimeError("Playback stopped early. Check that the speaker is still connected.")
    except sd.PortAudioError as exc:
        raise RuntimeError("The speaker could not be started. Check that it is connected.") from exc
    finally:
        _close(stream)


def _play_into_sink(sink: str, data: np.ndarray, rate: int, cancel, meter) -> None:
    """Play through the sound service itself, as most builds of PortAudio can't choose a sink."""
    command = cables.play_command(sink, rate, data.shape[1])
    with open(os.memfd_create("voice"), "w+b") as sound:  # In memory; a pipe could block.
        sound.write(data.astype("<f4").tobytes())
        sound.seek(0)
        start = time.monotonic()
        process = subprocess.Popen(
            command,
            env=cables.environment(),
            stdin=sound,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            while process.poll() is None:
                elapsed = time.monotonic() - start
                if cancel.wait(0.02):
                    return
                if elapsed > len(data) / rate + STALL_SECONDS:
                    break
                if meter:
                    position = int(elapsed * rate)
                    meter(_loudness(data[position : position + rate // 50]))
        finally:
            process.kill()  # What is still queued goes with it.
            code = process.wait()
    if code:
        raise RuntimeError("Playback stopped early. Check that the cable is still there.")
