"""Small, synchronous control messages for the native Blood engine.

All audio, provider requests and model loading stay outside this local pipe.
Only the owner (the GUI thread, or the command line) exchanges events with it.
"""

import json
import os
import sys
import time
from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment

from .storage import ENV_VARS


def executable() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / ("s4ts-engine.exe" if os.name == "nt" else "s4ts-engine")
    from scripts.build import ensure_engine

    return ensure_engine()


class Engine:
    def __init__(self, binary: Path | None = None):
        self.path = binary or executable()
        self.process = QProcess()
        env = QProcessEnvironment.systemEnvironment()
        for name in ENV_VARS.values():
            env.remove(name)
        self.process.setProcessEnvironment(env)
        self.process.setProgram(str(self.path))
        self._start()

    def _start(self):
        self._first_request = True
        self.process.start()
        if not self.process.waitForStarted(10000):
            raise RuntimeError(
                "S4TS couldn't start its speech engine. Rebuild or reinstall the app."
            )

    def send(self, kind: str, **data) -> dict:
        """One JSON event in, one command out. Never reissue an interrupted job."""
        line = json.dumps(
            {"kind": kind, "now": int(time.time()), **data},
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode()
        if len(line) > 1_048_576:
            raise ValueError("This input is too large for S4TS.")
        try:
            if self.process.state() == QProcess.ProcessState.NotRunning:
                raise OSError
            if self.process.write(line + b"\n") < 0:
                raise OSError
            # The first launch of a new executable can be delayed by the OS.
            deadline = time.monotonic() + (10 if self._first_request else 2)
            while not self.process.canReadLine():
                left = int((deadline - time.monotonic()) * 1000)
                if left <= 0:
                    raise OSError
                # PySide can hold the GIL while waiting. Keep the global keyboard
                # listener responsive even if the engine is stalled.
                if not self.process.waitForReadyRead(min(left, 10)):
                    if self.process.state() == QProcess.ProcessState.NotRunning:
                        raise OSError
                    time.sleep(0)
            reply = json.loads(bytes(self.process.readLine()))
            if not isinstance(reply, dict) or "action" not in reply:
                raise ValueError
            self._first_request = False
            return reply
        except (OSError, ValueError):
            self.close()
            raise RuntimeError(
                "The speech engine stopped responding. The current job was stopped."
            ) from None

    def configure(self, settings: dict) -> dict:
        if "voice_id" in settings and "voice_name" not in settings:
            settings = settings | {"voice_name": ""}
        response = self.send("configure", settings=settings)
        if response["action"] != "ready":
            raise ValueError(
                response.get("message") or "Finish the recording before changing settings."
            )
        return response["settings"]

    def restart(self, settings: dict) -> None:
        self.close()
        self._start()
        self.configure(settings)

    def close(self):
        if self.process.state() != QProcess.ProcessState.NotRunning:
            self.process.closeWriteChannel()
            if not self.process.waitForFinished(500):
                self.process.kill()
                self.process.waitForFinished(1000)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
