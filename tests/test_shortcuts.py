"""Offline tests: no real key listener, input, permission or system clipboard is used."""

import contextlib
import ctypes
import enum
import os
import threading
from types import SimpleNamespace
from typing import ClassVar

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QMimeData
from PySide6.QtGui import QGuiApplication

from s4ts import shortcuts
from s4ts.shortcuts import Shortcuts, capture_target, paste_text, validate_shortcut

CTRL, ALT, SHIFT, ALT_GR, V, F8, SPACE, ESC = (
    0xA2,
    0xA4,
    0xA0,
    0xA5,
    0x56,
    0x77,
    0x20,
    0x1B,
)


class KeyCode:
    def __init__(self, vk=None, char=None):
        self.vk, self.char = vk, char

    @classmethod
    def from_vk(cls, vk):
        return cls(vk=vk)

    @classmethod
    def from_char(cls, char):
        return cls(char=char)


class Key(enum.Enum):
    ctrl = KeyCode(0x11)
    ctrl_l = KeyCode(CTRL)
    alt_l = KeyCode(ALT)
    alt_gr = KeyCode(ALT_GR)
    shift_l = KeyCode(SHIFT)
    cmd_l = KeyCode(0x5B)
    space = KeyCode(SPACE)
    f8 = KeyCode(F8)
    esc = KeyCode(ESC)


class FakeListener:
    made: ClassVar[list] = []

    def __init__(self, on_press, on_release, win32_event_filter=None):
        self.filter = win32_event_filter
        self.hidden = 0
        self.on_press, self.on_release = on_press, on_release
        self.running = False
        FakeListener.made.append(self)

    def start(self):
        self.running = True

    def stop(self):
        self.running = False

    def suppress_event(self):
        self.hidden += 1

    def run(self):
        raise OSError("hook lost")


class FakeController:
    sent: ClassVar[list] = []

    def press(self, key):
        self.sent.append(("down", key.char or key.vk))

    def release(self, key):
        self.sent.append(("up", key.char or key.vk))

    @contextlib.contextmanager
    def pressed(self, key):
        self.sent.append(("down", key.name))
        yield
        self.sent.append(("up", key.name))


class FakeClipboard:
    def __init__(self):
        self.mime, self.ours = QMimeData(), False

    def copy_elsewhere(self, text):
        self.mime, self.ours = QMimeData(), False
        self.mime.setText(text)

    def mimeData(self):
        return self.mime

    def setMimeData(self, mime):
        self.mime, self.ours = mime, True

    def setText(self, text):
        mime = QMimeData()
        mime.setText(text)
        self.setMimeData(mime)

    def text(self):
        return self.mime.text()

    def ownsClipboard(self):
        return self.ours

    def clear(self):
        self.setMimeData(QMimeData())


@pytest.fixture(autouse=True)
def offline(monkeypatch, qapp):
    """Behave like Windows, with every route to the real desktop replaced."""
    assert QGuiApplication.platformName() == "offscreen"
    FakeListener.made, FakeController.sent = [], []
    keyboard = SimpleNamespace(
        Key=Key, KeyCode=KeyCode, Listener=FakeListener, Controller=FakeController
    )
    monkeypatch.setattr(shortcuts, "_PLATFORM", "win32")
    monkeypatch.setattr(shortcuts, "_keyboard", lambda: keyboard)
    monkeypatch.setattr(shortcuts, "_frontmost", lambda: None)
    monkeypatch.setattr(shortcuts, "modifiers_down", lambda: False)
    monkeypatch.setattr(shortcuts, "_lease", None)
    monkeypatch.setattr(shortcuts, "_mac_change_count", lambda: 123)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.delenv("XDG_SESSION_TYPE", raising=False)


@pytest.fixture
def held(monkeypatch):
    """The modifiers Windows reports as physically down."""
    names = set()
    monkeypatch.setattr(shortcuts, "_windows_modifiers", lambda: set(names))
    return names


@pytest.fixture
def host():
    host = Shortcuts()
    host.events = []
    for name in ("pressed", "released", "cancelled"):
        getattr(host, name).connect(lambda name=name: host.events.append(name))
    host.failed.connect(lambda message: host.events.append(("failed", message)))
    yield host
    host.stop()


def events(host):
    QCoreApplication.processEvents()
    seen, host.events[:] = list(host.events), []
    return seen


def key(code):
    return next((k for k in Key if k.value.vk == code), None) or KeyCode(code)


def down(*codes):
    for code in codes:
        FakeListener.made[-1].on_press(key(code))


def up(*codes):
    for code in codes:
        FakeListener.made[-1].on_release(key(code))


# Validation


@pytest.mark.parametrize(
    "shortcut",
    ["", "  ", "Ctrl+Alt+Space", "Ctrl+Shift+F9", "Alt+V", "F8", "Meta+Left", "Ctrl+1"],
)
def test_accepts_supported_shortcuts(shortcut):
    validate_shortcut(shortcut)


@pytest.mark.parametrize(
    ("shortcut", "reason"),
    [
        ("Ctrl+K, Ctrl+C", "one key combination"),
        ("Esc", "reserved"),
        ("Ctrl+Esc", "reserved"),
        ("Ctrl+Alt", "can't be used"),
        ("nonsense", "can't be used"),
        ("F35", "can't be used"),
        ("Ctrl+Num+5", "can't be used"),
        ("V", "Add Ctrl"),
        ("Shift+V", "Add Ctrl"),
        ("Ctrl+V", "paste shortcut"),
    ],
)
def test_rejects_unusable_shortcuts(shortcut, reason):
    with pytest.raises(ValueError, match=reason):
        validate_shortcut(shortcut)


def test_ctrl_is_command_on_macos(monkeypatch):
    assert shortcuts._parse("Ctrl+Alt+Space") == ({"ctrl", "alt"}, "space")
    monkeypatch.setattr(shortcuts, "_PLATFORM", "darwin")
    assert shortcuts._parse("Ctrl+Alt+Space") == ({"cmd", "alt"}, "space")
    assert shortcuts._parse("Meta+F8") == ({"ctrl"}, "f8")


# Key handling


def test_press_ignores_repeats_and_releases_once(host, held):
    host.start("Ctrl+Alt+Space")
    held |= {"ctrl", "alt"}
    down(CTRL, ALT, SPACE, SPACE, SPACE)
    assert events(host) == ["pressed"]
    up(SPACE, ALT, CTRL)
    assert events(host) == ["released"]


def test_modifier_first_release_does_not_retrigger(host, held):
    host.start("Ctrl+Alt+Space")
    held |= {"ctrl", "alt"}
    down(CTRL, ALT, SPACE)
    up(CTRL)
    down(SPACE, CTRL, SPACE)  # Space keeps repeating while Ctrl goes down again.
    assert events(host) == ["pressed", "released"]
    up(SPACE)
    down(SPACE)
    assert events(host) == ["pressed"]


@pytest.mark.parametrize("extra", [{"ctrl"}, {"ctrl", "alt", "shift"}, {"ctrl", "alt_gr"}])
def test_only_the_exact_modifiers_match(host, held, extra):
    host.start("Ctrl+Alt+V")
    held |= extra
    down(V)
    up(V)
    assert events(host) == []


def test_modifier_stuck_by_a_locked_screen_recovers(host, held):
    host.start("F8")
    down(0x5B)  # Win+L: the key-up never arrives.
    down(F8)
    assert events(host) == ["pressed"]


def test_escape_cancels_once_and_release_still_follows(host, held):
    host.start("F8")
    down(F8, ESC, ESC)
    up(ESC, F8)
    assert events(host) == ["pressed", "cancelled", "released"]


def test_other_keys_never_leave_the_listener(host, held, monkeypatch):
    fed = []
    feed = shortcuts._Chord.feed
    monkeypatch.setattr(
        shortcuts._Chord,
        "feed",
        lambda self, *args: fed.append(args[0]) or feed(self, *args),
    )
    host.start("F8")
    down(0x41, 0x42)
    FakeListener.made[-1].on_press(None)
    assert fed == [] and events(host) == []


def test_signals_from_the_listener_thread_reach_the_gui_thread(host, held):
    threads = []
    host.pressed.connect(lambda: threads.append(threading.current_thread()))
    host.start("F8")
    worker = threading.Thread(target=down, args=(F8,))
    worker.start()
    worker.join()
    assert threads == []
    QCoreApplication.processEvents()
    assert threads == [threading.current_thread()]


# Lifecycle


def test_start_replaces_and_empty_disables(host, held):
    host.start("F8")
    first = FakeListener.made[-1]
    host.start("Alt+V")
    assert not first.running and FakeListener.made[-1].running
    host.start("")
    assert len(FakeListener.made) == 2 and not FakeListener.made[-1].running
    assert events(host) == []


def test_stop_releases_a_held_shortcut_and_drops_queued_events(host, held):
    host.start("F8")
    down(F8)
    assert events(host) == ["pressed"]
    host.stop()
    host.stop()
    assert events(host) == ["released"]
    host.start("F8")
    down(F8)
    host.stop()
    assert events(host) == []


def test_listener_stopped_before_its_thread_ran_ends_itself(host, held):
    host.start("F8")
    listener = FakeListener.made[-1]
    host.stop()
    assert listener.on_press(key(F8)) is False


def test_listener_can_exit_after_qt_has_deleted_its_owner(host, held):
    host.start("F8")
    listener = FakeListener.made[-1]
    host.stop()
    host.deleteLater()
    QCoreApplication.sendPostedEvents(host, QEvent.Type.DeferredDelete)
    listener.run()


def test_dead_listener_releases_then_reports(host, held):
    host.start("F8")
    down(F8)
    assert events(host) == ["pressed"]
    FakeListener.made[-1].run()
    released, (kind, message) = events(host)
    assert (released, kind) == ("released", "failed") and "stopped working" in message


def test_invalid_shortcut_fails_without_raising(host):
    host.start("Ctrl+V")
    [(kind, message)] = events(host)
    assert kind == "failed" and "paste shortcut" in message and not FakeListener.made


def test_unexpected_backend_error_is_friendly(host, monkeypatch):
    def broken(*_args):
        raise OSError("secret detail")

    monkeypatch.setattr(shortcuts, "_listen_pynput", broken)
    host.start("F8")
    assert events(host) == [("failed", shortcuts._UNAVAILABLE)]


# X11 and Wayland


class FakeDisplay:
    def pending_events(self):
        return 0

    """One key, 1 or ! depending on Shift, on keycode 10; Escape is on 9."""

    def __init__(self):
        self.down, self.closed = set(), False

    def keysym_to_keycode(self, keysym):
        return {ord("1"): 10, ord("!"): 10, ESC: 9}.get(keysym, 0)

    def keycode_to_keysym(self, _keycode, level):
        return (ord("1"), ord("!"), 0, 0)[level]

    def query_keymap(self):
        bits = [0] * 32
        for code in self.down:
            bits[code // 8] |= 1 << code % 8
        return bits

    def close(self):
        self.closed = True


@pytest.fixture
def x11(monkeypatch):
    display = FakeDisplay()
    monkeypatch.setattr(shortcuts, "_PLATFORM", "linux")
    monkeypatch.setattr(shortcuts, "_x11_display", lambda: display)
    monkeypatch.setattr(shortcuts, "_grab_x11", lambda *_: None)
    return display


def test_x11_matches_shifted_keys_and_ignores_auto_repeat(host, x11):
    host.start("Alt+Shift+1")
    x11.down = {10}
    down(SHIFT, 0xFFE7, ord("!"))  # With Shift down, X11 reports Alt as Meta.
    up(ord("!"))
    down(ord("!"))
    assert events(host) == ["pressed"]
    x11.down = set()
    up(ord("!"))
    assert events(host) == ["released"]


def test_x11_key_missing_from_layout(host, x11):
    host.start("Ctrl+Q")
    [(kind, message)] = events(host)
    assert kind == "failed" and "no Q key" in message and x11.closed


def test_wayland_is_explained(host, monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr(shortcuts, "_PLATFORM", "linux")
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    host.start("F8")
    [(kind, message)] = events(host)
    assert kind == "failed" and "Wayland" in message and "buttons" in message
    assert capture_target() is None


# macOS, with real event objects that are never posted


@pytest.fixture
def mac(monkeypatch):
    quartz = pytest.importorskip("Quartz")
    services = pytest.importorskip("HIServices")
    fake = SimpleNamespace(callback=None, enabled=[], posted=[], tap="tap", allowed=True)

    def create(_tap, _place, option, _mask, callback, _context):
        assert option == quartz.kCGEventTapOptionListenOnly
        fake.callback = callback
        return fake.tap

    replacements = {
        "CGEventTapCreate": create,
        "CGEventTapEnable": lambda _tap, on: fake.enabled.append(on),
        "CGEventPost": lambda _tap, event: fake.posted.append(event),
        "CFMachPortCreateRunLoopSource": lambda *_: "source",
        "CFRunLoopAddSource": lambda *_: None,
        "CFRunLoopRemoveSource": lambda *_: None,
        "CFMachPortInvalidate": lambda _tap: None,
        "CGPreflightListenEventAccess": lambda: fake.allowed,
        "CGPreflightPostEventAccess": lambda: fake.allowed,
    }
    for name, replacement in replacements.items():
        monkeypatch.setattr(quartz, name, replacement)
    monkeypatch.setattr(services, "AXIsProcessTrusted", lambda: fake.allowed)
    monkeypatch.setattr(shortcuts, "_PLATFORM", "darwin")
    monkeypatch.setattr(shortcuts, "_mac_key_code", lambda *_: 9)

    def send(code, is_down, flags=0, repeat=0, kind=None):
        event = quartz.CGEventCreateKeyboardEvent(None, code, is_down)
        quartz.CGEventSetFlags(event, flags)
        quartz.CGEventSetIntegerValueField(event, quartz.kCGKeyboardEventAutorepeat, repeat)
        default = quartz.kCGEventKeyDown if is_down else quartz.kCGEventKeyUp
        fake.callback(None, default if kind is None else kind, event, None)

    fake.send, fake.quartz = send, quartz
    return fake


def test_mac_option_letter_and_modifier_first_release(host, mac):
    option = mac.quartz.kCGEventFlagMaskAlternate
    host.start("Alt+V")
    mac.send(9, True, option)
    mac.send(9, True, option, repeat=1)
    mac.send(58, True, 0, kind=mac.quartz.kCGEventFlagsChanged)
    mac.send(9, False)
    assert events(host) == ["pressed", "released"]


def test_mac_recovers_when_the_tap_times_out(host, mac):
    option = mac.quartz.kCGEventFlagMaskAlternate
    host.start("Alt+V")
    mac.send(9, True, option)
    mac.enabled.clear()
    mac.send(0, False, kind=mac.quartz.kCGEventTapDisabledByTimeout)
    assert mac.enabled == [True]
    mac.send(9, True, option, repeat=1)
    assert events(host) == ["pressed", "released"]


@pytest.mark.parametrize("problem", [{"allowed": False}, {"tap": None}])
def test_mac_permission_is_explained(host, mac, problem):
    vars(mac).update(problem)
    host.start("Alt+V")
    [(kind, message)] = events(host)
    assert kind == "failed" and "Input Monitoring" in message


def test_mac_paste_sends_command_v(mac, clipboard, target):
    paste_text("hello", target)
    field = mac.quartz.kCGKeyboardEventKeycode
    assert [
        (
            mac.quartz.CGEventGetType(event),
            mac.quartz.CGEventGetIntegerValueField(event, field),
            mac.quartz.CGEventGetFlags(event),
        )
        for event in mac.posted
    ] == [
        (kind, 9, mac.quartz.kCGEventFlagMaskCommand)
        for kind in (mac.quartz.kCGEventKeyDown, mac.quartz.kCGEventKeyUp)
    ]


def test_mac_paste_without_permission_leaves_the_clipboard(mac, clipboard, target):
    mac.allowed = False
    with pytest.raises(RuntimeError, match="Accessibility"):
        paste_text("hello", target)
    assert clipboard.text() == "original" and not mac.posted


# Paste


@pytest.fixture
def clipboard(monkeypatch):
    fake = FakeClipboard()
    fake.copy_elsewhere("original")
    monkeypatch.setattr(shortcuts, "_clipboard", lambda: fake)
    monkeypatch.setattr(shortcuts, "_RESTORE_MS", 0)
    return fake


@pytest.fixture
def target(monkeypatch):
    target = shortcuts._Target(os.getpid() + 1, 7)
    monkeypatch.setattr(shortcuts, "_frontmost", lambda: target)
    return capture_target()


def test_paste_sends_ctrl_v_then_restores_every_format(clipboard, target, qtbot):
    clipboard.mime.setHtml("<b>original</b>")
    paste_text("hello", target)
    assert clipboard.text() == "hello"
    assert FakeController.sent == [
        ("down", "ctrl"),
        ("down", V),
        ("up", V),
        ("up", "ctrl"),
    ]
    qtbot.waitUntil(lambda: clipboard.text() == "original")
    assert clipboard.mime.html() == "<b>original</b>"


def test_restore_keeps_something_copied_meanwhile(clipboard, target, qtbot):
    paste_text("hello", target)
    clipboard.copy_elsewhere("newer")
    qtbot.wait(20)
    assert clipboard.text() == "newer"


def test_second_paste_still_restores_the_original(clipboard, target, qtbot):
    paste_text("one", target)
    paste_text("two", target)
    assert clipboard.text() == "two"
    qtbot.waitUntil(lambda: clipboard.text() == "original")


def test_empty_clipboard_is_emptied_again(clipboard, target, qtbot):
    clipboard.mime = QMimeData()
    paste_text("hello", target)
    qtbot.waitUntil(lambda: clipboard.text() == "")


def test_refuses_an_unknown_target(clipboard):
    with pytest.raises(RuntimeError, match="doesn't know which app"):
        paste_text("hello", None)
    assert clipboard.text() == "original" and not FakeController.sent


@pytest.mark.parametrize("window", [8, None])
def test_refuses_a_switched_window(clipboard, target, monkeypatch, window):
    now = window and target._replace(window=window)
    monkeypatch.setattr(shortcuts, "_frontmost", lambda: now)
    with pytest.raises(RuntimeError, match="window changed"):
        paste_text("hello", target)
    assert clipboard.text() == "original" and not FakeController.sent


def test_switch_during_paste_restores_and_sends_nothing(clipboard, target, monkeypatch):
    seen = iter([target, None])
    monkeypatch.setattr(shortcuts, "_frontmost", lambda: next(seen))
    with pytest.raises(RuntimeError, match="window changed"):
        paste_text("hello", target)
    assert clipboard.text() == "original" and not FakeController.sent


def test_never_targets_itself(clipboard, monkeypatch):
    own = shortcuts._Target(os.getpid(), 7)
    monkeypatch.setattr(shortcuts, "_frontmost", lambda: own)
    assert capture_target() is None
    with pytest.raises(RuntimeError):
        paste_text("hello", own)
    assert not FakeController.sent


def test_failed_keystroke_restores_and_is_friendly(clipboard, target, monkeypatch):
    def broken(*_args):
        raise OSError("blocked")

    monkeypatch.setattr(FakeController, "press", broken)
    with pytest.raises(RuntimeError, match="couldn't paste"):
        paste_text("hello", target)
    assert clipboard.text() == "original"


def test_paste_refuses_to_send_keys_while_modifiers_are_held(clipboard, target, monkeypatch):
    monkeypatch.setattr(shortcuts, "modifiers_down", lambda: True)
    with pytest.raises(RuntimeError, match="Let go"):
        paste_text("again", target)
    assert not FakeController.sent
    assert clipboard.text() == "original"


def test_locked_clipboard_cannot_paste_previous_text(clipboard, target, monkeypatch):
    monkeypatch.setattr(clipboard, "setMimeData", lambda mime: None)
    with pytest.raises(RuntimeError, match="clipboard"):
        paste_text("hello", target)
    with pytest.raises(RuntimeError, match="clipboard"):
        shortcuts.copy_text("hello")
    assert clipboard.text() == "original"
    assert not FakeController.sent
    assert shortcuts._lease is None


def test_clipboard_restoration_on_quit_and_mac_change_count(clipboard, target, monkeypatch):
    monkeypatch.setattr(shortcuts, "_PLATFORM", "darwin")
    monkeypatch.setattr(shortcuts, "_paste_sender", lambda: lambda: None)
    monkeypatch.setattr(clipboard, "ownsClipboard", lambda: False)
    paste_text("hello", target)
    shortcuts.restore_clipboard()
    assert clipboard.text() == "original"
    paste_text("same text", target)
    clipboard.copy_elsewhere("same text")
    monkeypatch.setattr(shortcuts, "_mac_change_count", lambda: 124)
    shortcuts.restore_clipboard()
    assert clipboard.text() == "same text"


def test_copy_during_a_lease_is_not_undone(clipboard, target, qtbot):
    paste_text("hello", target)
    assert any(
        "ExcludeClipboardContentFromMonitorProcessing" in f for f in clipboard.mime.formats()
    )
    shortcuts.copy_text("hello")
    qtbot.wait(10)
    assert clipboard.text() == "hello"


def test_windows_filter_only_swallows_the_matched_key_until_release(host, held):
    host.start("Ctrl+Shift+Space")
    listener = FakeListener.made[-1]
    space = SimpleNamespace(vkCode=SPACE)
    assert listener.filter(0x100, SimpleNamespace(vkCode=0x41)) is True
    assert listener.filter(0x100, space) is False
    listener.filter(0x101, space)
    assert not listener.hidden and not events(host)
    held.update({"ctrl", "shift"})
    listener.filter(0x100, space)
    listener.filter(0x100, space)
    held.clear()
    up(CTRL)
    listener.filter(0x100, space)
    listener.filter(0x101, space)
    assert events(host) == ["pressed", "released"]
    assert listener.hidden == 4
    listener.filter(0x100, space)
    listener.filter(0x101, space)
    assert listener.hidden == 4


def test_paste_needs_the_gui_thread():
    errors = []

    def work():
        try:
            paste_text("hello", None)
        except RuntimeError as error:
            errors.append(str(error))

    worker = threading.Thread(target=work)
    worker.start()
    worker.join()
    assert len(errors) == 1 and "thread" in errors[0]


# Window lookup


def test_windows_frontmost(monkeypatch):
    monkeypatch.undo()

    class Function:
        def __init__(self, call):
            self.call = call

        def __call__(self, *args):
            return self.call(*args)

    def process_id(_window, pid):
        pid._obj.value = 42

    user32 = SimpleNamespace(
        GetForegroundWindow=Function(lambda: 7),
        GetWindowThreadProcessId=Function(process_id),
        GetAsyncKeyState=lambda code: -32768 if code == 0xA5 else 0,
    )
    monkeypatch.setattr(ctypes, "WinDLL", lambda _name: user32, raising=False)
    monkeypatch.setattr(shortcuts, "_PLATFORM", "win32")
    assert capture_target() == (42, 7)
    assert shortcuts._windows_modifiers() == {"alt_gr"}
    user32.GetForegroundWindow.call = lambda: None
    assert capture_target() is None


def test_mac_frontmost_notices_a_window_in_front(monkeypatch):
    quartz = pytest.importorskip("Quartz")
    appkit = pytest.importorskip("AppKit")
    app = SimpleNamespace(processIdentifier=lambda: 42)
    workspace = SimpleNamespace(frontmostApplication=lambda: app)
    monkeypatch.setattr(appkit, "NSWorkspace", SimpleNamespace(sharedWorkspace=lambda: workspace))

    def show(*windows):
        keys = (quartz.kCGWindowOwnerPID, quartz.kCGWindowNumber, quartz.kCGWindowLayer)
        listed = [dict(zip(keys, window, strict=True)) for window in windows]
        monkeypatch.setattr(quartz, "CGWindowListCopyWindowInfo", lambda *_: listed)
        return shortcuts._mac_frontmost()

    before = show((9, 1, 25), (42, 2, 0), (42, 3, 0))
    assert before.pid == 42
    assert before == show((42, 2, 0), (42, 3, 0))
    assert before != show((42, 3, 0), (42, 2, 0))
    assert before != show((50, 4, 0), (42, 2, 0))


def test_lookup_failure_means_unknown(monkeypatch):
    monkeypatch.undo()

    def broken():
        raise OSError("no display")

    monkeypatch.setattr(shortcuts, "_PLATFORM", "linux")
    monkeypatch.setattr(shortcuts, "_is_wayland", lambda: False)
    monkeypatch.setattr(shortcuts, "_x11_display", broken)
    assert capture_target() is None
