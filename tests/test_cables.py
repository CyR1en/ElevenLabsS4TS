import io
import json
import subprocess
import sys
import threading
import time

import numpy as np
import pytest
import soundfile as sf

from s4ts import audio, cables, window
from s4ts.cables import best_cable, cable_microphone, is_cable
from s4ts.engine import Engine

S4TS = json.dumps(["PulseAudio", "S4TS Cable"])


def outputs(*names):
    return [(json.dumps(["Windows WASAPI", name]), name) for name in names]


# Names


@pytest.mark.parametrize(
    ("output", "microphone"),
    [
        ("CABLE Input (VB-Audio Virtual Cable)", "CABLE Output"),
        ("CABLE Input (2- VB-Audio Virtual Cable)", "CABLE Output"),
        ("CABLE In 16ch (VB-Audio Virtual Cable)", "CABLE Output"),
        ("CABLE In 16 Ch (2- VB-Audio Virtual Cable)", "CABLE Output"),
        ("CABLE-A Input (VB-Audio Cable A)", "CABLE-A Output"),
        ("CABLE-B Input (VB-Audio Cable B)", "CABLE-B Output"),
        ("CABLE-C Input (VB-Audio Cable C)", "CABLE-C Output"),
        ("CABLE-D In 16ch (VB-Audio Cable D)", "CABLE-D Output"),
        ("Hi-Fi Cable Input (VB-Audio Hi-Fi Cable)", "Hi-Fi Cable Output"),
        (
            "VoiceMeeter Input (VB-Audio VoiceMeeter VAIO)",
            "Voicemeeter Out B1 or Voicemeeter Output",
        ),
        (
            "Voicemeeter AUX Input (VB-Audio Voicemeeter VAIO)",
            "Voicemeeter Out B2 or Voicemeeter Aux Output",
        ),
        (
            "VoiceMeeter VAIO3 Input (VB-Audio VoiceMeeter VAIO3)",
            "Voicemeeter Out B3 or Voicemeeter VAIO3 Output",
        ),
        ("BlackHole 2ch", "BlackHole 2ch"),
        ("BlackHole 16ch", "BlackHole 16ch"),
        ("BlackHole 64ch", "BlackHole 64ch"),
        ("BlackHole 2ch (2)", "BlackHole 2ch"),  # S4TS numbers twins, but other apps don't.
        ("VB-Cable", "VB-Cable"),
        ("VB-Cable A", "VB-Cable A"),
        ("Loopback Audio", "Loopback Audio"),
        ("Loopback Audio 2 (1)", "Loopback Audio 2"),
        ("Soundflower (2ch)", "Soundflower (2ch)"),
        ("Soundflower (64ch) (1)", "Soundflower (64ch)"),
        ("Line 1 (Virtual Audio Cable)", "Line 1 (Virtual Audio Cable)"),
        ("S4TS Cable", "S4TS Microphone"),
        ("Mix (null sink)", "Monitor of Mix"),
        ("Mix (null sink) (2)", "Monitor of Mix"),
    ],
)
def test_each_cable_has_the_microphone_that_other_apps_list(output, microphone):
    assert is_cable(output)
    assert cable_microphone(output) == microphone


@pytest.mark.parametrize(
    "name",
    [
        "Voicemeeter In 3 (VB-Audio Voicemeeter VAIO)",
        "My voice (VB-Audio Virtual Cable)",
        "Loopback: PCM (hw:1,0) - ALSA",
    ],
)
def test_an_unknown_far_end_is_not_guessed(name):
    assert is_cable(name)
    assert cable_microphone(name) == ""


@pytest.mark.parametrize(
    "name",
    [
        "",
        "System default",
        "MacBook Pro Speakers",
        "Speakers (Realtek(R) Audio)",
        "SteelSeries Sonar - Gaming (SteelSeries Sonar Virtual Audio Device)",
        "Headphones (Oculus Virtual Audio Device)",
        "Speakers (NVIDIA Broadcast)",
        "HDMI cable (NVIDIA High Definition Audio)",
        "Dummy Output",
        "Easy Effects Sink",
        "default",
    ],
)
def test_other_devices_are_not_cables(name):
    assert not is_cable(name)
    assert cable_microphone(name) == ""


def test_the_plain_cable_is_suggested_whatever_the_order():
    speakers = "Speakers (Realtek(R) Audio)"
    names = [
        speakers,
        "Voicemeeter Input (VB-Audio Voicemeeter VAIO)",
        "CABLE-A Input (VB-Audio Cable A)",
        "CABLE In 16ch (VB-Audio Virtual Cable)",
        "CABLE Input (VB-Audio Virtual Cable)",
    ]
    for found in (outputs(*names), outputs(*reversed(names))):
        assert best_cable(found) == outputs(names[-1])[0]
    assert best_cable(outputs(*names[:2])) == outputs(names[1])[0]
    assert best_cable(outputs("BlackHole 16ch", "BlackHole 2ch"))[1] == "BlackHole 2ch"
    assert best_cable(outputs(speakers)) is best_cable([]) is None


def test_a_cable_that_many_apps_cannot_hear_is_not_suggested():
    others = [("mix", "Mix (null sink)"), ("alsa", "Loopback: PCM (hw:1,0)")]
    assert best_cable(others) is None  # So that the guide offers to create one.
    assert best_cable([*others, (S4TS, "S4TS Cable")]) == (S4TS, "S4TS Cable")


# Linux


class SoundService:
    """Stands in for pactl and pacat, with either PulseAudio's or PipeWire's answers."""

    def __init__(self, pipewire):
        self.pipewire = pipewire
        self.sinks = {"speakers": "Built-in Audio Analog Stereo"}
        self.sources = []
        self.modules = []
        self.default = "speakers"
        self.refuse = ""
        self.commands, self.played = [], []
        self.code = 0

    def run(self, command, **options):
        assert options["env"]["LC_ALL"] == "C.UTF-8"
        args = command[1:]
        self.commands.append(args)
        if self.refuse in args[1:2] and self.refuse:
            return subprocess.CompletedProcess(command, 1, "", "Failure: No such entity\nmore")
        return subprocess.CompletedProcess(command, 0, self.answer(args) or "", "")

    def answer(self, args):
        match args:
            case ["info"]:
                return f"Server Name: x\nDefault Sink: {self.default}\nDefault Source: y\n"
            case ["list", "sinks"]:
                return "\n\n".join(self.describe(*sink) for sink in self.sinks.items())
            case ["list", "short", "modules"]:
                return "\n".join(f"{i}\t{name}\t" for i, name in enumerate(self.modules))
            case ["list", "short", kind]:
                return "".join(f"1\t{name}\tx\n" for name in getattr(self, kind))
            case ["load-module", module, *options]:
                time.sleep(0.01)  # Long enough for a second attempt to get in between.
                self.modules.append(" ".join([module, *options]))
                name = options[0] if module == "module-null-sink" else options[1]
                name = name.split("=")[1]
                label = options[-1].split("'")[1]
                if module == "module-null-sink":
                    self.sinks[name] = label
                else:
                    assert options[0].removeprefix("master=").removesuffix(".monitor") in self.sinks
                    self.sources.append(name)
            case ["unload-module", index]:
                if "module-null-sink" in self.modules[int(index)]:
                    del self.sinks["s4ts_cable"]
                self.modules[int(index)] = ""

    def describe(self, name, label):
        null = name not in ("speakers", "easyeffects_sink")
        driver = "PipeWire" if self.pipewire else "module-alsa-card.c"
        extra = ""
        if self.pipewire and name != "speakers":
            extra = '\t\tfactory.name = "support.null-audio-sink"\n'
        if null and self.pipewire:
            extra += '\t\tpulse.module.id = "536870916"\n'
        elif null:
            driver = "module-null-sink.c"
        return (
            f"Sink #1\n\tState: IDLE\n\tName: {name}\n\tDescription: {label}\n"
            f"\tDriver: {driver}\n\tProperties:\n{extra}\tFormats:\n\t\tpcm"
        )

    def restart(self):
        self.sinks = {"speakers": "Built-in Audio Analog Stereo"}
        self.sources, self.modules = [], []


@pytest.fixture(params=["pulseaudio", "pipewire"])
def service(request, monkeypatch):
    fake = SoundService(request.param == "pipewire")
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(cables.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(cables.subprocess, "run", fake.run)
    monkeypatch.setattr(audio, "sd", Alsa())
    return fake


class Alsa:
    """PortAudio as Debian builds it: it knows ALSA, but not the sound service's sinks."""

    PortAudioError = audio.sd.PortAudioError if audio.sd else OSError
    extra = ()

    class default:
        hostapi = 0

    def _terminate(self): ...
    def _initialize(self): ...

    def query_hostapis(self, index=None):
        apis = [
            {"name": name, "default_output_device": 0, "default_input_device": 0}
            for name in ("ALSA", "JACK Audio Connection Kit")
        ]
        return apis if index is None else apis[index]

    def query_devices(self, index=None):
        table = [("default", 0), *((name, 1) for name in self.extra)]
        table = [
            {"name": name, "hostapi": api, "max_input_channels": 2, "max_output_channels": 2}
            for name, api in table
        ]
        return table if index is None else table[index]


def test_a_created_cable_is_found_once(service):
    assert best_cable(audio.devices("output")) is None
    cables.create_cable()
    cables.create_cable()
    assert audio.devices("output") == [('["ALSA", "default"]', "default"), (S4TS, "S4TS Cable")]
    assert best_cable(audio.devices("output")) == (S4TS, "S4TS Cable")
    assert (list(service.sinks), service.sources) == (
        ["speakers", "s4ts_cable"],
        ["s4ts_microphone"],
    )
    assert audio.devices("input") == [('["ALSA", "default"]', "default")]


def test_two_attempts_at_once_create_one_cable(service):
    workers = [threading.Thread(target=cables.create_cable) for _ in range(8)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    assert len(service.modules) == 2


def test_a_missing_half_is_replaced(service):
    cables.create_cable()
    service.sources.clear()
    cables.create_cable()
    assert list(service.sinks) == ["speakers", "s4ts_cable"]
    assert service.sources == ["s4ts_microphone"]


def test_half_a_cable_is_not_left_behind(service):
    service.refuse = "module-remap-source"
    with pytest.raises(RuntimeError, match="No such entity") as error:
        cables.create_cable()
    assert "more" not in str(error.value)
    assert list(service.sinks) == ["speakers"]


def test_only_loaded_null_sinks_are_listed_and_twins_are_told_apart(service):
    service.sinks |= {
        "easyeffects_sink": "Easy Effects Sink",
        "auto_null": "Dummy Output",
        "a": "Mix",
        "b": "Mix",
    }
    found = audio.devices("output")
    assert [label for _, label in found] == [
        "default",
        "Mix (null sink) (1)",
        "Mix (null sink) (2)",
    ]
    assert audio.device_name(found[1][0]) == "Mix (null sink)"
    assert audio._cable_sink(found[2][0]) == "b"


def test_a_cable_that_jack_lists_too_appears_once(service):
    audio.sd.extra = ("S4TS Cable", "Synth")
    cables.create_cable()
    labels = [label for _, label in audio.devices("output")]
    assert labels == ["default - ALSA", "Synth - JACK Audio Connection Kit", "S4TS Cable"]


def test_the_default_output_is_the_sink_that_linux_plays_on(service):
    assert audio.default_output() == "Built-in Audio Analog Stereo"
    cables.create_cable()
    service.default = "s4ts_cable"
    assert audio.default_output() == "S4TS Cable"
    service.sinks["mix"], service.default = "Mix", "mix"
    assert is_cable(audio.default_output())


def test_the_cable_comes_back_after_a_restart(service):
    cables.create_cable()
    service.restart()
    audio.restore_cable(S4TS)
    assert (list(service.sinks), service.sources) == (
        ["speakers", "s4ts_cable"],
        ["s4ts_microphone"],
    )


@pytest.mark.parametrize("output", ["", '["ALSA", "default"]', '["PulseAudio", "Mix (null sink)"]'])
def test_only_a_chosen_cable_is_brought_back(service, output):
    audio.restore_cable(output)
    assert not service.modules


def test_restoring_is_silent_when_there_is_no_sound_service(service):
    service.refuse = "short"
    audio.restore_cable(S4TS)
    with pytest.raises(RuntimeError, match="PulseAudio"):
        cables.create_cable()


def test_without_pactl_the_message_names_the_package(service, monkeypatch):
    monkeypatch.setattr(cables.shutil, "which", lambda name: None)
    with pytest.raises(RuntimeError, match="pulseaudio-utils"):
        cables.create_cable()
    assert audio.devices("output") == [('["ALSA", "default"]', "default")]
    assert audio.default_output() == "default"


def test_a_sound_service_that_hangs_is_reported(service, monkeypatch):
    def hang(command, **options):
        raise subprocess.TimeoutExpired(command, options["timeout"])

    monkeypatch.setattr(cables.subprocess, "run", hang)
    with pytest.raises(RuntimeError, match="didn't answer"):
        cables.create_cable()


def test_a_packaged_app_does_not_lend_its_libraries(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/opt/S4TS/_internal")
    monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)
    assert "LD_LIBRARY_PATH" not in cables.environment()
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/usr/local/lib")
    assert cables.environment()["LD_LIBRARY_PATH"] == "/usr/local/lib"


def test_other_systems_never_look_for_pactl(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(cables.shutil, "which", lambda name: pytest.fail("looked for a program"))
    assert cables.null_sinks() == []
    assert cables.default_sink() == ("", "")
    audio.restore_cable(S4TS)


# Playing into a sink


class Pacat:
    """Takes everything at once, then plays until it is told to end."""

    def __init__(self, service, command, stdin, **options):
        service.commands.append(command)
        service.played.append(np.frombuffer(stdin.read(), "<f4"))
        self.service, self.ended = service, None

    def poll(self):
        if self.ended is None and self.service.code is not None:
            self.ended = self.service.code
        return self.ended

    def kill(self):
        if self.ended is None:
            self.ended = -9

    def wait(self):
        return self.ended


@pytest.fixture
def pacat(tmp_path, service, monkeypatch):  # On Windows pytest can't make tmp_path on "Linux".
    def memory(name):  # Only Linux has os.memfd_create().
        return audio.os.open(tmp_path / name, audio.os.O_RDWR | audio.os.O_CREAT)

    monkeypatch.setattr(audio.os, "memfd_create", memory, raising=False)
    monkeypatch.setattr(
        audio.subprocess, "Popen", lambda command, **options: Pacat(service, command, **options)
    )
    return service


def clip(seconds=0.1, rate=24000, channels=1):
    samples = np.full((int(seconds * rate), channels), 0.5, np.float32)
    data = io.BytesIO()
    sf.write(data, samples, rate, format="WAV", subtype="FLOAT")
    return data.getvalue()


@pytest.mark.parametrize("channels", [1, 2, 6])
def test_a_line_goes_to_the_chosen_sink(pacat, channels):
    audio.play(clip(channels=channels), S4TS, 0.5, threading.Event())
    command = pacat.commands[-1]
    kept = channels if channels < 3 else 1
    assert command[0] == "/usr/bin/pacat"
    assert {"--device=s4ts_cable", "--rate=24000", f"--channels={kept}"} < set(command)
    np.testing.assert_allclose(pacat.played[0], np.full(2400 * kept, 0.25))
    assert pacat.sources == ["s4ts_microphone"]  # Created again, as it was missing.


def test_a_sample_stays_with_the_speakers_it_was_checked_for(pacat):
    audio.play(clip(), "", 1, threading.Event(), private=True)
    # Named, or the sound service could move it to another sink.
    assert "--device=speakers" in pacat.commands[-1] and len(pacat.played) == 1
    cables.create_cable()
    pacat.default = "s4ts_cable"
    with pytest.raises(RuntimeError, match="A call could hear this sample.*S4TS Cable"):
        audio.play(clip(), "", 1, threading.Event(), private=True)
    assert len(pacat.played) == 1


def test_a_missing_null_sink_is_never_replaced(pacat):
    with pytest.raises(RuntimeError, match="not available: Mix"):
        audio.play(clip(), '["PulseAudio", "Mix (null sink)"]', 1, threading.Event())
    assert not pacat.played


def test_a_cable_lost_during_a_line_is_reported(pacat):
    pacat.code = 1
    with pytest.raises(RuntimeError, match="stopped early"):
        audio.play(clip(), S4TS, 1, threading.Event())


def test_a_cable_that_stalls_is_reported(pacat, monkeypatch):
    monkeypatch.setattr(audio, "STALL_SECONDS", 0.05)
    pacat.code = None
    start = time.monotonic()
    with pytest.raises(RuntimeError, match="stopped early"):
        audio.play(clip(), S4TS, 1, threading.Event())
    assert time.monotonic() - start < 2


def test_cancel_stops_a_line_and_the_meter_follows_it(pacat):
    pacat.code = None
    cancel, levels = threading.Event(), []

    def meter(level):
        levels.append(level)
        if len(levels) == 3:
            cancel.set()

    audio.play(clip(30), S4TS, 1, cancel, meter)
    assert len(levels) == 3
    assert levels[0] == pytest.approx(0.9, abs=0.01)


# Launch


def test_the_cable_comes_back_at_launch(desktop, monkeypatch, qtbot):
    restored = []
    monkeypatch.setattr(audio, "restore_cable", restored.append)
    monkeypatch.setattr(window.Shortcuts, "start", lambda *_: None)
    monkeypatch.setattr(window.QSystemTrayIcon, "isSystemTrayAvailable", lambda: False)
    store = desktop(output_id=S4TS).store
    assert not restored  # A self-test or a test leaves the sound service alone.
    launched = window.Window(Engine(), store)
    qtbot.addWidget(launched)
    qtbot.waitUntil(lambda: restored == [S4TS])
    launched.shutdown()
