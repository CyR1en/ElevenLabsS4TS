"""Virtual cables: playback devices that feed another app's microphone."""

import os
import re
import shutil
import subprocess
import sys
import threading
import time
from contextlib import suppress

CABLE = {
    "win32": ("VB-CABLE", "https://vb-audio.com/Cable/"),
    "darwin": ("BlackHole 2ch", "https://existential.audio/blackhole/"),
}.get(sys.platform)

# The cable that S4TS creates on Linux. Discord and browsers hide a sink's own monitor
# from their list of microphones, so the far end is a source of its own.
OWN = "S4TS Cable"
_OWN_MICROPHONE = "S4TS Microphone"
_SINK, _SOURCE = "s4ts_cable", "s4ts_microphone"
_NULL = " (null sink)"  # Marks other people's null sinks, whose names can be anything.

# The start of each playback device's name, and the recording device at the far end, best
# cable first. An empty far end means that the name alone doesn't tell.
_CABLES = [
    (re.compile(pattern, re.IGNORECASE), microphone)
    for pattern, microphone in (
        (rf"{OWN}\b", _OWN_MICROPHONE),
        (r"CABLE Input\b", "CABLE Output"),
        (r"(BlackHole 2ch)\b", r"\1"),
        (r"(VB-Cable(?:[ -]?[A-D])?)(?= \(\d+\)$|$)", r"\1"),  # macOS: one name for both ends.
        (r"CABLE In 16 ?ch\b", "CABLE Output"),
        (r"CABLE-([A-D]) In(?:put| 16 ?ch)\b", r"CABLE-\1 Output"),
        (r"Hi-?Fi Cable Input\b", "Hi-Fi Cable Output"),
        (r"(BlackHole \d+ch)\b", r"\1"),
        (r"(Loopback Audio(?: \d+)?)(?= \(\d+\)$|$)", r"\1"),
        (r"(Soundflower \(\d+ch\))", r"\1"),
        (r"(Line \d+ \(Virtual Audio Cable\))", r"\1"),
        # The name of the input didn't change when the output got its new one.
        (r"Voicemeeter Input\b", "Voicemeeter Out B1 or Voicemeeter Output"),
        (r"Voicemeeter Aux Input\b", "Voicemeeter Out B2 or Voicemeeter Aux Output"),
        (r"Voicemeeter VAIO3 Input\b", "Voicemeeter Out B3 or Voicemeeter VAIO3 Output"),
        (r".+\((?:\d+- ?)?VB-Audio ", ""),  # Renamed, or heard wherever a mixer sends it.
        # Never suggested, as many apps don't list the far end.
        (rf"(.+){re.escape(_NULL)}", r"Monitor of \1"),
        (r"Loopback: ", ""),  # ALSA's own, whose ends are only numbered.
    )
]
_SUGGESTED = len(_CABLES) - 2
_lock = threading.Lock()  # Two attempts at once would create two cables.


def _match(name: str) -> tuple[int, str] | None:
    """The cable's rank and the name of its far end."""
    for rank, (pattern, microphone) in enumerate(_CABLES):
        if found := pattern.match(name):
            return rank, found.expand(microphone)
    return None


def is_cable(name: str) -> bool:
    return _match(name) is not None


def cable_microphone(name: str) -> str:
    """The name that the other app lists for the far end of a cable, or '' if unknown."""
    found = _match(name)
    return found[1] if found else ""


def best_cable(outputs: list[tuple[str, str]]) -> tuple[str, str] | None:
    """The cable to suggest, as (ID, label), from audio.devices("output")."""
    found = [(_match(label), device_id, label) for device_id, label in outputs]
    found = [(match[0], *output) for match, *output in found if match and match[0] < _SUGGESTED]
    return min(found, key=lambda cable: cable[0])[1:] if found else None


# Linux


def create_cable() -> None:
    """Create S4TS's cable on Linux, or whichever half of it is missing.

    It lasts until the sound service stops. This waits for other programs, so keep it off
    the UI thread.
    """
    with _lock:
        if not _exists("sinks", _SINK):
            _load("module-null-sink", f"sink_name={_SINK}", _named("sink", OWN))
            _wait("sinks", _SINK)
        if not _exists("sources", _SOURCE):
            try:
                _load(
                    "module-remap-source",
                    f"master={_SINK}.monitor",
                    f"source_name={_SOURCE}",
                    _named("source", _OWN_MICROPHONE),
                )
                _wait("sources", _SOURCE)
            except RuntimeError:
                _remove()  # Without its far end, it would only look like a cable.
                raise


def null_sinks() -> list[tuple[str, str]]:
    """Return (label, sink name) for each cable that PortAudio doesn't list on Linux."""
    return [(label, name) for name, label, null in _sinks() if null]


def default_sink() -> tuple[str, str]:
    """The (name, label) of the sink that Linux plays on, both '' without a sound service."""
    if not sys.platform.startswith("linux"):
        return "", ""
    try:
        name = re.search(r"^Default Sink: (.+)$", _pactl("info"), re.MULTILINE)
    except RuntimeError:
        return "", ""
    return next(
        ((sink, label) for sink, label, _ in _sinks() if name and sink == name[1]), ("", "")
    )


def play_command(sink: str, rate: int, channels: int) -> list[str]:
    """A program that plays raw 32-bit samples from its input into a sink."""
    return [
        _tool("pacat"),
        "--playback",
        "--raw",
        f"--device={sink}",
        "--format=float32le",
        f"--rate={rate}",
        f"--channels={channels}",
        "--latency-msec=100",
        "--client-name=S4TS",
        "--stream-name=Voice",
    ]


def environment() -> dict[str, str]:
    """For the system's own programs: untranslated, and not on a packaged app's libraries."""
    result = os.environ | {"LC_ALL": "C.UTF-8", "LANGUAGE": ""}
    if getattr(sys, "frozen", False):
        result.pop("LD_LIBRARY_PATH", None)
        if "LD_LIBRARY_PATH_ORIG" in result:
            result["LD_LIBRARY_PATH"] = result.pop("LD_LIBRARY_PATH_ORIG")
    return result


def _sinks() -> list[tuple[str, str, bool]]:
    """Return (name, label, whether it is a null sink) for each sink."""
    if not sys.platform.startswith("linux"):
        return []
    try:
        blocks = _pactl("list", "sinks").split("\nSink #")
    except RuntimeError:
        return []
    result = []
    for block in blocks:
        name = re.search(r"^\tName: (.+)$", block, re.MULTILINE)
        label = re.search(r"^\tDescription: (.+)$", block, re.MULTILINE)
        if not (name and label):
            continue
        # Effects on PipeWire are null sinks too, but the user didn't load those as a module.
        null = "Driver: module-null-sink.c" in block or (
            "support.null-audio-sink" in block and "pulse.module.id" in block
        )
        null = null and name[1] != "auto_null"  # Stands in while there are no speakers.
        label = " ".join(label[1].split())
        if null and name[1] != _SINK:
            label += _NULL
        result.append((name[1], label, null))
    return result


def _named(kind: str, name: str) -> str:
    # Both sound services need exactly these quotes to keep the space.
    return f"{kind}_properties=\"device.description='{name}'\""


def _exists(kind: str, name: str) -> bool:
    return any(
        line.split("\t")[1:2] == [name] for line in _pactl("list", "short", kind).split("\n")
    )


def _wait(kind: str, name: str) -> None:
    """PipeWire may answer before the new device is there."""
    deadline = time.monotonic() + 3
    while not _exists(kind, name):
        if time.monotonic() > deadline:
            raise RuntimeError("The sound service didn't create the cable. Try again.")
        time.sleep(0.05)


def _load(*module: str) -> None:
    _pactl("load-module", *module)


def _remove() -> None:
    """Take down both halves of the cable, however many there are."""
    for line in _pactl("list", "short", "modules").split("\n"):
        if f"_name={_SINK}" in line or f"_name={_SOURCE}" in line:
            with suppress(RuntimeError):  # One may have taken the other with it.
                _pactl("unload-module", line.split("\t")[0])


def _tool(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise RuntimeError(
            f"S4TS needs {name} for this. Install the package pulseaudio-utils "
            "(on Arch Linux: libpulse), then try again."
        )
    return path


def _pactl(*args: str) -> str:
    try:
        result = subprocess.run(
            [_tool("pactl"), *args],
            env=environment(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("The sound service didn't answer. Try again in a moment.") from exc
    if result.returncode:
        reason = (result.stderr.strip() or "no reason given").splitlines()[0]
        raise RuntimeError(
            f"The sound service didn't do what S4TS asked ({reason}). S4TS needs "
            "PulseAudio, or PipeWire with pipewire-pulse."
        )
    return result.stdout
