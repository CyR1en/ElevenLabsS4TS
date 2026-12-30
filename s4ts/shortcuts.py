"""Global push-to-talk shortcut and guarded paste for the desktop host.

The adapter reports what the keys do; hold-versus-toggle belongs to the Blood state
machine. Call everything here on the Qt GUI thread. Key events are compared with the
configured chord and dropped: they are never stored, logged or passed on.

Chords use Qt's portable spelling, so on macOS "Ctrl" is Command and "Meta" is Control.
"""

from __future__ import annotations

import contextlib
import ctypes
import logging
import os
import sys
import threading
from collections.abc import Callable
from collections.abc import Set as AbstractSet
from typing import NamedTuple

from PySide6.QtCore import QMimeData, QObject, Qt, QThread, QTimer, Signal, Slot
from PySide6.QtGui import QGuiApplication, QKeySequence

_logger = logging.getLogger(__name__)
_PLATFORM = sys.platform

_RESTORE_MS = 1000  # How long the target app gets to read the clipboard.
RELEASE_MS = 1000  # How long to wait for the user to let go of modifier keys.

_BUTTON = "The buttons in S4TS still work."
_COPY = "Copy the text from S4TS and paste it yourself."
_UNAVAILABLE = f"Global shortcuts and paste aren't available on this system. {_BUTTON}"
_ALLOW_LISTENING = (
    "For global shortcuts, allow Input Monitoring in macOS Privacy & Security, then reopen S4TS."
)
_ALLOW_PASTING = (
    "macOS is blocking automatic paste. Allow S4TS (or the app you started it from) in "
    f"System Settings > Privacy & Security > Accessibility. For now: {_COPY}"
)

_Qt = Qt.KeyboardModifier
_COMMAND_KEYS = _Qt.ControlModifier | _Qt.AltModifier | _Qt.MetaModifier
_MODIFIER_KEYS = _COMMAND_KEYS | _Qt.ShiftModifier

# Qt keys to pynput names. A single character means the key that types it.
_KEYS = {
    Qt.Key.Key_Space: "space",
    Qt.Key.Key_Return: "enter",
    Qt.Key.Key_Backspace: "backspace",
    Qt.Key.Key_Delete: "delete",
    Qt.Key.Key_Home: "home",
    Qt.Key.Key_End: "end",
    Qt.Key.Key_PageUp: "page_up",
    Qt.Key.Key_PageDown: "page_down",
    Qt.Key.Key_Left: "left",
    Qt.Key.Key_Right: "right",
    Qt.Key.Key_Up: "up",
    Qt.Key.Key_Down: "down",
    **{Qt.Key(ord(char)): char.lower() for char in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"},
}
_FUNCTION_KEYS = {Qt.Key(Qt.Key.Key_F1 + n): f"f{n + 1}" for n in range(20)}


class _Unavailable(RuntimeError):
    """Carries a message that is ready to show to the user."""


def validate_shortcut(shortcut: str) -> None:
    """Raise a user-facing ValueError unless start() could use this chord ('' disables)."""
    _parse(shortcut)


def shortcut_name(shortcut: str) -> str:
    """The chord as this platform writes it. Qt calls the Windows and Super keys "Meta"."""
    text = QKeySequence.fromString(shortcut, QKeySequence.SequenceFormat.PortableText).toString(
        QKeySequence.SequenceFormat.NativeText
    )
    return text.replace("Meta+", "Win+" if _PLATFORM == "win32" else "Super+")


def _modifiers() -> str:
    return {
        "darwin": "Command, Option or Control",
        "win32": "Ctrl, Alt or the Windows key",
    }.get(_PLATFORM, "Ctrl, Alt or Super")


def _parse(shortcut: str) -> tuple[frozenset[str], str] | None:
    if not shortcut.strip():
        return None
    sequence = QKeySequence.fromString(shortcut, QKeySequence.SequenceFormat.PortableText)
    if sequence.count() != 1:
        raise ValueError(f"Use one key combination, such as {shortcut_name('Ctrl+Alt+Space')}.")
    key, modifiers = sequence[0].key(), sequence[0].keyboardModifiers()
    if key == Qt.Key.Key_Escape:
        raise ValueError("Escape is reserved for cancelling. Choose another key.")
    name = _KEYS.get(key) or _FUNCTION_KEYS.get(key)
    # Qt's inverted flags can omit KeypadModifier on Windows. Compare the
    # supported subset directly so Ctrl+Num+5 can't register as Ctrl+5.
    if name is None or (modifiers & _MODIFIER_KEYS) != modifiers:
        raise ValueError(
            f"“{shortcut_name(shortcut)}” can't be used as a shortcut. Try a letter, digit, arrow "
            f"or Space with {_modifiers()}, or a function key from F1 to F20."
        )
    if key not in _FUNCTION_KEYS and not modifiers & _COMMAND_KEYS:
        raise ValueError(
            f"Add {_modifiers()} to “{shortcut_name(shortcut)}” so typing doesn't trigger it."
        )
    if name == "v" and modifiers == _Qt.ControlModifier:
        raise ValueError("That is the paste shortcut, which S4TS uses itself. Choose another.")

    mac = _PLATFORM == "darwin"
    families = {
        _Qt.ControlModifier: "cmd" if mac else "ctrl",
        _Qt.MetaModifier: "ctrl" if mac else "cmd",
        _Qt.AltModifier: "alt",
        _Qt.ShiftModifier: "shift",
    }
    return frozenset(name for flag, name in families.items() if modifiers & flag), name


class _Chord:
    """Turns raw key events into presses, releases and cancels, ignoring repeats."""

    def __init__(self, modifiers: AbstractSet[str], codes: AbstractSet[int], escape: int) -> None:
        self.modifiers, self.codes, self.escape = modifiers, codes, escape
        self._active = self._key = self._escape = False

    def feed(self, code: int | None, down: bool, held: AbstractSet[str]) -> str | None:
        """Take one event; code is None for modifiers, whose state is always in held."""
        if code == self.escape:
            repeat, self._escape = self._escape, down
            return "cancelled" if down and not repeat else None
        if code in self.codes:
            repeat, self._key = self._key, down
            if down and not repeat and held == self.modifiers:
                self._active = True
                return "pressed"
        if self._active and not (self._key and self.modifiers <= held):
            self._active = False
            return "released"
        return None

    def reset(self) -> str | None:
        """Let go of everything after the system dropped events."""
        self._key = self._escape = False
        return self.feed(None, False, frozenset())


class Shortcuts(QObject):
    """One global shortcut. Signals always arrive on the GUI thread.

    Every pressed() is followed by one released(), even after cancelled() or when the
    listener is stopped mid-press. failed() means no global shortcut is active.
    """

    pressed = Signal()
    released = Signal()
    cancelled = Signal()
    failed = Signal(str)
    _relay = Signal(int, str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._generation = 0  # Outdates events still queued from a replaced listener.
        self._down = False
        self._stop_listening: Callable[[], None] | None = None
        self._relay.connect(self._deliver, Qt.ConnectionType.QueuedConnection)

    def start(self, shortcut: str) -> None:
        """Replace the current shortcut; '' disables it. Problems arrive through failed()."""
        self.stop()
        generation = self._generation

        def report(event: str | None) -> None:
            # A listener may finish after stop() and after Qt deleted its owner.
            if event and generation == self._generation:
                self._relay.emit(generation, event)

        try:
            chord = _parse(shortcut)
            if chord:
                listen = _listen_mac if _PLATFORM == "darwin" else _listen_pynput
                self._stop_listening = listen(*chord, report)
        except (ValueError, _Unavailable) as error:
            self.failed.emit(str(error))
        except Exception:
            _logger.exception("Could not start the global shortcut")
            self.failed.emit(_UNAVAILABLE)

    def stop(self) -> None:
        """Stop listening. Call this before the application quits."""
        self._generation += 1
        stop, self._stop_listening = self._stop_listening, None
        if stop:
            stop()
        if self._down:
            self._down = False
            self.released.emit()

    @Slot(int, str)
    def _deliver(self, generation: int, event: str) -> None:
        if generation != self._generation:
            return
        if event == "failed":
            self.stop()
            self.failed.emit(f"The global shortcut stopped working. Set it again. {_BUTTON}")
        elif event == "cancelled":
            self.cancelled.emit()
        else:
            self._down = event == "pressed"
            (self.pressed if self._down else self.released).emit()


def request_mac_permission(*, paste: bool) -> str:
    """Only prompt from an explicit button in Settings."""
    import Quartz

    if paste:
        allowed = Quartz.CGPreflightPostEventAccess() or Quartz.CGRequestPostEventAccess()
        if not allowed:
            return _ALLOW_PASTING
    elif not (Quartz.CGPreflightListenEventAccess() or Quartz.CGRequestListenEventAccess()):
        return _ALLOW_LISTENING
    return "Access is allowed."


def _listen_mac(
    modifiers: frozenset[str], key: str, report: Callable[[str | None], None]
) -> Callable[[], None]:
    """Watch keys with a listen-only event tap on the main run loop, which Qt also runs.

    pynput's own listener reads the keyboard layout off the main thread, which macOS
    doesn't support, and never re-enables a tap that macOS timed out.
    """
    import Quartz
    from HIServices import AXIsProcessTrusted

    if not (Quartz.CGPreflightListenEventAccess() or AXIsProcessTrusted()):
        raise _Unavailable(_ALLOW_LISTENING)

    names = _keyboard().Key
    code = names[key].value.vk if len(key) > 1 else _mac_key_code(key, (0, 1, 2))
    if code is None:
        raise _Unavailable(_missing_key(key))
    chord = _Chord(modifiers, {code}, names.esc.value.vk)
    flags = {
        "cmd": Quartz.kCGEventFlagMaskCommand,
        "ctrl": Quartz.kCGEventFlagMaskControl,
        "alt": Quartz.kCGEventFlagMaskAlternate,
        "shift": Quartz.kCGEventFlagMaskShift,
    }
    dropped = (
        Quartz.kCGEventTapDisabledByTimeout,
        Quartz.kCGEventTapDisabledByUserInput,
    )

    def on_event(_proxy, kind, event, _context):
        if kind in dropped:
            report(chord.reset())
            Quartz.CGEventTapEnable(tap, True)
        elif not Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventAutorepeat):
            state = Quartz.CGEventGetFlags(event)
            held = {name for name, flag in flags.items() if state & flag}
            pressed_code = None
            if kind != Quartz.kCGEventFlagsChanged:
                field = Quartz.kCGKeyboardEventKeycode
                pressed_code = Quartz.CGEventGetIntegerValueField(event, field)
            report(chord.feed(pressed_code, kind == Quartz.kCGEventKeyDown, held))
        return event

    kinds = (Quartz.kCGEventKeyDown, Quartz.kCGEventKeyUp, Quartz.kCGEventFlagsChanged)
    tap = Quartz.CGEventTapCreate(
        Quartz.kCGSessionEventTap,
        Quartz.kCGHeadInsertEventTap,
        Quartz.kCGEventTapOptionListenOnly,
        sum(1 << kind for kind in kinds),
        on_event,
        None,
    )
    if tap is None:
        raise _Unavailable(_ALLOW_LISTENING)
    loop, mode = Quartz.CFRunLoopGetMain(), Quartz.kCFRunLoopCommonModes
    source = Quartz.CFMachPortCreateRunLoopSource(None, tap, 0)
    Quartz.CFRunLoopAddSource(loop, source, mode)
    Quartz.CGEventTapEnable(tap, True)

    def stop() -> None:
        Quartz.CGEventTapEnable(tap, False)
        Quartz.CFRunLoopRemoveSource(loop, source, mode)
        Quartz.CFMachPortInvalidate(tap)

    return stop


def _listen_pynput(
    modifiers: frozenset[str], key: str, report: Callable[[str | None], None]
) -> Callable[[], None]:
    """Watch keys on Windows and X11 from pynput's listener thread."""
    keyboard = _keyboard()
    windows = _PLATFORM == "win32"
    if len(key) > 1:
        code = keyboard.Key[key].value.vk
    else:
        code = ord(key.upper() if windows else key)
    codes, display = {code}, None
    if not windows:
        # X11 names a key by what it types, so accept every shift level of the same key.
        display = _x11_display()
        keycode = display.keysym_to_keycode(code)
        if not keycode:
            display.close()
            raise _Unavailable(_missing_key(key))
        try:
            _grab_x11(display, keycode, modifiers)
        except Exception:
            display.close()
            raise
        codes = {display.keycode_to_keysym(keycode, level) for level in range(4)} - {0}
    chord = _Chord(modifiers, codes, keyboard.Key.esc.value.vk)
    relevant = codes | {chord.escape}
    stopped = threading.Event()
    held: set[str] = set()

    def on_key(event, down: bool) -> bool | None:
        nonlocal held
        if stopped.is_set():
            return False  # Ends a listener that was stopped before its thread ran.
        code = getattr(getattr(event, "value", event), "vk", None)
        # Windows reports right Alt as alt_gr; it types characters, so it isn't Alt here.
        family = getattr(event, "name", "").removesuffix("_l").removesuffix("_r")
        if code in (0xFFE7, 0xFFE8):
            family = "alt"  # X11 calls Alt "Meta" while Shift is down.
        if family in ("ctrl", "alt", "alt_gr", "shift", "cmd"):
            (held.add if down else held.discard)(family)
            code = None
        elif code not in relevant:
            return None
        elif windows and down:
            held = _windows_modifiers()  # Key-ups are lost while the PC is locked.
        elif display and not down and _x11_is_down(display, code):
            return None  # X11 auto-repeat sends a release before each repeated press.
        report(chord.feed(code, down, held))
        return None

    class Listener(keyboard.Listener):
        def run(self) -> None:
            try:
                with contextlib.suppress(Exception):
                    super().run()
            finally:
                if display:
                    display.close()
                if not stopped.is_set():
                    report("failed")

    swallowing = False

    def filter_windows(message, data):
        # Suppress only the shortcut key (including its repeats and matching up).
        # Letting it through can insert a nonbreaking space into the target app.
        nonlocal swallowing, held
        if stopped.is_set() or data.vkCode not in codes:
            return True
        down = message in (0x0100, 0x0104)  # WM_KEYDOWN, WM_SYSKEYDOWN
        held = _windows_modifiers()
        event = chord.feed(data.vkCode, down, held)
        report(event)
        suppress = swallowing or event == "pressed"
        swallowing = suppress and down
        if suppress:
            listener.suppress_event()
        return False  # Already handled, even if the event goes to the other app.

    listener = Listener(
        on_press=lambda event: on_key(event, True),
        on_release=lambda event: on_key(event, False),
        **({"win32_event_filter": filter_windows} if windows else {}),
    )
    listener.start()

    def stop() -> None:
        stopped.set()
        if display:
            # A replacement listener may start before pynput's thread exits.
            # Release our passive grabs on the server before it can rebind.
            with contextlib.suppress(Exception):
                from Xlib import X

                display.screen().root.ungrab_key(keycode, X.AnyModifier)
                display.sync()
        listener.stop()

    return stop


def _keyboard():
    """Import pynput late: on Linux the import itself needs an X server."""
    if _is_wayland():
        raise _Unavailable(
            f"Wayland doesn't allow global shortcuts. Sign in to an X11 session. {_BUTTON}"
        )
    try:
        from pynput import keyboard
    except Exception as error:
        raise _Unavailable(_UNAVAILABLE) from error
    return keyboard


def _missing_key(key: str) -> str:
    return f"Your keyboard layout has no {key.upper()} key. Choose another shortcut."


def _mac_key_code(char: str, layers: tuple[int, ...]) -> int | None:
    """Find the key that types char; layers are 0 plain, 1 Command and 2 Shift."""
    from pynput._util.darwin import keycode_context, keycode_to_string

    with keycode_context() as layout:
        for layer in layers:
            for code in range(51):  # The main block, without the keypad.
                if keycode_to_string(layout, code, layer) == char:
                    return code
    return None


def _windows_modifiers() -> set[str]:
    """Read which modifiers are physically down."""
    state = ctypes.WinDLL("user32").GetAsyncKeyState
    keys = {"ctrl": (0x11,), "alt": (0xA4,), "alt_gr": (0xA5,), "shift": (0x10,)}
    keys["cmd"] = (0x5B, 0x5C)
    return {name for name, codes in keys.items() if any(state(c) & 0x8000 for c in codes)}


def _is_wayland() -> bool:
    return _PLATFORM not in ("darwin", "win32") and bool(
        os.environ.get("WAYLAND_DISPLAY") or os.environ.get("XDG_SESSION_TYPE") == "wayland"
    )


def _x11_display():
    from Xlib.display import Display

    return Display()


def _grab_x11(display, keycode: int, modifiers: frozenset[str]):
    """Reserve the chord while held so repeats never type into the target."""
    from Xlib import XK, X, error

    masks = {"ctrl": X.ControlMask, "alt": X.Mod1Mask, "cmd": X.Mod4Mask, "shift": X.ShiftMask}
    base = sum(masks[name] for name in modifiers)
    variants = {base}
    locks = {XK.XK_Caps_Lock, XK.XK_Num_Lock, XK.XK_Scroll_Lock}
    for index, keys in enumerate(display.get_modifier_mapping()):
        if any(display.keycode_to_keysym(k, 0) in locks for k in keys if k):
            variants |= {mask | (1 << index) for mask in variants}
    root = display.screen().root
    failure = error.CatchError()
    for mask in variants:
        root.grab_key(keycode, mask, False, X.GrabModeAsync, X.GrabModeAsync, onerror=failure)
    display.sync()
    if failure.get_error():
        raise _Unavailable(f"Another app is using that shortcut. Choose a different one. {_BUTTON}")


def _x11_is_down(display, keysym: int) -> bool:
    # pynput gets its own copy via XRecord. Discard the copies from our grab.
    for _ in range(display.pending_events()):
        display.next_event()
    keycode = display.keysym_to_keycode(keysym)
    return bool(display.query_keymap()[keycode // 8] & 1 << keycode % 8)


class _Target(NamedTuple):
    pid: int
    window: object


def capture_target() -> object | None:
    """Remember the frontmost window for paste_text(); None if unknown or if it is S4TS."""
    target = _frontmost()
    return target if target and target.pid != os.getpid() else None


def _frontmost() -> _Target | None:
    try:
        if _PLATFORM == "darwin":
            return _mac_frontmost()
        if _PLATFORM == "win32":
            return _windows_frontmost()
        return None if _is_wayland() else _x11_frontmost()
    except Exception:
        _logger.warning("Could not identify the frontmost window", exc_info=True)
        return None


def _mac_frontmost() -> _Target | None:
    import Quartz
    from AppKit import NSWorkspace

    app = NSWorkspace.sharedWorkspace().frontmostApplication()
    if app is None:
        return None
    pid = app.processIdentifier()
    # Front to back. Window numbers, unlike titles, need no Screen Recording permission.
    options = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    windows = [
        (window[Quartz.kCGWindowOwnerPID], window[Quartz.kCGWindowNumber])
        for window in Quartz.CGWindowListCopyWindowInfo(options, Quartz.kCGNullWindowID) or ()
        if window[Quartz.kCGWindowLayer] == 0
    ]
    # frontmostApplication only updates between run loop turns. The window list is live, so
    # the overall front window also catches an app switch that happens during paste_text().
    own = next((window for window in windows if window[0] == pid), None)
    return _Target(pid, (own, windows[0] if windows else None))


def _windows_frontmost() -> _Target | None:
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32")
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = (
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
    )
    window, pid = user32.GetForegroundWindow(), wintypes.DWORD()
    if window:
        user32.GetWindowThreadProcessId(window, ctypes.byref(pid))
    return _Target(pid.value, window) if pid.value else None


def _x11_frontmost() -> _Target | None:
    display = _x11_display()
    try:

        def read(window, name: str) -> int:
            found = window.get_full_property(display.intern_atom(name), 0)  # 0: any type
            return found.value[0] if found and len(found.value) else 0

        window = read(display.screen().root, "_NET_ACTIVE_WINDOW")
        if not window:
            return None
        pid = read(display.create_resource_object("window", window), "_NET_WM_PID")
        return _Target(pid, window) if pid else None
    finally:
        display.close()


class _Lease(NamedTuple):
    text: str
    saved: QMimeData
    change: int | None


_lease: _Lease | None = None


def copy_text(text: str) -> None:
    """A locked Windows clipboard can reject a write without raising."""
    global _lease
    clipboard = _clipboard()
    clipboard.setText(text)
    if clipboard.text() != text or (_PLATFORM == "win32" and not clipboard.ownsClipboard()):
        raise _Unavailable("Could not copy the text. Try again when the clipboard is available.")
    _lease = None  # Explicit copy, even if it matches the last temporary paste.


def paste_text(text: str, target: object | None) -> None:
    """Paste into the window from capture_target(), or raise a user-facing RuntimeError.

    Nothing is sent unless that exact window is still in front. The previous clipboard
    comes back shortly afterwards, unless something else was copied in the meantime.
    """
    clipboard = _clipboard()
    if not text:
        return
    if not isinstance(target, _Target):
        raise _Unavailable(f"S4TS doesn't know which app to paste into. {_COPY}")
    _require_frontmost(target)
    try:
        send = _paste_sender()
        if modifiers_down():
            raise _Unavailable(f"Let go of the shortcut keys before pasting. {_COPY}")
        lease = _lend(clipboard, text)
        try:
            _require_frontmost(target)
            if not _is_ours(clipboard, lease):
                raise _Unavailable(f"The clipboard is unavailable or changed. {_COPY}")
            send()
        except Exception:
            _restore(clipboard, lease)
            raise
    except _Unavailable:
        raise
    except Exception as error:
        raise _Unavailable(f"S4TS couldn't paste. {_COPY}") from error
    QTimer.singleShot(_RESTORE_MS, lambda: _restore(clipboard, lease))


def _clipboard():
    app = QGuiApplication.instance()
    if not isinstance(app, QGuiApplication) or QThread.currentThread() != app.thread():
        raise _Unavailable("Pasting only works from the S4TS window's own thread.")
    return QGuiApplication.clipboard()


def _require_frontmost(target: _Target) -> None:
    if target.pid == os.getpid() or _frontmost() != target:
        raise _Unavailable(f"The active window changed, so nothing was pasted. {_COPY}")


def modifiers_down() -> bool:
    if _PLATFORM == "win32":
        return bool(_windows_modifiers())
    return bool(QGuiApplication.queryKeyboardModifiers() & _MODIFIER_KEYS)


def _paste_sender() -> Callable[[], None]:
    """Prepare the paste keystroke, so problems surface before the clipboard is touched."""
    if _PLATFORM == "darwin":
        import Quartz

        if not Quartz.CGPreflightPostEventAccess():
            raise _Unavailable(_ALLOW_PASTING)
        code = _mac_key_code("v", (1,))
        code = 9 if code is None else code  # 9 is V on the standard layout.

        def send() -> None:
            for down in (True, False):
                event = Quartz.CGEventCreateKeyboardEvent(None, code, down)
                Quartz.CGEventSetFlags(event, Quartz.kCGEventFlagMaskCommand)
                Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)

        return send

    keyboard = _keyboard()
    controller = keyboard.Controller()
    # The Windows key code for V works on layouts that can't type a Latin v.
    windows = _PLATFORM == "win32"
    key = keyboard.KeyCode.from_vk(0x56) if windows else keyboard.KeyCode.from_char("v")

    def send() -> None:
        with controller.pressed(keyboard.Key.ctrl):
            controller.press(key)
            controller.release(key)

    return send


def _mac_change_count() -> int:
    # Qt's Cocoa backend always reports ownsClipboard() as false.
    from AppKit import NSPasteboard

    return NSPasteboard.generalPasteboard().changeCount()


def _lend(clipboard, text: str) -> _Lease:
    global _lease
    if _lease and _is_ours(clipboard, _lease):
        saved = _lease.saved
    else:
        saved, current = QMimeData(), clipboard.mimeData()
        for kind in current.formats() if current else ():
            if kind != "application/x-qt-image":
                saved.setData(kind, current.data(kind))
        if current and current.hasImage():
            saved.setImageData(current.imageData())
    temporary = QMimeData()
    temporary.setText(text)
    if _PLATFORM == "win32":
        temporary.setData(
            'application/x-qt-windows-mime;value="ExcludeClipboardContentFromMonitorProcessing"',
            b"1",
        )
    clipboard.setMimeData(temporary)
    _lease = _Lease(text, saved, _mac_change_count() if _PLATFORM == "darwin" else None)
    return _lease


def _is_ours(clipboard, lease: _Lease) -> bool:
    if lease.change is not None:
        return lease.change == _mac_change_count() and clipboard.text() == lease.text
    return clipboard.ownsClipboard() and clipboard.text() == lease.text


def restore_clipboard():
    if _lease is not None:
        _restore(_clipboard(), _lease)


def _restore(clipboard, lease: tuple[str, QMimeData]) -> None:
    global _lease
    if _lease is not lease:
        return  # A newer paste holds the original now.
    _lease = None
    if _is_ours(clipboard, lease):
        if lease.saved.formats():
            clipboard.setMimeData(lease.saved)
        else:
            clipboard.clear()
