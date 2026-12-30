"""Use a fresh Qt event loop and an isolated user folder for each launch."""

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from s4ts.storage import ENV_VARS

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def launch(tmp_path):
    env = {key: value for key, value in os.environ.items() if key not in ENV_VARS.values()}
    env.update(
        HOME=str(tmp_path),
        USERPROFILE=str(tmp_path),
        XDG_CONFIG_HOME=str(tmp_path),
        QT_QPA_PLATFORM="offscreen",
        HF_HUB_OFFLINE="1",
        PYTHONPATH=str(ROOT),
    )

    def run(*args):
        return subprocess.run(
            [sys.executable, *args],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            cwd=tmp_path,
            timeout=30,
        )

    return run


def test_desktop_self_test_needs_no_profile(launch):
    result = launch(str(ROOT / "ui.py"), "--self-test")
    assert result.returncode == 0, result.stderr
    assert "self-test passed" in result.stdout


def test_the_self_test_never_asks_for_a_key(launch):
    """The system could show a question, in the middle of an automatic check."""
    result = launch(
        "-c",
        """
import sys
from s4ts import app, storage

class Ring:
    def get_password(self, *asked):
        print("asked", asked)

storage.Store._keyring = Ring()
sys.argv = ["S4TS", "--self-test"]
sys.exit(app.run())
""",
    )
    assert result.returncode == 0, result.stderr
    assert "self-test passed" in result.stdout and "asked" not in result.stdout


def test_desktop_self_test_reports_unreadable_sample_without_a_dialog(launch):
    result = launch(str(ROOT / "ui.py"), "--self-test", "missing.mp3")
    assert result.returncode == 1
    assert "missing.mp3" in result.stderr


def test_system_quit_still_exits_when_tray_is_enabled(launch):
    result = launch(
        "-c",
        """
from pathlib import Path
from PySide6.QtCore import QEvent, QTimer
from s4ts.app import Application
from s4ts.engine import Engine
from s4ts.storage import Store
from s4ts.window import Window

app = Application([])
store = Store(Path.cwd())
store._keyring = None
with Engine() as engine:
    window = app.main_window = Window(engine, store, integrations=False)
    window.tray.isVisible = lambda: True
    window.show()
    window.close()
    assert window.isHidden() and not window._quitting
    window.show()
    QTimer.singleShot(0, lambda: app.sendEvent(app, QEvent(QEvent.Type.Quit)))
    QTimer.singleShot(3000, lambda: app.exit(7))
    assert app.exec() == 0 and window._quitting
""",
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("stuck", ["microphone", "download"])
def test_quitting_ends_the_process_whatever_still_runs(launch, stuck):
    started = time.monotonic()
    result = launch(
        "-c",
        """
import sys, threading, time
from pathlib import Path
from PySide6.QtCore import QTimer
from s4ts import app, audio
from s4ts.storage import Store
from s4ts.window import Window

stuck = sys.argv[1]
sys.argv = ["S4TS"]

class Recorder:
    level = 0.0
    def start(self, _):
        time.sleep(25)
    def cancel(self):
        pass

def store():
    made = Store(Path.cwd())
    made._keyring = None
    made.write_settings({"speak": False})
    return made

def window(engine, made):
    shown = Window(engine, made, integrations=False)
    if stuck == "microphone":
        QTimer.singleShot(0, shown._press)
    else:  # Like Hugging Face's, these threads keep Python alive.
        threading.Thread(target=time.sleep, args=(25,)).start()
    QTimer.singleShot(300, shown.quit)
    return shown

class Application(app.Application):
    def shutdown(self):  # Hands copied text over to the system.
        super().shutdown()
        print("Qt has ended", flush=True)

audio.Recorder, app.Store, app.Window = Recorder, store, window
app.Application = Application
sys.exit(app.run())
""",
        stuck,
    )
    assert result.returncode == 0, result.stderr
    assert "Qt has ended" in result.stdout
    assert time.monotonic() - started < 20
