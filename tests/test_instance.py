"""Check the single-instance guard with real processes, in temporary folders."""

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest
from PySide6.QtNetwork import QLocalSocket

from s4ts import instance
from s4ts.instance import Instance

# Prints what acquire() returned. The first copy then runs until its input closes.
COPY = """
import sys, threading
from pathlib import Path
from PySide6.QtCore import QCoreApplication, QTimer
from s4ts.instance import Instance

app = QCoreApplication([])
copy = Instance(Path(sys.argv[1]))
copy.activated.connect(lambda: print("shown", flush=True))
first = copy.acquire()
print(first, flush=True)
if first and sys.argv[2] == "run":
    quitter = threading.Thread(target=lambda: (sys.stdin.read(), app.quit()), daemon=True)
    QTimer.singleShot(0, quitter.start)  # quit() does nothing before exec().
    app.exec()
elif first:
    sys.stdin.read()  # Hang without an event loop.
copy.close()
"""


@pytest.fixture
def launch():
    """Start another copy of the app's guard in its own process."""
    copies = []

    def start(root, mode="run"):
        copy = subprocess.Popen(
            [sys.executable, "-c", COPY, str(root), mode],
            cwd=Path(instance.__file__).parents[1],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        copies.append(copy)
        return copy

    yield start
    for copy in copies:
        with copy:
            copy.stdin.close()
            try:
                copy.wait(10)  # A killed copy would leave its socket behind.
            except subprocess.TimeoutExpired:
                copy.kill()


@pytest.fixture
def guard(qapp):
    guards = []

    def create(root):
        guards.append(Instance(root))
        return guards[-1]

    yield create
    for item in guards:
        item.close()


@pytest.fixture(params=["short", "long"])
def root(request):
    """A folder whose path fits in a socket address, and one whose path doesn't.

    Tests request it first, so that it is removed after the copies using it close.
    """
    with tempfile.TemporaryDirectory(dir=None if os.name == "nt" else "/tmp") as folder:
        yield Path(folder) / ("S4TS" if request.param == "short" else "S4TS" * 30)


def test_first_copy_runs_and_cleans_up(root, guard):
    first = guard(root)
    first.close()
    for _ in range(2):
        assert first.acquire()
        assert first.acquire()
        assert (root / "instance.lock").exists()
        first.close()
        first.close()
        assert list(root.iterdir()) == []


def test_later_copies_show_the_first(root, guard, launch, qtbot):
    first = guard(root)
    assert first.acquire()
    for _ in range(2):
        with qtbot.waitSignal(first.activated, timeout=10_000):
            later = launch(root)
        qtbot.waitUntil(lambda copy=later: copy.poll() is not None, timeout=10_000)
        assert later.stdout.read() == "False\n"
    assert (root / "instance.lock").exists()
    qtbot.waitUntil(lambda: not first.findChildren(QLocalSocket), timeout=1000)


def test_request_during_startup_is_kept(root, guard, launch, qtbot):
    first = guard(root)
    assert first.acquire()
    later = launch(root)
    time.sleep(1)  # Like starting the engine, this blocks the event loop.
    assert later.poll() is None
    with qtbot.waitSignal(first.activated, timeout=10_000):
        pass
    qtbot.waitUntil(lambda: later.poll() is not None, timeout=10_000)
    assert later.stdout.read() == "False\n"


def test_copy_opened_while_the_first_quits_takes_over(root, guard, launch):
    first = guard(root)
    assert first.acquire()
    later = launch(root)
    time.sleep(1)
    assert later.poll() is None
    first.close()
    assert later.stdout.readline() == "True\n"
    assert not guard(root).acquire()


def test_copies_opened_together_agree_on_one(root, launch):
    copies = [launch(root) for _ in range(6)]
    assert sorted(copy.stdout.readline() for copy in copies) == ["False\n"] * 5 + ["True\n"]


def test_restart_after_a_crash(root, guard, launch, qtbot):
    crashed = launch(root)
    assert crashed.stdout.readline() == "True\n"
    crashed.kill()
    crashed.wait()
    assert (root / "instance.lock").exists()

    first = guard(root)
    assert first.acquire()
    with qtbot.waitSignal(first.activated, timeout=10_000):
        launch(root)


def test_unresponsive_copy_keeps_its_lock(root, guard, launch, monkeypatch):
    monkeypatch.setattr(instance, "_WAIT_MS", 300)
    hung = launch(root, "hang")
    assert hung.stdout.readline() == "True\n"
    os.utime(root / "instance.lock", (1, 1))
    later = guard(root)
    for _ in range(2):
        with pytest.raises(RuntimeError, match="isn't responding"):
            later.acquire()
        later.close()
    assert (root / "instance.lock").exists()

    hung.stdin.close()
    hung.wait()
    assert later.acquire()


@pytest.mark.parametrize("damaged", [True, False], ids=["empty", "reused process ID"])
def test_lock_without_an_owner_is_replaced(root, guard, monkeypatch, damaged):
    monkeypatch.setattr(instance, "_WAIT_MS", 300)
    first = guard(root)
    assert first.acquire()
    lock = root / "instance.lock"
    # This names a running process, but nothing holds the file once it is rewritten.
    content = b"" if damaged else lock.read_bytes()
    first.close()
    lock.write_bytes(content)
    os.utime(lock, (1, 1))
    assert first.acquire()


def test_profiles_are_independent(guard, tmp_path):
    assert guard(tmp_path / "one").acquire()
    assert guard(tmp_path / "two").acquire()


def test_input_is_ignored(root, guard, qtbot):
    first = guard(root)
    shown = []
    first.activated.connect(lambda: shown.append(True))
    assert first.acquire()
    client = QLocalSocket()
    client.connectToServer(first._server.fullServerName())
    client.write(b"open /etc/passwd\n" * 1000)
    qtbot.waitUntil(lambda: client.bytesAvailable() > 0, timeout=5000)
    assert client.readAll() == b"shown"
    qtbot.wait(50)
    assert shown == [True]


def test_unusable_folder_says_what_to_fix(guard, tmp_path):
    (tmp_path / "file").touch()
    with pytest.raises(RuntimeError, match="can't write to its settings folder"):
        guard(tmp_path / "file" / "S4TS").acquire()


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs Unix permissions")
def test_read_only_folder_says_what_to_fix(guard, tmp_path):
    tmp_path.chmod(0o500)
    try:
        with pytest.raises(RuntimeError, match="can't write to its settings folder"):
            guard(tmp_path).acquire()
    finally:
        tmp_path.chmod(0o700)


def test_failure_to_listen_releases_the_lock(root, guard, monkeypatch):
    first = guard(root)
    # A missing folder doesn't prevent Windows from opening a named pipe.
    with monkeypatch.context() as patch:
        patch.setattr(first._server, "listen", lambda name: False)
        with pytest.raises(RuntimeError, match="Restart your computer"):
            first.acquire()
    assert not (root / "instance.lock").exists()
    assert first.acquire()
