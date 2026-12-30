"""Where the window opens: the way it was left, and always within the screen."""

import contextlib
import json

from PySide6.QtCore import QMargins, QPoint, QRect, QSize, Qt
from PySide6.QtGui import QGuiApplication

OPENING = QSize(980, 720)
SMALLEST = QSize(800, 392)  # What a small display has left at 150 or 200 %.
TITLE_BAR = 40  # Assumed until the window manager tells, which on X11 is after opening.


def place(window, path, *, title_bar=TITLE_BAR):
    """Size and place a window that isn't open yet."""
    left, maximized = _read(path)
    window.create()  # Only then does Qt know the frame around it.
    margins = window.windowHandle().frameMargins()
    if margins.isNull():
        margins = QMargins(0, title_bar, 0, 0)
    screens = [screen.availableGeometry() for screen in QGuiApplication.screens()]
    window.setGeometry(fit(left, screens, margins))
    if maximized:
        window.setWindowState(Qt.WindowState.WindowMaximized)


def fit(left: QRect | None, screens: list[QRect], margins: QMargins) -> QRect:
    """The area inside the frame. `left` is where it was; the first screen is the main one."""
    size = left.size() if left else OPENING
    seen = [left.intersected(screen) for screen in screens] if left else []
    best = max(seen, key=lambda part: part.width() * part.height(), default=QRect())
    screen = screens[0] if best.isEmpty() else screens[seen.index(best)]
    area = screen.marginsRemoved(margins)
    place = QRect(QPoint(), size.boundedTo(area.size()).expandedTo(SMALLEST))
    if best.isEmpty():
        place.moveCenter(area.center())
    else:
        place.moveTopLeft(left.topLeft())
    # The title bar matters most, so the top left corner is the last to give way.
    place.moveTo(
        max(area.left(), min(place.left(), area.right() + 1 - place.width())),
        max(area.top(), min(place.top(), area.bottom() + 1 - place.height())),
    )
    return place


def save(window, path):
    # A maximized or full-screen window still knows the size it had before.
    place = window.normalGeometry() if window.windowState() else window.geometry()
    if place.isEmpty():
        return
    data = {"place": place.getRect(), "maximized": window.isMaximized()}
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), "utf-8")


def _read(path):
    try:
        data = json.loads(path.read_bytes())
        numbers = data["place"]
        if len(numbers) != 4 or any(type(n) is not int or abs(n) > 99_999 for n in numbers):
            raise ValueError
        place = QRect(*numbers)
        return (None if place.isEmpty() else place), data["maximized"] is True
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return None, False
