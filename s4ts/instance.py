"""Run one S4TS window per settings folder.

A lock file decides which copy runs. A local socket lets a later copy ask it to
show its window. Connecting is the whole request, and nothing sent is ever read.
"""

import ctypes
import hashlib
import os
import sys
import time
from pathlib import Path

from PySide6.QtCore import QLockFile, QObject, Signal, Slot
from PySide6.QtNetwork import QLocalServer, QLocalSocket

# Time for the other copy to finish starting, quitting or a slow engine call.
_WAIT_MS = 10_000


class Instance(QObject):
    """Emits activated when another copy of S4TS asks this one to show itself."""

    activated = Signal()

    def __init__(self, root: Path):
        super().__init__()
        self.root = Path(root).resolve()
        self._lock = QLockFile(str(self.root / "instance.lock"))
        # Windows pipes aren't files. Elsewhere, the settings folder is private and never
        # cleaned up, but its path can be too long for a socket.
        digest = hashlib.sha256(os.fsencode(self.root)).hexdigest()[:24]
        self._names = [f"s4ts-{digest}"]
        if sys.platform != "win32":
            self._names.insert(0, str(self.root / "instance.sock"))
        self._server = QLocalServer(self)
        self._server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self._server.newConnection.connect(self._answer)

    def acquire(self) -> bool:
        """Return True if this copy should run, or False once another has shown its window.

        This can block for about ten seconds, so call it before showing any window.
        Raises RuntimeError with a message that says what to fix.
        """
        if self._lock.isLocked():
            return True
        # The app holds its lock for days, so age alone doesn't make one stale.
        self._lock.setStaleLockTime(0)
        deadline = time.monotonic() + _WAIT_MS / 1000
        while not self._try_lock():
            if any(self._ask(name, deadline) for name in self._names):
                return False
            if time.monotonic() >= deadline:
                # A crash can leave a damaged lock, or one whose process ID was reused.
                # Qt replaces an old lock only if no process has the file open.
                self._lock.setStaleLockTime(_WAIT_MS)
                if self._try_lock():
                    break
                raise RuntimeError(
                    "S4TS is already open but isn't responding. Wait a moment and try again. "
                    "If that doesn't help, quit S4TS or restart your computer."
                )
        # Holding the lock makes any socket left by a crash safe to replace.
        if not any(self._server.listen(name) for name in self._names):
            self.close()
            raise RuntimeError(
                "S4TS couldn't check for other open copies. Restart your computer, then try again."
            )
        return True

    def close(self) -> None:
        """Let another copy run. Safe to call at any time, in any copy."""
        # The next owner reuses the socket's name, so remove it while still holding the lock.
        self._server.close()
        self._lock.unlock()

    def _try_lock(self) -> bool:
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            if self._lock.tryLock(50):
                return True
            if self._lock.error() != QLockFile.LockError.LockFailedError:
                raise OSError
        except OSError as exc:
            raise RuntimeError(
                f"S4TS can't write to its settings folder, {self.root}. "
                "Check its permissions and free disk space, then try again."
            ) from exc
        return False

    def _ask(self, name: str, deadline: float) -> bool:
        """Ask the running copy to show itself, and return whether it did."""
        if sys.platform == "win32":
            # Windows ignores a background app that raises its window, unless the app in
            # front (this one, as it was just opened) allows it. -1 means any process.
            ctypes.WinDLL("user32").AllowSetForegroundWindow(-1)

        def left():
            return max(0, int((deadline - time.monotonic()) * 1000))

        socket = QLocalSocket()
        socket.connectToServer(name)
        # The system accepts connections for a copy that is busy or quitting, so wait for a reply.
        shown = socket.waitForConnected(left()) and socket.waitForReadyRead(left())
        socket.abort()
        return shown

    @Slot()
    def _answer(self):
        while self._server.hasPendingConnections():
            socket = self._server.nextPendingConnection()
            socket.setReadBufferSize(1)
            # The other copy hangs up first. On Windows, hanging up here could drop the reply.
            socket.disconnected.connect(socket.deleteLater)
            self.activated.emit()
            socket.write(b"shown")
