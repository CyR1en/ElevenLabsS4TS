"""Settings: what is saved, what isn't and why, and nothing lost without asking."""

import json
import sys
import threading
import time

import pytest
from helpers import CABLE, KEY, MOUSE, said, say
from PySide6.QtCore import Qt
from PySide6.QtGui import QAccessible
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QKeySequenceEdit,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSlider,
    QToolButton,
)

from s4ts import audio, cables, local
from s4ts.engine import Engine
from s4ts.preferences import CALLS, RECOGNITION, SECTIONS, SHORTCUT, TEXT, VOICE
from s4ts.window import HISTORY, SETTINGS

DAY = 86400
LONG_WORD = "a very long phrase that goes on for more than fifty characters"


class Ring:
    """Stands in for the key store of the system."""

    def __init__(self):
        self.held = {}
        self.refuses = False

    def get_password(self, _, name):
        return self.held.get(name)

    def set_password(self, _, name, value):
        if self.refuses:
            raise RuntimeError("locked")
        self.held[name] = value

    def delete_password(self, _, name):
        if self.refuses:
            raise RuntimeError("locked")
        del self.held[name]


@pytest.fixture
def ask(monkeypatch):
    """Answer questions, and note what they said."""

    class Answers(list):
        yes = False

    asked = Answers()
    monkeypatch.setattr(
        "s4ts.preferences.confirm",
        lambda _, title, question, action: asked.append((question, action)) or asked.yes,
    )
    return asked


@pytest.fixture
def ring(desktop, monkeypatch):
    held = Ring()
    monkeypatch.setattr("s4ts.storage.Store._keyring", held)
    opened = desktop

    def open_window(**cfg):
        window = opened(**cfg)
        window.store.__dict__.pop("_keyring", None)
        window.keys.update({name: window.store.key(name) for name in window.keys})
        window._refresh()
        return window

    return held, open_window


def pick(combo, value):
    combo.setCurrentIndex(combo.findData(value))


def reason(settings, key):
    label = settings.problems[key][2]
    return label.text() if label.isVisible() else ""


def lines_from(tmp_path, *ages):
    now = int(time.time())
    entries = [{"at": now - age, "text": f"{age // DAY} days", "voice": ""} for age in ages]
    (tmp_path / "history.json").write_text(json.dumps({"entries": entries}), "utf-8")


# One bad value


@pytest.mark.parametrize(
    ("recognizer", "key", "typed", "why"),
    [
        ("whisper", "language", "english", "two- or three-letter"),
        ("hex", "hex_model", "not a model!", "model ID"),
    ],
)
def test_one_refused_field_holds_back_nothing_else(
    desktop, monkeypatch, qtbot, recognizer, key, typed, why
):
    monkeypatch.setattr(local, "find_hex", lambda: "hex")
    window = desktop(speak=False, recognizer=recognizer)
    settings = window.settings
    window.preferences(RECOGNITION)
    field = settings.problems[key][1]
    field.setFocus()
    qtbot.keyClicks(field, typed)
    settings.apply(typing=True)
    assert not reason(settings, key)  # Still typing.
    settings.flush()
    assert why in reason(settings, key)
    assert why in field.accessibleDescription()
    assert field.property("refused")
    assert not settings.warning.isVisible()

    settings.open(VOICE)
    assert settings.problems[key][0] in settings.warning.text()
    settings.secret["elevenlabs"].setText(KEY)
    settings.secret["elevenlabs"].editingFinished.emit()
    assert window.keys["elevenlabs"] == KEY
    settings.open(TEXT)
    pick(settings.delivery, "copy")
    assert window.store.read_settings()["delivery"] == "copy"
    assert window.cfg[key] == ""
    assert field.text() == typed

    settings.open(RECOGNITION)
    field.clear()
    qtbot.keyClicks(field, "en")
    settings.apply(typing=True)  # Praise doesn't have to wait.
    assert window.store.read_settings()[key] == "en"
    assert not reason(settings, key) and not field.property("refused")


def test_only_the_bad_lines_of_a_list_are_refused(desktop):
    window = desktop(speak=False)
    settings = window.settings
    window.preferences(RECOGNITION)
    typed = f"Anomaly\n{LONG_WORD}\nHex\n{LONG_WORD}!\nBlood"
    settings.vocabulary.setPlainText(typed)
    settings.rules.setPlainText("eleven labs => ElevenLabs\nblood lang\n => nothing\nhex => Hex")
    settings.flush()
    assert window.cfg["vocabulary"] == ["Anomaly", "Hex", "Blood"]
    assert [rule["phrase"] for rule in window.cfg["replacements"]] == ["eleven labs", "hex"]
    assert window.store.read_settings() == window.cfg
    assert "“a very long phrase" in reason(settings, "vocabulary")
    assert "and 1 more" in reason(settings, "vocabulary")
    assert "“blood lang” and 1 more. Write it as: heard => said" in reason(settings, "replacements")

    # Nothing that happens elsewhere may replace what isn't saved.
    window.device_menu({"output": [("desk", "Speakers")]}).actions()[2].trigger()
    assert window.cfg["output_id"] == "desk"
    assert settings.vocabulary.toPlainText() == typed
    assert "blood lang" in settings.rules.toPlainText()


def test_a_list_that_is_too_long_keeps_its_first_words(desktop):
    window = desktop(speak=False)
    words = [f"word {number}" for number in range(130)]
    window.preferences(RECOGNITION)
    window.settings.vocabulary.setPlainText("\n".join(words))
    window.settings.flush()
    assert window.cfg["vocabulary"] == words[:100]
    assert "“word 100” and 29 more. Use up to 100 lines." in reason(window.settings, "vocabulary")


def test_a_word_that_scribe_refuses_does_not_hold_back_scribe(desktop):
    window = desktop(speak=False, vocabulary=["C[i]", "Hex"])
    settings = window.settings
    window.preferences(RECOGNITION)
    pick(settings.recognizer, "elevenlabs")
    assert (window.cfg["recognizer"], window.cfg["vocabulary"]) == ("elevenlabs", ["Hex"])
    assert "C[i]" in reason(settings, "vocabulary")
    pick(settings.recognizer, "whisper")
    assert window.cfg["vocabulary"] == ["C[i]", "Hex"]
    assert not reason(settings, "vocabulary")


def test_a_refused_shortcut_stays_and_holds_back_nothing(desktop):
    window = desktop(speak=False)
    settings = window.settings
    window.preferences(SHORTCUT)
    settings.bind.setKeySequence("K")
    assert "Not saved" in reason(settings, "shortcut")
    settings.fields["overlay"](False)
    assert not window.store.read_settings()["overlay"]
    assert window.cfg["shortcut"] == "Ctrl+Shift+Space"
    window._save({"output_id": "desk"})
    assert settings.bind.keySequence().toString() == "K"
    settings.bind.setKeySequence("Ctrl+Alt+K")
    assert window.cfg["shortcut"] == "Ctrl+Alt+K"
    assert not reason(settings, "shortcut")


def test_a_failed_write_is_not_called_an_invalid_value(desktop, monkeypatch):
    window = desktop(speak=False)
    settings = window.settings
    write = window.store.write_settings

    def full(_):
        raise RuntimeError("Could not save settings: the disk is full")

    monkeypatch.setattr(window.store, "write_settings", full)
    window.preferences(RECOGNITION)
    settings.language.setText("en")
    settings.flush()
    assert "disk is full" in settings.warning.text()
    assert settings.warning.objectName() == "warn"
    assert not reason(settings, "language")
    assert settings.language.text() == "en" and window.cfg["language"] == ""
    window.show_side(HISTORY)
    assert "disk is full" in window.status.text()

    monkeypatch.setattr(window.store, "write_settings", write)
    window.show_side(SETTINGS)
    assert window.store.read_settings()["language"] == "en"
    assert not settings.warning.isVisible()


# Edits that are still waiting


def test_a_message_moves_only_what_is_below_it(desktop, qtbot):
    window = desktop(speak=False)
    window.resize(window.minimumSize())  # Where room is short.
    settings = window.settings
    window.preferences(TEXT)
    qtbot.wait(20)
    tabs = [button.geometry() for nav in (window.nav, settings.nav) for button in nav.buttons()]
    settings._tell("Imported.")
    qtbot.wait(20)
    assert settings.warning.isVisible()
    assert tabs == [
        button.geometry() for nav in (window.nav, settings.nav) for button in nav.buttons()
    ]


def test_leaving_says_what_is_not_saved(desktop):
    window = desktop(speak=False)
    settings, told = window.settings, []
    settings.unsaved.connect(told.append)
    window.preferences(RECOGNITION)
    window.show_side(HISTORY)
    assert not told
    window.show_side(SETTINGS)
    settings.language.setText("english")
    settings.rules.setPlainText("hex")
    window.show_side(HISTORY)
    (text,) = told
    assert text.endswith("Check Language code (Recognition) and Always change (Recognition).")
    assert window.status.text() == text
    window.show_side(SETTINGS)
    assert settings.language.text() == "english"
    window.preferences(TEXT)
    assert settings.warning.text() == (
        "Not saved yet: Language code (Recognition) and Always change (Recognition)."
    )
    settings.language.setText("")
    settings.rules.setPlainText("")
    window.show_side(HISTORY)
    assert len(told) == 1


def test_a_field_that_is_not_used_now_is_not_called_unsaved(desktop):
    window = desktop(speak=False)
    settings, told = window.settings, []
    settings.unsaved.connect(told.append)
    window.preferences(RECOGNITION)
    settings.vocabulary.setPlainText("x" * 200)
    settings.flush()
    assert reason(settings, "vocabulary")
    pick(settings.recognizer, "hex")  # Hex has no words to listen for.
    window.preferences(TEXT)
    assert not settings.warning.isVisible()
    window.show_side(HISTORY)
    assert not told
    window.preferences(RECOGNITION)
    pick(settings.recognizer, "whisper")
    assert settings.vocabulary.toPlainText() == "x" * 200
    window.preferences(TEXT)
    assert "Words to listen for (Recognition)" in settings.warning.text()


def test_a_change_elsewhere_keeps_an_edit_that_is_still_waiting(desktop, qtbot):
    window = desktop(speak=False)
    settings = window.settings
    window.preferences(RECOGNITION)
    settings.language.setFocus()
    qtbot.keyClicks(settings.language, "ja")
    settings.vocabulary.setPlainText("Hex")
    settings.fields["volume"](0.5)
    window._save({"output_id": "desk"})
    assert settings.language.text() == "ja" and window.cfg["language"] == ""
    qtbot.waitUntil(lambda: window.cfg["language"] == "ja")
    assert (window.cfg["vocabulary"], window.cfg["volume"]) == (["Hex"], 0.5)
    assert window.cfg["output_id"] == "desk"


@pytest.mark.parametrize("leave", ["page", "section", "quit"])
def test_leaving_at_once_saves_the_last_edit(desktop, qtbot, leave):
    window = desktop(speak=False)
    window.preferences(RECOGNITION)
    window.settings.language.setFocus()
    qtbot.keyClicks(window.settings.language, "ja")
    window.settings.rules.setPlainText("hex => Hex\nunfinished")
    assert window.cfg["language"] == ""
    if leave == "page":
        window.show_side(HISTORY)
    elif leave == "section":
        window.settings.open(TEXT)
    else:
        window.close()
    saved = window.store.read_settings()
    assert saved["language"] == "ja"
    assert saved["replacements"] == [{"phrase": "hex", "replacement": "Hex"}]


def test_quitting_with_a_refused_value_leaves_the_engine_closed(desktop, monkeypatch):
    window = desktop(speak=False)
    window.preferences(RECOGNITION)
    window.settings.language.setText("english")
    started = []
    monkeypatch.setattr(Engine, "_start", lambda _: started.append(1))
    window.close()
    assert not started


def test_a_value_between_the_steps_of_a_slider_is_left_alone(desktop):
    window = desktop(speak=False, volume=0.505)
    window.preferences(VOICE)
    window.settings.flush()
    window._save({"output_id": "desk"})
    window.show_side(HISTORY)
    assert window.cfg["volume"] == 0.505


# Keeping history


def test_a_shorter_history_asks_before_deleting_lines(desktop, ask, qtbot, tmp_path):
    lines_from(tmp_path, 60, 2 * DAY, 8 * DAY, 9 * DAY)
    window = desktop(speak=False, history_days=30)
    combo = window.settings.retention
    window.preferences(TEXT)
    combo.setFocus()
    qtbot.keyClick(combo, Qt.Key.Key_Up)
    assert ask[-1] == (
        (
            "This deletes 2 lines. History keeps up to 100 lines from the last 7 days, or fewer if "
            "they are very long."
        ),
        "Delete 2 lines",
    )
    assert combo.currentData() == window.cfg["history_days"] == 30
    assert len(said(window)) == 4

    ask.yes = True
    qtbot.keyClick(combo, Qt.Key.Key_Up)
    assert combo.currentData() == window.cfg["history_days"] == 7
    assert said(window) == ["2 days", "0 days"]
    pick(combo, 1)
    assert ask[-1][0].startswith(
        "This deletes 1 line. History keeps up to 100 lines from the last 24 hours"
    )
    pick(combo, 0)
    assert "You can see it in History until you quit" in ask[-1][0]
    assert ask[-1][1] == "Delete 1 line"
    assert not (tmp_path / "history.json").exists()
    assert said(window) == ["0 days"]


def test_long_lines_that_have_no_room_are_counted_too(desktop, ask, tmp_path):
    """The log has a limit in bytes as well, which 100 short lines never reach."""
    now, long = int(time.time()), "word " * 890
    old = [
        {"at": now - 600 - n, "original": long, "spoken": long, "text": f"Old {n} {long}"}
        for n in range(31)
    ]
    path = tmp_path / "history.json"
    path.write_text(json.dumps({"entries": old}), "utf-8")
    window = desktop(speak=False)  # It doesn't open what an earlier session saved.
    new = [entry | {"at": now - n, "text": f"New {n} {long}"} for n, entry in enumerate(old)]
    window.history.refresh("load_history", history={"entries": new})
    mine, before = list(window.history.entries), path.read_bytes()
    window.preferences(TEXT)
    pick(window.settings.retention, 7)
    lost = int(ask[0][1].split()[1])
    assert 0 < lost < 31 and f"This deletes {lost} lines." in ask[0][0]
    # Until the answer is yes, both logs are as they were.
    assert path.read_bytes() == before and window.history.entries == mine
    assert window.cfg["history_days"] == 0
    ask.yes = True
    pick(window.settings.retention, 7)
    kept = json.loads(path.read_text("utf-8"))["entries"]
    assert len(kept) == 62 - lost and kept[:31] == mine


def test_no_line_is_deleted_if_nobody_can_count_them(desktop, ask, monkeypatch, tmp_path):
    lines_from(tmp_path, 60, 8 * DAY)
    window = desktop(speak=False, history_days=30)
    window.preferences(TEXT)

    def broken(_):
        raise RuntimeError("The speech engine stopped responding.")

    monkeypatch.setattr(window.settings, "expiring", broken)
    pick(window.settings.retention, 7)
    assert not ask and window.settings.retention.currentData() == 30
    assert "stopped responding" in window.settings.warning.text()
    assert window.cfg["history_days"] == 30 and len(said(window)) == 2


def test_an_engine_that_stopped_still_counts_the_lines(desktop, ask, tmp_path):
    lines_from(tmp_path, 60, 8 * DAY)
    window = desktop(speak=False, history_days=30)
    window.preferences(TEXT)
    window.engine.process.kill()
    window.engine.process.waitForFinished(1000)
    pick(window.settings.retention, 7)
    assert ask[0][1] == "Delete 1 line" and len(said(window)) == 2


def test_nothing_is_asked_if_no_line_is_lost(desktop, ask, tmp_path):
    lines_from(tmp_path, 60, 2 * DAY)
    window = desktop(speak=False, history_days=7)
    window.preferences(TEXT)
    pick(window.settings.retention, 30)
    pick(window.settings.retention, 7)
    assert not ask
    assert window.cfg["history_days"] == 7


def test_old_lines_that_are_not_open_yet_count_too(desktop, ask, tmp_path):
    lines_from(tmp_path, 60, 2 * DAY)
    window = desktop(speak=False)
    window.preferences(TEXT)
    pick(window.settings.retention, 1)
    assert "deletes 1 line." in ask[0][0] and ask[0][1] == "Delete 1 line"
    assert window.cfg["history_days"] == 0
    pick(window.settings.retention, 30)
    assert said(window) == ["2 days", "0 days"]


def test_saved_lines_that_no_longer_fit_count_too(desktop, ask, tmp_path):
    lines_from(tmp_path, *range(60, 160))
    window = desktop(speak=False)
    engine = window.engine
    for text in ("One", "Two", "Three"):
        command = engine.send("file", access={})
        engine.send("transcribed", job=command["job"], text=text)
    window.history.refresh()
    assert len(said(window)) == 3
    window.preferences(TEXT)
    pick(window.settings.retention, 30)
    assert ask[-1][1] == "Delete 3 lines" and window.cfg["history_days"] == 0
    ask.yes = True
    pick(window.settings.retention, 30)
    assert len(window.history.entries) == 100
    assert [entry["text"] for entry in window.history.entries[:3]] == ["Three", "Two", "One"]


def test_unreadable_history_is_not_deleted_without_asking(desktop, ask, tmp_path):
    (tmp_path / "history.json").write_text("{", "utf-8")
    window = desktop(speak=False, history_days=30)
    window.preferences(TEXT)
    pick(window.settings.retention, 0)
    assert "can't read" in ask[0][0]
    assert (tmp_path / "history.json").exists()


def test_another_edit_cannot_shorten_the_history_during_the_question(
    desktop, monkeypatch, tmp_path
):
    lines_from(tmp_path, 60, 8 * DAY)
    window = desktop(speak=False, history_days=30)
    settings = window.settings
    window.preferences(TEXT)
    settings.fields["volume"](0.4)

    def answer(*_):
        settings.apply(typing=True)  # The volume was still waiting to be saved.
        return False

    monkeypatch.setattr("s4ts.preferences.confirm", answer)
    pick(settings.retention, 1)
    assert (window.cfg["volume"], window.cfg["history_days"]) == (0.4, 30)
    assert len(said(window)) == 2


# Keys


@pytest.mark.parametrize("provider", ["elevenlabs", "sixtydb"])
def test_a_stored_key_is_only_removed_by_its_button(ring, ask, qtbot, provider):
    held, desktop = ring
    held.held = {"elevenlabs": KEY, "sixtydb": KEY}
    window = desktop(speak=False, provider=provider)
    settings = window.settings
    window.preferences(VOICE)
    field, remove = settings.secret[provider], settings.remove[provider]
    assert field.text() == KEY and remove.isVisible()
    assert not field.findChildren(QToolButton)  # No clear button.
    QApplication.setActiveWindow(window)
    field.setFocus()
    field.clear()
    settings.flush()
    assert field.text() == ""  # A new key can be typed.
    qtbot.keyClick(field, Qt.Key.Key_Return)
    assert field.text() == KEY and held.held[provider] == KEY
    field.clear()
    window.show_side(HISTORY)
    assert field.text() == KEY and window.keys[provider] == KEY
    assert not ask

    window.preferences(VOICE)
    remove.click()
    assert ask[0][1] == "Remove key" and held.held[provider] == KEY
    ask.yes = True
    field.setText("half a k")
    remove.click()
    assert provider not in held.held and window.keys[provider] == ""
    assert field.text() == "" and not remove.isVisible()
    assert len(held.held) == 1


def test_a_key_from_the_environment_cannot_be_removed(desktop, monkeypatch):
    monkeypatch.setenv("ELEVENLABS_API_KEY", KEY)
    window = desktop()
    window.preferences(VOICE)
    field = window.settings.secret["elevenlabs"]
    assert not window.settings.remove["elevenlabs"].isVisible()
    assert not field.isEnabled() and field.text() == ""
    assert "ELEVENLABS_API_KEY" in field.placeholderText()


def test_a_key_for_this_session_can_be_removed(desktop, ask):
    window = desktop(speak=False)
    settings = window.settings
    window.preferences(VOICE)
    assert not settings.remove["elevenlabs"].isVisible()
    settings.secret["elevenlabs"].setText(KEY)
    settings.secret["elevenlabs"].editingFinished.emit()
    assert "until you quit" in window.status.text()
    ask.yes = True
    settings.remove["elevenlabs"].click()
    assert window.keys["elevenlabs"] == "" and not settings.remove["elevenlabs"].isVisible()


def test_a_key_store_that_keeps_the_key_is_not_called_a_success(ring, ask):
    held, desktop = ring
    held.held = {"elevenlabs": KEY}
    window = desktop(speak=False)
    window.preferences(VOICE)
    held.refuses = ask.yes = True
    window.settings.remove["elevenlabs"].click()
    assert window.keys["elevenlabs"] == "" and held.held
    assert "didn't delete it" in window.status.text()


def test_a_key_being_typed_survives_other_changes(ring):
    held, desktop = ring
    held.held = {"elevenlabs": KEY}
    window = desktop(speak=False)
    window.preferences(VOICE)
    window.settings.secret["elevenlabs"].setText("sk_new")
    window._save({"output_id": "desk"})
    assert window.settings.secret["elevenlabs"].text() == "sk_new"
    assert window.keys["elevenlabs"] == KEY


def test_a_job_never_replaces_a_key_with_half_of_another(ring, microphone):
    held, desktop = ring
    held.held = {"elevenlabs": KEY}
    window = desktop(voice_id="c", voice_name="Cy")
    window.preferences(VOICE)
    QApplication.setActiveWindow(window)
    field = window.settings.secret["elevenlabs"]
    field.setFocus()
    assert field.hasFocus()  # Or leaving it would go unnoticed.
    field.setText("half a k")
    field.setCursorPosition(4)
    window._press_shortcut()
    assert window.session.busy
    assert window.keys["elevenlabs"] == held.held["elevenlabs"] == KEY
    assert field.text() == "half a k"
    window.session.send("cancel")
    assert not window.session.busy and window.focusWidget() is field  # To go on typing.
    assert field.cursorPosition() == 4 and not field.hasSelectedText()
    window._press_shortcut()
    window.session.send("cancel")
    pick(window.settings.whisper, "base")
    assert window.cfg["whisper_model"] == "base" and held.held["elevenlabs"] == KEY
    field.setText("sk_whole")
    field.editingFinished.emit()
    assert held.held["elevenlabs"] == "sk_whole"


def test_a_key_can_be_copied_from_another_app(ring, microphone):
    held, desktop = ring
    held.held = {"elevenlabs": KEY}
    window = desktop(voice_id="c", voice_name="Cy")
    window.preferences(VOICE)
    QApplication.setActiveWindow(window)
    field = window.settings.secret["elevenlabs"]
    field.setFocus()
    field.clear()
    QApplication.setActiveWindow(None)  # To the browser, for the new one.
    assert field.text() == ""  # The old key would end up in front of it.
    QApplication.setActiveWindow(window)
    assert field.hasFocus()
    field.insert("sk_whole")
    QApplication.setActiveWindow(None)  # To a call, where only the shortcut is used.
    window._press_shortcut()
    assert window.session._speech.keys["elevenlabs"] == "sk_whole"


def test_an_emptied_key_comes_back_once_its_field_is_left(ring):
    held, desktop = ring
    held.held = {"elevenlabs": KEY}
    window = desktop(voice_id="c", voice_name="Cy")
    window.preferences(VOICE)
    QApplication.setActiveWindow(window)
    field = window.settings.secret["elevenlabs"]
    for leave in (window.editor.setFocus, lambda: window.show_side(HISTORY)):
        window.preferences(VOICE)
        field.setFocus()
        field.clear()
        QApplication.setActiveWindow(None)
        QApplication.setActiveWindow(window)
        leave()
        assert field.text() == held.held["elevenlabs"] == KEY


@pytest.mark.parametrize("to", ["editor", "record"])
def test_a_key_counts_once_the_cursor_is_elsewhere_after_a_job(ring, microphone, to):
    held, desktop = ring
    held.held = {"elevenlabs": KEY}
    window = desktop(voice_id="c", voice_name="Cy")
    window.preferences(VOICE)
    QApplication.setActiveWindow(window)
    field = window.settings.secret["elevenlabs"]
    field.setFocus()
    field.setText("sk_whole")
    window._press_shortcut()
    getattr(window, to).setFocus()
    window.session.send("cancel")
    assert window.focusWidget() is getattr(window, to)  # The cursor isn't taken back.
    window._press_shortcut()
    assert window.session._speech.keys["elevenlabs"] == "sk_whole"


def test_a_job_leaves_a_page_that_was_closed_meanwhile_alone(desktop, microphone):
    window = desktop(speak=False)
    window.preferences(TEXT)
    window.settings.vocabulary.setFocus()
    window._press_shortcut()
    window.show_side(HISTORY)
    if focused := window.focusWidget():
        focused.clearFocus()
    window.session.send("cancel")
    assert window.focusWidget() is not window.settings.vocabulary


def test_the_shortcut_works_again_after_a_job_that_began_in_its_field(desktop, microphone):
    window = desktop(speak=False)
    window.preferences(SHORTCUT)
    QApplication.setActiveWindow(window)
    window.settings.bind.setFocus()
    assert window._binding
    window.session.send("toggle", origin="tray")
    window.session.send("cancel")
    assert not window._binding


def test_a_key_counts_once_its_page_is_left_even_during_a_job(ring, microphone):
    held, desktop = ring
    held.held = {"elevenlabs": KEY}
    window = desktop(voice_id="c", voice_name="Cy")
    window.preferences(VOICE)
    window.settings.secret["elevenlabs"].setFocus()
    window.settings.secret["elevenlabs"].setText("sk_whole")
    window._press_shortcut()
    window.show_side(HISTORY)
    assert window.session.busy and held.held["elevenlabs"] == KEY
    window.session.send("cancel")
    window._press_shortcut()
    assert held.held["elevenlabs"] == "sk_whole"
    window.session.send("cancel")
    window.preferences(VOICE)
    window.settings.secret["elevenlabs"].setFocus()
    window.settings.secret["elevenlabs"].clear()
    window._press_shortcut()
    assert window.settings.secret["elevenlabs"].text() == ""  # A new one may follow.
    window.show_side(HISTORY)
    assert window.settings.secret["elevenlabs"].text() == "sk_whole"


@pytest.mark.parametrize("busy", [False, True])
def test_quitting_saves_a_key_that_was_just_pasted(ring, microphone, busy):
    held, desktop = ring
    held.held = {"elevenlabs": KEY}
    window = desktop(voice_id="c", voice_name="Cy")
    window.preferences(VOICE)
    window.activateWindow()
    field = window.settings.secret["elevenlabs"]
    field.setFocus()
    field.setText("sk_whole")  # ElevenLabs shows it only once.
    if busy:
        window._press_shortcut()
        assert window.session.busy and held.held["elevenlabs"] == KEY
    window.quit()
    assert held.held["elevenlabs"] == "sk_whole"


def test_a_first_key_counts_at_once(desktop, microphone):
    window = desktop(voice_id="c", voice_name="Cy")
    window.preferences(VOICE)
    window.activateWindow()
    field = window.settings.secret["elevenlabs"]
    field.setFocus()
    field.setText(KEY)
    window._press_shortcut()
    assert window.keys["elevenlabs"] == KEY and window.session.busy
    window.session.send("cancel")


# Calls and games


def steps(settings):
    return [title.text() for title, _, _ in settings.steps]


def main_buttons(settings):
    return [
        button.text()
        for button in settings.findChildren(QPushButton)
        if button.isVisible() and button.objectName() == "primary"
    ]


def test_the_guide_leads_from_step_to_step(desktop, monkeypatch, qtbot):
    monkeypatch.setattr(cables, "CABLE", ("BlackHole 2ch", "https://example.com"))
    monkeypatch.setenv("ELEVENLABS_API_KEY", KEY)
    found = [("desk", "Speakers")]
    monkeypatch.setattr(audio, "devices", lambda _: found)
    window = desktop()
    settings = window.settings
    window.preferences(CALLS)
    qtbot.waitUntil(lambda: settings.outputs == found)
    assert main_buttons(settings) == ["Get BlackHole 2ch"]
    assert [badge.done for badge in settings.badges] == [False, False, False]
    # Plugging it in is noticed while the guide is open.
    found.append((CABLE, "BlackHole 2ch"))
    settings._watch.setInterval(20)
    qtbot.waitUntil(lambda: main_buttons(settings) == ["Play on BlackHole 2ch"])
    assert [badge.done for badge in settings.badges] == [True, False, False]
    settings.steps[1][2].click()
    assert window.cfg["output_id"] == CABLE
    assert [badge.done for badge in settings.badges] == [True, True, False]
    assert [title.objectName() for title, _, _ in settings.steps] == ["hint", "hint", "title"]
    assert not main_buttons(settings)
    # So is removing it.
    found.pop()
    qtbot.waitUntil(lambda: steps(settings)[0] == "BlackHole 2ch isn't connected")
    assert "Connect or install it again" in settings.steps[0][1].text()
    assert not any(badge.done for badge in settings.badges)
    settings.steps[2][2].click()
    assert window.cfg["output_id"] == ""


def test_the_guide_names_a_missing_device_beside_a_cable_that_works(desktop, monkeypatch, qtbot):
    monkeypatch.setattr(audio, "devices", lambda _: [(CABLE, "BlackHole 2ch")])
    window = desktop(speak=False, output_id="Headphones")
    settings = window.settings
    window.preferences(CALLS)
    qtbot.waitUntil(lambda: bool(settings.outputs))
    assert steps(settings)[0] == "BlackHole 2ch is installed"
    assert "Headphones, which isn't connected" in settings.steps[1][1].text()
    assert main_buttons(settings) == ["Play on BlackHole 2ch"]


def test_a_cable_that_is_gone_is_not_called_working(desktop, speaker, monkeypatch, qtbot):
    found = [(CABLE, "BlackHole 2ch"), ("desk", "Speakers")]
    monkeypatch.setattr(cables, "CABLE", ("BlackHole 2ch", "https://example.com"))
    monkeypatch.setattr(audio, "devices", lambda kind: list(found))
    monkeypatch.setenv("ELEVENLABS_API_KEY", KEY)
    window = desktop(output_id=CABLE, voice_id="c", voice_name="Cy")
    window.preferences(CALLS)
    qtbot.waitUntil(lambda: window.settings.outputs == found)
    assert "goes to the other app" in window.status.text() and not window.fix.isVisible()
    window.settings.open(TEXT)
    qtbot.waitUntil(lambda: not window.settings._looking)
    del found[0]

    def play(*_):
        raise RuntimeError("The speaker is not connected.")

    with monkeypatch.context() as patch:
        patch.setattr(audio, "play", play)
        say(window, qtbot, "Lost")
        qtbot.waitUntil(lambda: window.settings.outputs == found)
    assert window.status.text() == "The speaker is not connected."
    window.notify("")
    assert "BlackHole 2ch isn't connected" in window.status.text()
    qtbot.mouseClick(window.fix, MOUSE)
    assert window.settings.pages.currentIndex() == CALLS
    assert "isn't connected" in window.settings.steps[0][0].text()
    found.insert(0, (CABLE, "BlackHole 2ch"))  # Chosen again under the talk key.
    window._choose_devices()
    qtbot.waitUntil(lambda: bool(QApplication.activePopupWidget()))
    QApplication.activePopupWidget().close()
    assert "goes to the other app" in window.status.text()


@pytest.mark.parametrize("how", ["line", "return"])
def test_a_cable_that_is_back_is_noticed(desktop, speaker, monkeypatch, qtbot, how):
    found = [("desk", "Speakers")]
    monkeypatch.setattr(audio, "devices", lambda kind: list(found))
    window = desktop(output_id=CABLE, voice_id="c", voice_name="Cy")
    window._check_cable()  # As at launch.
    qtbot.waitUntil(lambda: "nobody can hear you" in window.status.text())
    found.append((CABLE, "BlackHole 2ch"))
    if how == "line":
        say(window, qtbot, "Hello")
    else:
        QApplication.setActiveWindow(None)
        QApplication.setActiveWindow(window)
    qtbot.waitUntil(lambda: "goes to the other app" in window.status.text())
    assert not window.fix.isVisible()


def test_a_cable_that_is_back_during_a_search_is_noticed(desktop, speaker, monkeypatch, qtbot):
    found, going, on = [("desk", "Speakers")], threading.Event(), threading.Event()
    window = desktop(output_id=CABLE, voice_id="c", voice_name="Cy")

    def devices(_):
        seen = list(found)
        going.set()
        on.wait(5)
        return seen

    monkeypatch.setattr(audio, "devices", devices)
    window._check_cable()
    assert going.wait(5)
    found.append((CABLE, "BlackHole 2ch"))
    window._check_cable()  # As on return, which is too late for that search.
    on.set()
    qtbot.waitUntil(lambda: CABLE in dict(window.settings.outputs or []))
    assert not window.settings.lost_cable()


def test_a_link_still_leads_somewhere_when_the_devices_are_unknown(
    desktop, speaker, monkeypatch, qtbot
):
    window = desktop(output_id=CABLE, voice_id="c", voice_name="Cy")
    window._check_cable()
    qtbot.waitUntil(lambda: window.fix.text() == "Set up the cable again")

    def fail(_):
        raise RuntimeError("The audio service is not available.")

    monkeypatch.setattr(audio, "devices", fail)
    window._check_cable()
    qtbot.waitUntil(lambda: not window.fix.isVisible())
    window.fix.click()  # As if it was pressed just before.
    assert window.settings.pages.currentIndex() == CALLS


def test_the_guide_looks_for_cables_only_while_it_is_open(desktop, monkeypatch, qtbot):
    looked = []
    monkeypatch.setattr(audio, "devices", lambda kind: looked.append(kind) or [])
    window = desktop(speak=False)
    settings = window.settings
    window.preferences(TEXT)
    settings.look_again()
    assert not settings._watch.isActive() and not looked
    settings.open(CALLS)
    qtbot.waitUntil(lambda: settings.outputs == [])
    assert settings._watch.isActive() and set(looked) == {"output"}
    window.show_side(HISTORY)
    assert not settings._watch.isActive()
    window.show_side(SETTINGS)
    assert settings._watch.isActive()
    settings.open(TEXT)
    assert not settings._watch.isActive()


def test_linux_creates_the_cable_from_the_guide(desktop, monkeypatch, qtbot):
    monkeypatch.setattr(cables, "CABLE", None)
    found = []
    monkeypatch.setattr(audio, "devices", lambda _: found)

    def missing():
        raise RuntimeError("Install pulseaudio-utils and try again.")

    monkeypatch.setattr(cables, "create_cable", missing)
    window = desktop(speak=False)
    settings = window.settings
    window.preferences(CALLS)
    qtbot.waitUntil(lambda: settings.outputs == [])
    assert main_buttons(settings) == ["Create the cable"]
    qtbot.mouseClick(settings.steps[0][2], MOUSE)
    qtbot.waitUntil(lambda: "pulseaudio-utils" in settings.warning.text())
    assert settings.steps[0][2].isEnabled()
    monkeypatch.setattr(cables, "create_cable", lambda: found.append(("own", cables.OWN)))
    qtbot.mouseClick(settings.steps[0][2], MOUSE)
    qtbot.waitUntil(lambda: main_buttons(settings) == [f"Play on {cables.OWN}"])
    assert not settings.warning.isVisible()


# Names and keys


def test_every_control_has_the_name_of_its_label(desktop):
    window = desktop(speak=False, provider="sixtydb", recognizer="elevenlabs")
    settings = window.settings
    labels = {label.text() for label in settings.findChildren(QLabel)}
    seen = set()
    for kind in (QComboBox, QSlider, QPlainTextEdit, QLineEdit, QKeySequenceEdit):
        for control in settings.findChildren(kind):
            face = QAccessible.queryAccessibleInterface(control)
            name = face.text(QAccessible.Text.Name)
            if kind is QComboBox:
                assert control.accessibleName()  # What Windows reads.
                [(label, relation)] = face.relations()
                assert relation == QAccessible.RelationFlag.Label
                name = label.text(QAccessible.Text.Name)
                assert name == control.accessibleName()
                if sys.platform == "darwin":
                    assert name == face.text(QAccessible.Text.Description)
            assert name in labels, (kind.__name__, name)
            seen.add(name)
    assert {
        "Voice service",
        "Delivery",
        "Likeness",
        "60dB API key",
        "Always change",
        "Language code",
    } <= seen


def test_scribe_names_the_access_its_key_needs(desktop):
    window = desktop(speak=False)
    window.preferences(RECOGNITION)
    assert "Speech to Text" not in window.settings.note.text()
    pick(window.settings.recognizer, "elevenlabs")
    assert "key needs access to Speech to Text" in window.settings.note.text()


def name_in_focus(window):
    face = QAccessible.queryAccessibleInterface(window.focusWidget())
    return face.text(QAccessible.Text.Name)


@pytest.mark.parametrize("section", range(len(SECTIONS)))
def test_tab_stops_once_at_the_open_section_and_only_at_named_controls(desktop, qtbot, section):
    window = desktop(speak=False)
    window.preferences(section)
    window.activateWindow()
    window.nav.button(SETTINGS).setFocus()
    stops = []
    for _ in range(40):
        qtbot.keyClick(window.focusWidget(), Qt.Key.Key_Tab)
        if not window.settings.isAncestorOf(window.focusWidget()):
            break
        stops.append(name_in_focus(window))
    assert len(stops) < 40 and all(stops), stops
    assert [name for name in stops if name in SECTIONS] == [SECTIONS[section]]


def test_only_the_open_section_has_the_focus(desktop):
    window = desktop(speak=False)
    window.preferences(VOICE)
    window.activateWindow()
    window.settings.nav.button(VOICE).setFocus()
    window.preferences(TEXT)
    assert name_in_focus(window) == "Text"


def test_arrows_reach_every_section(desktop, qtbot):
    window = desktop(speak=False)
    settings = window.settings
    window.preferences(VOICE)
    window.activateWindow()
    qtbot.wait(20)  # The arrows go by where the sections are on the screen.
    settings.nav.button(VOICE).setFocus()
    for section in (*range(1, 5), *range(3, -1, -1)):
        key = Qt.Key.Key_Right if section > settings.pages.currentIndex() else Qt.Key.Key_Left
        qtbot.keyClick(window.focusWidget(), key)
        assert name_in_focus(window) == SECTIONS[section]
        assert settings.pages.currentIndex() == section


# The Whisper model


@pytest.fixture
def models(monkeypatch):
    """Which models are here, which are on their way, and downloads that wait to be let go."""

    class Models:
        def __init__(self):
            self.here = {"base"}
            self.progress = {}
            self.error = ""
            self.go = threading.Event()

        def prepare(self, model, device, _):
            self.progress[model] = 0.0
            try:
                assert self.go.wait(10)
                if self.error:
                    raise RuntimeError(self.error)
                self.here.add(model)
            finally:
                del self.progress[model]

    fake = Models()
    monkeypatch.setattr(local, "whisper_downloaded", lambda model: model in fake.here)
    monkeypatch.setattr(local, "whisper_progress", lambda model: fake.progress.get(model))
    monkeypatch.setattr(local, "prepare_whisper", fake.prepare)
    yield fake
    fake.go.set()


def test_a_model_says_where_it_is(desktop, models, qtbot):
    window = desktop(speak=False)
    settings = window.settings
    window.preferences(RECOGNITION)
    text = settings.prepared.text
    assert text() == "This model is on this computer."
    assert not settings.prepare.isVisible()
    for model, size in (("tiny", "78 MB"), ("large-v3", "3.1 GB")):
        pick(settings.whisper, model)
        assert f"isn't on this computer yet. The download is {size}." in text()
        assert settings.prepare.isVisible()

    qtbot.mouseClick(settings.prepare, MOUSE)
    qtbot.waitUntil(lambda: text() == "Downloading: 0% of 3.1 GB")
    models.progress["large-v3"] = 0.42
    qtbot.waitUntil(lambda: text() == "Downloading: 42% of 3.1 GB")
    assert not settings.prepare.isVisible()
    pick(settings.whisper, "tiny")
    assert "The download is 78 MB" in text() and settings.prepare.isVisible()
    pick(settings.whisper, "large-v3")
    assert text() == "Downloading: 42% of 3.1 GB"
    models.go.set()
    qtbot.waitUntil(lambda: text() == "This model is on this computer.")


def test_a_failed_download_can_be_tried_again(desktop, models, qtbot):
    window = desktop(speak=False, whisper_model="tiny")
    settings = window.settings
    window.preferences(RECOGNITION)
    models.error = "Could not download it."
    models.go.set()
    qtbot.mouseClick(settings.prepare, MOUSE)
    qtbot.waitUntil(lambda: settings.prepared.text() == models.error)
    assert settings.prepared.objectName() == "warn"
    assert settings.prepare.isVisible()
    pick(settings.whisper, "base")
    assert settings.prepared.text() == "This model is on this computer."
    assert settings.prepared.objectName() == "hint"
    pick(settings.whisper, "tiny")
    assert settings.prepared.text() == "Could not download it."
    models.error = ""
    qtbot.mouseClick(settings.prepare, MOUSE)
    qtbot.waitUntil(lambda: settings.prepared.text() == "This model is on this computer.")


def test_an_old_download_error_goes_once_the_model_is_here(desktop, models, qtbot):
    window = desktop(speak=False, whisper_model="tiny")
    settings = window.settings
    window.preferences(RECOGNITION)
    models.error = "Could not download it."
    models.go.set()
    qtbot.mouseClick(settings.prepare, MOUSE)
    qtbot.waitUntil(lambda: settings.prepared.text() == models.error)
    models.here.add("tiny")  # A recording downloaded it.
    qtbot.waitUntil(lambda: settings.prepared.text() == "This model is on this computer.")
    assert settings.prepared.objectName() == "hint" and not settings.prepare.isVisible()


def test_a_model_that_does_not_start_can_be_tried_again(desktop, models, monkeypatch, qtbot):
    window = desktop(speak=False, whisper_model="tiny")
    settings = window.settings
    window.preferences(RECOGNITION)
    problem = ["Could not start Whisper tiny on cuda: no CUDA"]

    def prepare(model, *_):
        models.here.add(model)
        if problem:
            raise RuntimeError(problem.pop())

    monkeypatch.setattr(local, "prepare_whisper", prepare)
    qtbot.mouseClick(settings.prepare, MOUSE)
    qtbot.waitUntil(lambda: "Could not start" in settings.prepared.text())
    settings.look_again()  # Seeing the model again changes nothing.
    assert "Could not start" in settings.prepared.text()
    assert settings.prepare.isVisible() and settings.prepare.text() == "Try again"
    qtbot.mouseClick(settings.prepare, MOUSE)
    qtbot.waitUntil(lambda: settings.prepared.text() == "This model is on this computer.")
    assert not settings.prepare.isVisible()


def test_an_old_start_error_goes_once_a_recording_started_it(desktop, models, monkeypatch, qtbot):
    window = desktop(speak=False, whisper_model="tiny")
    settings, started = window.settings, []
    window.preferences(RECOGNITION)
    monkeypatch.setattr(local, "whisper_started", lambda *choice: choice in started)
    models.here.add("tiny")
    settings._unprepared["tiny", "cpu"] = "Could not start Whisper tiny on cpu.", True
    settings.look_again()
    assert "Could not start" in settings.prepared.text()
    started.append(("tiny", "cpu"))
    settings.look_again()
    assert settings.prepared.text() == "This model is on this computer."
    assert not settings.prepare.isVisible()


def test_a_download_that_a_cancelled_line_started_is_shown(desktop, models, qtbot):
    window = desktop(speak=False, whisper_model="tiny")
    settings = window.settings
    window.preferences(RECOGNITION)
    models.progress["tiny"] = 0.5
    qtbot.waitUntil(lambda: settings.prepared.text() == "Downloading: 50% of 78 MB")
    del models.progress["tiny"]
    qtbot.waitUntil(settings.prepare.isVisible)
    assert "isn't on this computer yet" in settings.prepared.text()


# An old config.txt


@pytest.fixture
def old(monkeypatch, tmp_path):
    def write(text):
        path = tmp_path / "config.txt"
        path.write_text(text, "utf-8")
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(path), ""))

    return write


def test_an_import_that_worked_is_not_a_warning(desktop, old):
    old(f"API_KEY={KEY}\nVoice=Adam\nProvider=elevenlabs\n")
    window = desktop(speak=False)
    window.preferences(TEXT)
    window.settings._import()
    assert window.settings.warning.text().startswith("Imported. Open Voices and choose Adam")
    assert window.settings.warning.objectName() == "hint"
    window.settings.open(VOICE)
    assert not window.settings.warning.isVisible()


def test_an_import_leaves_out_only_the_bad_value(desktop, old):
    old(f"API_KEY={KEY}\nSixtyDB_Voice_ID=../bad\nVoice=Adam\nProvider=elevenlabs\nT_Mode=0\n")
    window = desktop(speak=False)
    before = window.cfg["sixtydb_voice_id"]
    window.preferences(TEXT)
    window.settings._import()
    assert window.keys["elevenlabs"] == KEY
    assert window.cfg["speak"] and window.cfg["voice_name"] == "Adam"
    assert window.cfg["sixtydb_voice_id"] == before
    text = window.settings.warning.text()
    assert text.startswith("Imported.") and "One setting was left out. Voice IDs can" in text
    assert window.settings.warning.objectName() == "warn"


def test_an_import_says_that_only_the_key_was_saved(desktop, old, monkeypatch):
    old(f"API_KEY={KEY}\nVoice=Adam\nProvider=elevenlabs\n")
    window = desktop(speak=False)
    window.preferences(TEXT)

    def fail(_):
        raise RuntimeError("The disk is full.")

    monkeypatch.setattr(window.store, "write_settings", fail)
    window.settings._import()
    assert window.keys["elevenlabs"] == KEY
    text = window.settings.warning.text()
    assert text.startswith("Only the API key was imported. The disk is full.")
    assert "until you quit" in text  # The key store didn't take it either.


def test_problems_at_the_same_time_are_all_said(desktop, monkeypatch):
    window = desktop(speak=False)

    def fail(_):
        raise OSError("Read-only file system")

    monkeypatch.setattr(window.history, "change_retention", fail)
    window._commit(window.cfg | {"history_days": 7}, {"elevenlabs": KEY})
    text = window.status.text()
    assert "ElevenLabs key works until you quit" in text and "saved history file" in text


def test_an_import_with_nothing_usable_says_so(desktop, old):
    old("SixtyDB_Voice_ID=../bad\n")
    window = desktop(speak=False)
    before = window.cfg
    window.preferences(TEXT)
    window.settings._import()
    assert window.settings.warning.text().startswith("Not imported. Voice IDs")
    assert window.cfg == before
