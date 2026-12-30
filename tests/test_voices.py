"""The Voices page: connecting a service, the list, and samples."""

import threading

import pytest
from helpers import KEY, MOUSE, MP3
from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, Qt
from PySide6.QtGui import QAccessible, QKeyEvent, QMouseEvent
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QLabel,
    QLineEdit,
    QListView,
)

from s4ts import audio, eleven, style
from s4ts.catalog import FIRST_VOICE, Voice
from s4ts.placement import SMALLEST
from s4ts.voices import HEIGHT
from s4ts.window import HISTORY, VOICES

ADA = Voice("a", "Ada", "British female", "https://example.com/ada.mp3")
BO = Voice("b", "Bo", "British male", "https://example.com/bo.mp3")
CY = Voice("c", "Cy", "American male", "https://example.com/cy.mp3")


@pytest.fixture
def account(monkeypatch):
    """What ElevenLabs answers for each key: voices, or an error to raise."""
    answers = {KEY: [ADA, BO, CY]}

    def list_voices(key):
        answer = answers[key]
        if callable(answer):
            answer = answer()
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(eleven, "list_voices", list_voices)
    return answers


@pytest.fixture
def voices(desktop, account, monkeypatch, qtbot):
    """Open the Voices page with a working key and Cy in use."""

    def open_page(**cfg):
        monkeypatch.setenv("ELEVENLABS_API_KEY", KEY)
        window = desktop(**{"voice_id": "c", "voice_name": "Cy"} | cfg)
        window.show_side(VOICES)
        qtbot.waitUntil(window.voices.reload.isEnabled)
        return window

    return open_page


@pytest.fixture
def heard(monkeypatch):
    """Samples that play until they are stopped, as (sound, output, cancel)."""
    log = []

    def play(sound, output, volume, cancel, meter, *, private):
        assert private  # It may only play where no call can hear it.
        log.append((sound, output, cancel))
        meter(0.7)
        cancel.wait(5)
        meter(0.4)  # The audio thread can be a moment behind.

    monkeypatch.setattr(audio, "play", play)
    monkeypatch.setattr(eleven, "fetch_sample", lambda url: MP3 + url.encode())
    return log


def connect(window, qtbot, key):
    window.voices.key.setText(key)
    qtbot.keyClick(window.voices.key, Qt.Key.Key_Return)


def spot(panel, row, x=100):
    """A point in a row. A negative x counts from the right, where the sample button is."""
    rect = panel.list.visualRect(panel.model.index(row))
    return QPoint(x if x >= 0 else rect.right() + x, rect.center().y())


SAMPLE = -38


# Connecting


def test_first_run_puts_the_cursor_in_the_key_field(desktop, qtbot):
    window = desktop()
    assert window.focusWidget() is window.voices.key


def test_first_run_names_the_permissions_as_elevenlabs_does(desktop):
    window = desktop()
    shown = {part.text() for part in window.voices.findChildren(QLabel) if part.isVisible()}
    assert {"Text to Speech", "Voices", "Speech to Text", "Access", "Read"} <= shown
    assert any("Scribe" in text for text in shown)
    assert not window.voices.back.isVisible()


def test_a_rejected_key_is_not_offered_for_saving(desktop, account, qtbot):
    account["bad"] = eleven.RejectedKeyError()
    window = desktop()
    panel = window.voices
    connect(window, qtbot, "bad")
    qtbot.waitUntil(panel.trouble.isVisible)
    assert "rejected" in panel.trouble.text() and not panel.anyway.isVisible()
    assert not panel.refused and not window.keys["elevenlabs"]  # It isn't in use.


def test_a_rejected_key_can_be_replaced_or_kept(desktop, account, qtbot):
    account["old"] = eleven.RejectedKeyError()  # It worked once, and was deleted since.
    window = desktop(voice_id="c", voice_name="Cy")
    panel = window.voices
    window._save({}, {"elevenlabs": "old"})
    qtbot.waitUntil(lambda: panel.refused)
    assert "rejected" in panel.status.text() and "voice ID" not in panel.status.text()

    qtbot.mouseClick(panel.change, MOUSE)
    assert window.focusWidget() is panel.key
    assert not panel.key.text()
    window._save({"volume": 0.5})  # Another change doesn't close the page.
    assert panel.key.isVisible()
    panel.key.setText("half a k")
    qtbot.mouseClick(panel.back, MOUSE)
    assert panel.status.isVisible() and panel.change.isVisible()
    assert window.keys["elevenlabs"] == "old"

    qtbot.mouseClick(panel.change, MOUSE)
    assert not panel.key.text()
    connect(window, qtbot, KEY)
    qtbot.waitUntil(lambda: window.keys["elevenlabs"] == KEY)
    assert panel.model.rows == [ADA, BO, CY]
    assert not panel.refused and not panel.status.isVisible() and not panel.change.isVisible()


def test_the_same_key_can_be_tried_again_after_a_fix(desktop, account, qtbot):
    account["old"] = eleven.ElevenLabsError("Your key has no access to Voices.")
    window = desktop(voice_id="c", voice_name="Cy")
    panel = window.voices
    connect(window, qtbot, "old")
    qtbot.waitUntil(panel.anyway.isVisible)
    qtbot.mouseClick(panel.anyway, MOUSE)
    qtbot.waitUntil(panel.change.isVisible)
    assert not panel.refused
    qtbot.mouseClick(panel.change, MOUSE)
    account["old"] = [ADA]
    connect(window, qtbot, "old")
    qtbot.waitUntil(panel.list.isVisible)
    assert ADA in panel.model.rows and not panel.status.isVisible()


def test_a_rejected_key_from_the_environment_says_where_to_change_it(voices, account, qtbot):
    account[KEY] = eleven.RejectedKeyError()
    panel = voices().voices
    assert panel.refused
    assert "ELEVENLABS_API_KEY" in panel.status.text()
    assert not panel.change.isVisible()  # A key entered here would have no effect.
    panel.change_key()
    assert not panel.key.isVisible()


def test_only_the_key_that_was_tried_is_offered_for_saving(desktop, account, qtbot):
    account["old"] = eleven.ElevenLabsError("No access to Voices.")
    window = desktop()
    panel = window.voices
    connect(window, qtbot, "old")
    qtbot.waitUntil(panel.anyway.isVisible)
    panel.key.setText("")
    assert not panel.anyway.isVisible() and not panel.trouble.isVisible()


@pytest.mark.parametrize("meanwhile", ["edit", "keep", "service"])
def test_an_answer_that_is_no_longer_wanted_saves_nothing(desktop, account, qtbot, meanwhile):
    answer, asked = threading.Event(), []

    def slow():
        asked.append(1)
        answer.wait(5)
        return [ADA]

    account["slow"] = slow
    window = desktop(voice_id="c", voice_name="Cy")
    panel = window.voices
    connect(window, qtbot, KEY)
    qtbot.waitUntil(lambda: window.keys["elevenlabs"] == KEY)
    panel.change_key()
    connect(window, qtbot, "slow")
    qtbot.keyClick(panel.key, Qt.Key.Key_Return)  # Impatience doesn't ask twice.
    qtbot.waitUntil(lambda: bool(asked))
    if meanwhile == "edit":
        panel.key.setText("other")
        assert panel.join.isEnabled()
    elif meanwhile == "keep":
        qtbot.mouseClick(panel.back, MOUSE)
    else:
        window._save({"provider": "sixtydb"})
    answer.set()
    qtbot.wait(100)
    assert asked == [1]
    assert window.keys["elevenlabs"] == KEY
    assert window.cfg["provider"] == ("sixtydb" if meanwhile == "service" else "elevenlabs")


def fail(*_):
    raise RuntimeError("The disk is full.")


def test_a_full_disk_does_not_hold_back_a_key(desktop, monkeypatch, account, qtbot):
    window = desktop()
    monkeypatch.setattr(window.store, "write_settings", fail)
    connect(window, qtbot, KEY)
    qtbot.waitUntil(lambda: "disk is full" in window.status.text())
    assert window.keys["elevenlabs"] == KEY  # Keys aren't kept with the settings.
    assert window.cfg["voice_id"] == window.store.read_settings().get("voice_id", FIRST_VOICE)
    window.preferences()
    window._commit(window.cfg, {"elevenlabs": ""})
    assert not window.keys["elevenlabs"]


def test_a_key_that_could_not_be_saved_stays_in_the_field(desktop, monkeypatch, account, qtbot):
    window = desktop()
    monkeypatch.setattr(window.session, "configure", fail)
    connect(window, qtbot, KEY)
    qtbot.waitUntil(lambda: "disk is full" in window.status.text())
    assert window.voices.key.isVisible() and window.voices.key.text() == KEY
    assert not window.voices.voices


def test_loading_the_voices_leaves_the_figure_of_a_sample(voices, heard, qtbot):
    window = voices()
    panel, shown = window.voices, []
    panel.play_sample(ADA)
    qtbot.waitUntil(lambda: bool(heard))
    window.plate.show_voice = shown.append
    panel.load()
    qtbot.waitUntil(panel.reload.isEnabled)
    window._save({"volume": 0.5})
    assert panel.playing_id == "a" and not shown
    panel.stop_sample()


# The list


def test_a_failed_load_is_explained_until_one_succeeds(voices, account, qtbot):
    account[KEY] = eleven.ElevenLabsError("The connection failed.")
    window = voices()
    panel, told = window.voices, []
    panel.loaded.connect(lambda: told.append(panel.refused))
    for query in ("", "e", "nobody", ""):
        panel.search.setText(query)
        assert panel.status.isVisible()
        assert "connection failed" in panel.status.text() and "voice ID" in panel.status.text()
    panel.search.setText("NEWID123")
    qtbot.keyClick(panel.search, Qt.Key.Key_Return)
    assert window.cfg["voice_id"] == "NEWID123"
    panel.search.clear()

    qtbot.mouseClick(panel.reload, MOUSE)
    qtbot.waitUntil(lambda: told == [False])
    assert panel.status.isVisible()
    account[KEY] = [ADA]
    qtbot.mouseClick(panel.reload, MOUSE)
    assert "Loading" in panel.status.text()
    panel.search.setText("x")
    assert "Loading" in panel.status.text()
    panel.search.clear()
    qtbot.waitUntil(lambda: len(told) == 2)
    assert not panel.status.isVisible() and not panel.change.isVisible()


def test_voices_of_an_old_key_never_appear_under_a_new_one(desktop, account, qtbot):
    answer = threading.Event()
    window = desktop(voice_id="c", voice_name="Cy")
    panel = window.voices
    connect(window, qtbot, KEY)
    qtbot.waitUntil(lambda: ADA in panel.model.rows)

    def slow():
        answer.wait(5)
        return [BO]

    account["new"] = slow
    window._save({}, {"elevenlabs": "new"})
    assert [voice.name for voice in panel.model.rows] == ["Cy"]  # Only the one in use.
    account["newer"] = [ADA]
    told = []
    panel.loaded.connect(lambda: told.append(list(panel.voices)))
    window._save({}, {"elevenlabs": "newer"})
    qtbot.waitUntil(lambda: bool(told))
    answer.set()
    qtbot.wait(100)
    assert told == [[ADA]]
    assert panel.voices == [ADA]


def test_a_refusal_ends_with_its_key(desktop, account, qtbot):
    account["old"] = eleven.RejectedKeyError()
    account["new"] = [ADA]
    window = desktop(voice_id="c", voice_name="Cy")
    window._save({}, {"elevenlabs": "old"})
    qtbot.waitUntil(lambda: window.voices.refused)
    window.show_side(HISTORY)
    window._save({}, {"elevenlabs": "new"})
    assert not window.voices.refused


def test_enter_takes_a_voice_only_if_it_is_clear_which(voices, qtbot):
    window = voices()
    panel = window.voices
    panel.search.setFocus()
    qtbot.keyClick(panel.search, Qt.Key.Key_Return)
    assert window.cfg["voice_id"] == "c" and window.focusWidget() is panel.search
    panel.search.setText("british")
    qtbot.keyClick(panel.search, Qt.Key.Key_Return)
    assert window.cfg["voice_id"] == "c"
    assert window.focusWidget() is panel.list
    held = QKeyEvent(
        QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier, "", True
    )
    QApplication.sendEvent(panel.list, held)
    assert window.cfg["voice_id"] == "c"
    qtbot.keyClick(panel.list, Qt.Key.Key_Down)
    qtbot.keyClick(panel.list, Qt.Key.Key_Return)
    assert window.cfg["voice_id"] == "b"
    panel.search.setText("ada")
    qtbot.keyClick(panel.search, Qt.Key.Key_Return)
    assert window.cfg["voice_id"] == "a"


def test_only_a_whole_left_click_acts(voices, heard, qtbot):
    window = voices()
    panel = window.voices
    view = panel.list.viewport()
    for button in (Qt.MouseButton.RightButton, Qt.MouseButton.MiddleButton):
        for x in (100, SAMPLE):
            qtbot.mouseClick(view, button, pos=spot(panel, 0, x))
    for start, end in ((100, 100), (SAMPLE, SAMPLE), (100, SAMPLE), (SAMPLE, 100)):
        qtbot.mousePress(view, MOUSE, pos=spot(panel, 0, start))
        qtbot.mouseRelease(view, MOUSE, pos=spot(panel, int(start == end), end))
    assert window.cfg["voice_id"] == "c" and not panel.playing_id
    qtbot.mouseClick(view, MOUSE, pos=spot(panel, 1, SAMPLE))
    assert window.cfg["voice_id"] == "c" and panel.playing_id == "b"
    qtbot.mouseClick(view, MOUSE, pos=spot(panel, 0))
    assert window.cfg["voice_id"] == "a" and not panel.playing_id


def test_a_row_follows_the_pointer_to_its_sample_button(voices, qtbot):
    panel = voices().voices
    view, painted = panel.list.viewport(), []

    class Watch(QObject):
        def eventFilter(self, _, event):
            if event.type() == QEvent.Type.Paint:
                painted.append(event.region().boundingRect())
            return False

    watch = Watch()
    view.installEventFilter(watch)

    def move(x):
        point = QPointF(spot(panel, 0, x))
        none = Qt.MouseButton.NoButton
        event = QMouseEvent(
            QEvent.Type.MouseMove,
            point,
            view.mapToGlobal(point),
            none,
            none,
            Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(view, event)
        qtbot.wait(30)

    move(100)
    painted.clear()
    move(SAMPLE)
    assert painted and all(area.contains(spot(panel, 0, SAMPLE)) for area in painted)


def test_screen_readers_hear_which_voice_is_in_use(voices, qtbot):
    window = voices()
    panel = window.voices

    def read():
        table = QAccessible.queryAccessibleInterface(panel.list)
        return [table.child(i).text(QAccessible.Text.Name) for i in range(table.childCount())]

    assert read() == ["Ada, British female", "Bo, British male", "Cy, American male, in use"]
    changed = []
    panel.model.dataChanged.connect(lambda *_: changed.append(1))
    panel.choose(ADA)
    assert changed
    assert read() == ["Ada, British female, in use", "Bo, British male", "Cy, American male"]
    window._save({"speak": False})
    assert not any("in use" in name for name in read())


def test_every_control_has_a_name(desktop):
    panel = desktop().voices
    for kind in (QAbstractButton, QLineEdit, QListView):
        for control in panel.findChildren(kind):
            named = QAccessible.queryAccessibleInterface(control).text(QAccessible.Text.Name)
            assert named, control


def test_very_long_names_fit_and_can_be_read(voices, account, qtbot):
    name = "Wolfeschlegelsteinhausen<b>bergerdorff " * 12
    account[KEY] = [Voice("long", name.strip(), "d" * 160, ADA.sample), CY]
    window = voices()
    panel = window.voices
    window.resize(window.minimumSize())
    qtbot.wait(20)
    size = window.size()
    index = panel.model.index(0)
    assert panel.list.visualRect(index).height() == HEIGHT
    tip = index.data(Qt.ItemDataRole.ToolTipRole)
    assert "&lt;b&gt;" in tip and "d" * 160 in tip and "Voice ID long" in tip
    panel.search.setText("W" * 500)
    qtbot.wait(20)
    assert window.size() == size and panel.status.text() == f"No voices match “{'W' * 39}…”."


@pytest.mark.parametrize("size", [(860, 540), SMALLEST.toTuple()])
def test_nothing_on_the_connect_page_is_cut_off(desktop, account, qtbot, size):
    longest = eleven._lacking({}, "voices_read")
    account["old"] = eleven.ElevenLabsError(longest)
    window = desktop()
    window.resize(*size)
    connect(window, qtbot, "old")
    panel = window.voices
    qtbot.waitUntil(panel.anyway.isVisible)
    panel.back.show()
    qtbot.wait(20)
    scroll = panel.pages.currentWidget()
    page = scroll.widget()
    for part in filter(QLabel.isVisible, page.findChildren(QLabel)):
        assert part.width() <= page.width() and part.height() >= part.heightForWidth(part.width())
        assert part.geometry().bottom() <= page.height()
    for part in (panel.key, panel.join):
        assert part.height() >= part.sizeHint().height()
    # It only scrolls where it has to, and then Tab still brings everything into view.
    assert (scroll.verticalScrollBar().maximum() == 0) is (size[1] >= 540)
    assert page.width() <= scroll.viewport().width()
    panel.back.setFocus(Qt.FocusReason.TabFocusReason)
    scroll.ensureWidgetVisible(panel.back)
    spot = panel.back.mapTo(scroll.viewport(), panel.back.rect().center())
    assert scroll.viewport().rect().contains(spot)


# Text only


def _looks_on(switch):
    """What it shows, whatever it is: a filled track means on."""
    shot = switch.grab().toImage()
    ratio, look = shot.devicePixelRatio(), style.finish()
    spot = round((switch.width() - 22) * ratio), round((switch.height() // 2 - 6) * ratio)
    shown = shot.pixelColor(*spot).name().upper()
    assert shown in {look.key, look.field}
    return shown == look.key


@pytest.mark.parametrize("still", [False, True])
@pytest.mark.parametrize("how", ["chosen", "failed", "reopened"])
def test_the_switch_never_shows_the_wrong_mode(voices, monkeypatch, qtbot, how, still):
    monkeypatch.setattr(style, "calm", lambda: still)
    window = voices(speak=how != "reopened")
    switch = window.voices.quiet
    if how == "chosen":
        qtbot.mouseClick(switch, MOUSE)
        qtbot.waitUntil(lambda: _looks_on(switch))
        assert not window.cfg["speak"]
        window.voices.choose(ADA)  # That speaks again.
    elif how == "failed":

        def full(_):
            raise RuntimeError("Disk full")

        monkeypatch.setattr(window.store, "write_settings", full)
        qtbot.mouseClick(switch, MOUSE)
        assert "Disk full" in window.status.text()
    qtbot.waitUntil(lambda: switch._flow.state() == switch._flow.State.Stopped)
    assert window.cfg["speak"] is (how != "reopened")
    assert switch.isChecked() == _looks_on(switch) == (not window.cfg["speak"])


def test_leaving_a_switch_with_the_button_down_changes_nothing(voices, qtbot):
    window = voices()
    switch = window.voices.quiet
    for away in (QPoint(8, -70), QPoint(8, switch.height() + 40)):
        qtbot.mousePress(switch, MOUSE, pos=QPoint(8, 8))
        qtbot.mouseMove(switch, away)
        qtbot.mouseRelease(switch, MOUSE, pos=away)
        assert window.cfg["speak"] and not switch.isChecked()
    qtbot.mouseClick(switch, MOUSE, pos=QPoint(8, 8))  # Its words are part of it.
    assert not window.cfg["speak"]


# Samples


def test_a_sample_stops_when_the_page_is_left(voices, heard, qtbot):
    window = voices()
    panel = window.voices
    panel.play_sample(ADA)
    qtbot.waitUntil(lambda: panel.level == 0.7)
    window.show_side(HISTORY)
    assert not panel.playing_id and not panel.level
    assert heard[0][2].is_set()


def test_a_sample_stops_when_its_key_goes(voices, heard, monkeypatch, qtbot):
    window = voices()
    panel = window.voices
    panel.play_sample(ADA)
    qtbot.waitUntil(lambda: bool(heard))
    monkeypatch.delenv("ELEVENLABS_API_KEY")
    window._save({}, {"elevenlabs": ""})
    assert not panel.playing_id and heard[0][2].is_set()


def test_a_slow_sample_gives_way_to_a_newer_one(voices, heard, monkeypatch, qtbot):
    ready, fetched = threading.Event(), []

    def fetch(url):
        if url == ADA.sample:
            ready.wait(5)
        fetched.append(url)
        return MP3 + url.encode()

    monkeypatch.setattr(eleven, "fetch_sample", fetch)
    window = voices()
    panel = window.voices
    panel.play_sample(ADA)
    panel.play_sample(BO)
    qtbot.waitUntil(lambda: len(heard) == 1)
    ready.set()
    qtbot.waitUntil(lambda: len(fetched) == 2)
    qtbot.wait(50)
    assert panel.playing_id == "b"
    playing = [sound for sound, _, cancel in heard if not cancel.is_set()]
    assert playing == [MP3 + BO.sample.encode()]
    panel.stop_sample()
    qtbot.wait(50)
    assert not panel.level


def test_a_sample_is_not_played_into_a_call(voices, heard, monkeypatch, qtbot):
    asked = []

    def default_output():
        asked.append(threading.current_thread() is threading.main_thread())
        return "BlackHole 2ch"

    monkeypatch.setattr(audio, "default_output", default_output)
    window = voices()
    window.voices.play_sample(ADA)
    qtbot.waitUntil(lambda: "BlackHole 2ch" in window.status.text())
    assert "sound settings" in window.status.text()
    assert asked == [False]  # Asking the audio system can take a while.
    assert not heard and not window.voices.playing_id

    monkeypatch.setattr(audio, "default_output", lambda: "MacBook Pro Speakers")
    window.voices.play_sample(ADA)
    qtbot.waitUntil(lambda: bool(heard))
    assert heard[0][1] == ""


def test_only_the_latest_samples_are_kept(voices, heard, monkeypatch, qtbot):
    fetched = []
    monkeypatch.setattr(eleven, "fetch_sample", lambda url: fetched.append(url) or MP3)
    panel = voices().voices
    samples = [Voice(str(i), "V", "", f"https://example.com/{i}") for i in range(9)]
    for voice in [*samples, samples[8], samples[0]]:
        before = len(heard)
        panel.play_sample(voice)
        qtbot.waitUntil(lambda n=before: len(heard) > n)
        panel.stop_sample()
    assert fetched == [*(voice.sample for voice in samples), samples[0].sample]


# 60dB


def test_a_60db_voice_is_not_removed_or_overwritten_by_accident(desktop, qtbot):
    window = desktop(provider="sixtydb", sixtydb_voice_id="kept")
    window.show_side(VOICES)
    panel = window.voices
    assert panel.sixty.text() == "kept"
    panel.sixty.clear()
    qtbot.keyClick(panel.sixty, Qt.Key.Key_Return)
    assert window.cfg["sixtydb_voice_id"] == "kept"
    qtbot.keyClicks(panel.sixty, "fresh")
    window._save({"volume": 0.5})
    assert panel.sixty.text() == "fresh"
    qtbot.keyClick(panel.sixty, Qt.Key.Key_Return)
    assert window.cfg["sixtydb_voice_id"] == "fresh"
