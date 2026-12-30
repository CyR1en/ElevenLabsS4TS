"""Real Linux integration checks on an isolated display and file-backed audio devices."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux integration")
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def isolated(tmp_path):
    env = {
        "HOME": str(tmp_path),
        "XDG_CONFIG_HOME": str(tmp_path),
        "XDG_RUNTIME_DIR": str(tmp_path),
        "PYTHONPATH": str(ROOT),
        "PATH": os.environ["PATH"],
        "LANG": "C.UTF-8",
    }

    def run(code, *prefix, **extra):
        result = subprocess.run(
            [*prefix, sys.executable, "-c", code],
            cwd=tmp_path,
            env=env | extra,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=25,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr

    return run


def test_portaudio_file_loopback(isolated, tmp_path):
    if Path("/dev/snd").exists() or not Path("/usr/share/alsa/alsa.conf").is_file():
        pytest.skip("requires a Linux host with ALSA and no physical sound devices")
    # No physical device is opened. ALSA supplies samples from a file, then saves
    # the frames it receives from the actual PortAudio playback callback.
    (tmp_path / ".asoundrc").write_text("""
pcm.!default {
    type asym
    capture.pcm {
        type file
        slave.pcm { type null }
        infile "input.raw"
        file "/dev/null"
        format raw
    }
    playback.pcm {
        type file
        slave.pcm { type null }
        file "output.raw"
        format raw
    }
}
""")
    isolated("""
import io, threading, time
from pathlib import Path
import numpy as np
import soundfile as sf
from s4ts import audio

samples = np.tile(np.array([-12000, 12000], dtype="<i2"), 48000 * 5)
Path("input.raw").write_bytes(samples.tobytes())
audio.MAX_SECONDS = 1
mic = audio.Recorder()
mic.start("")
time.sleep(.35)
clip = mic.stop()
x, rate = sf.read(io.BytesIO(clip))
assert rate > 0 and len(x) >= rate // 4 and x.max() > .3
audio.play(clip, "", .5, threading.Event())
assert Path("output.raw").stat().st_size >= len(x)
""")


def test_pulseaudio_cable_reaches_another_app(isolated):
    if not all(shutil.which(tool) for tool in ("pulseaudio", "pactl", "pacat", "parec")):
        pytest.skip("requires PulseAudio and pulseaudio-utils")
    # A private sound service without devices, found only through this XDG_RUNTIME_DIR.
    isolated("""
import io, subprocess, threading, time
import numpy as np
import soundfile as sf
from s4ts import audio, cables

service = None
def restart():
    global service
    if service:
        service.terminate()
        service.wait(timeout=5)
    service = subprocess.Popen(
        ['pulseaudio', '-n', '--daemonize=no', '--exit-idle-time=-1', '--use-pid-file=no',
         '--load=module-native-protocol-unix']
    )
    for _ in range(50):
        if not subprocess.run(['pactl', 'info'], capture_output=True).returncode:
            return
        time.sleep(.1)
    raise AssertionError('PulseAudio did not start')

rate = 48000
wave = .5 * np.sin(2 * np.pi * 1000 * np.arange(rate) / rate)
clip = io.BytesIO()
sf.write(clip, wave, rate, format='WAV')

def listen():
    app = subprocess.Popen(
        ['parec', '--device=s4ts_microphone', '--format=s16le', f'--rate={rate}',
         '--channels=1', '--latency-msec=50'],
        stdout=subprocess.PIPE,
    )
    heard = []
    reader = threading.Thread(target=lambda: heard.append(app.stdout.read()))
    reader.start()
    time.sleep(.5)
    audio.play(clip.getvalue(), cable, 1, threading.Event())
    time.sleep(.5)
    app.terminate()
    reader.join()
    sound = np.frombuffer(heard[0], '<i2') / 32768
    loud = np.flatnonzero(abs(sound) > .1)
    sound = sound[loud[0]:loud[-1] + 1]
    assert .9 < len(sound) / rate < 1.1, len(sound)
    pitch = np.argmax(abs(np.fft.rfft(sound))) * rate / len(sound)
    assert abs(pitch - 1000) < 5, pitch

try:
    restart()
    assert cables.best_cable(audio.devices('output')) is None
    cables.create_cable()
    cable, name = cables.best_cable(audio.devices('output'))
    assert name == 'S4TS Cable'
    listed = subprocess.run(['pactl', 'list', 'sources'], capture_output=True, text=True).stdout
    assert f'Description: {cables.cable_microphone(name)}\\n' in listed
    listen()
    restart()
    audio.restore_cable(cable)
    listen()
finally:
    service.kill()
""")


def test_x11_rebinding_shortcut_pastes_exactly_once(isolated):
    needed = ("Xvfb", "xvfb-run", "xauth", "openbox", "xdotool")
    if not all(shutil.which(tool) for tool in needed):
        pytest.skip("requires Xvfb, xauth, Openbox and xdotool")
    # The subprocess has no inherited DISPLAY, Wayland socket or desktop session.
    # xvfb-run creates a private X server shared only by the three test processes.
    isolated(
        """
import subprocess, sys
from pathlib import Path
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer
from s4ts import shortcuts

app = QApplication([])
app.clipboard().setText('original')
hotkeys = shortcuts.Shortcuts()
text = 'café · こんにちは'
events = []
def start():
    events.append('press')
    targets.append(shortcuts.capture_target())
def release():
    events.append('release')
    shortcuts.paste_text(text, targets[-1])
targets = []
hotkeys.pressed.connect(start)
hotkeys.released.connect(release)
hotkeys.failed.connect(events.append)
def key(action):
    subprocess.run(['xdotool', action, 'ctrl+shift+space'],check=True)
def hold():
    hotkeys.start('Ctrl+Shift+Space')
    QTimer.singleShot(250, lambda: key('keydown'))
    QTimer.singleShot(1150, lambda: key('keyup'))

wm = subprocess.Popen(['openbox'])
target = subprocess.Popen([sys.executable, '-c', '''
from PySide6.QtWidgets import QApplication, QPlainTextEdit
from pathlib import Path
app = QApplication([])
edit = QPlainTextEdit()
edit.textChanged.connect(lambda: Path("pasted").write_text(edit.toPlainText()))
edit.show()
edit.setFocus()
app.exec()
'''])
try:
    QTimer.singleShot(900, hold)
    QTimer.singleShot(2600, hold)
    QTimer.singleShot(5500, app.quit)
    app.exec()
    assert events == ['press', 'release'] * 2, events
    assert app.clipboard().text() == 'original'
    assert Path('pasted').read_text() == text*2, Path('pasted').read_text()
finally:
    hotkeys.stop()
    for p in (target, wm):
        p.terminate()
        p.wait(timeout=3)
""",
        "xvfb-run",
        "-a",
        "-s",
        "-screen 0 1024x768x24 -nolisten tcp",
        QT_QPA_PLATFORM="xcb",
        XDG_SESSION_TYPE="x11",
    )
