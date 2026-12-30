"""Qt application lifecycle for the desktop host."""

import os
import sys
import traceback
from contextlib import closing
from pathlib import Path

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from .engine import Engine
from .storage import Store
from .style import setup
from .window import Window


class Application(QApplication):
    main_window: Window | None = None

    def event(self, event):
        # A system Quit must still work when the close button hides the window.
        if event.type() == QEvent.Type.Quit and self.main_window is not None:
            self.main_window.shutdown()
        return super().event(event)

    def wake(self, state):
        # Finder normally reactivates the existing process on a second launch.
        if (
            state == Qt.ApplicationState.ApplicationActive
            and self.main_window.isHidden()
            and not self.activePopupWidget()
        ):
            self.main_window.show_window()


def run():
    testing = sys.argv[1:2] == ["--self-test"]
    if testing:
        if len(sys.argv) > 3:
            return 2
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        os.environ["HF_HUB_OFFLINE"] = "1"
    app = Application(sys.argv)
    app.setApplicationName("S4TS")
    app.setApplicationDisplayName("S4TS")
    setup(app)
    if testing:
        try:
            from .selftest import run as test_app

            test_app(app, Path(sys.argv[2]) if len(sys.argv) == 3 else None)
        except Exception:  # noqa: BLE001 - return a nonzero status in windowed builds too
            if sys.stderr:
                traceback.print_exc()
            return 1
        if sys.stdout:
            print("S4TS self-test passed.")
        return 0
    from .instance import Instance

    try:
        store = Store()
        with closing(Instance(store.root)) as instance:
            if not instance.acquire():
                return 0
            with Engine() as engine:
                window = app.main_window = Window(engine, store)
                instance.activated.connect(window.show_window)
                if sys.platform == "darwin":
                    app.applicationStateChanged.connect(app.wake)
                window.show()
                code = app.exec()
        window.session.ended(2)
        # Copied text is only handed over to the system when Qt ends.
        app.shutdown()
        # Python would still wait for threads that nobody can stop: a download goes on for
        # minutes, and a microphone's driver can hang.
        os._exit(code)
    except RuntimeError as error:
        QMessageBox.critical(None, "S4TS could not start", str(error))
        return 1
