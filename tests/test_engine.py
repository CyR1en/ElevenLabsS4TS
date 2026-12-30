"""Contract between the desktop host and the real Blood binary."""

import json
from pathlib import Path

import pytest

from s4ts.catalog import FIRST_VOICE
from s4ts.engine import Engine
from s4ts.storage import ENV_VARS

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


@pytest.mark.parametrize(("name", "speak"), [("readback", True), ("dictation", False)])
def test_example_profiles(name, speak, qapp):
    data = json.loads((EXAMPLES / f"{name}.json").read_text("utf-8"))
    with Engine() as engine:
        cfg = engine.configure(data)
        assert cfg["speak"] is speak
        assert "post_stt" not in cfg
        assert cfg["history_days"] == 0


def test_legacy_profile_finishes_after_playback_and_keeps_the_selected_voice(qapp):
    with Engine() as engine:
        cfg = engine.configure({"speak": True, "post_stt": True, "voice_id": "custom"})
        assert cfg["speak"] and cfg["voice_id"] == "custom"
        assert "post_stt" not in cfg
        command = engine.send("file", access={"elevenlabs": True})
        job = command["job"]
        assert command["action"] == "transcribe"
        assert engine.send("transcribed", job=job, text="Hello")["action"] == "synthesize"
        assert engine.send("synthesized", job=job)["action"] == "play"
        result = engine.send("played", job=job)
        assert result["action"] == "done"
        assert result["text"] == result["spoken"] == "Hello"
        entries = engine.send("history")["history"]["entries"]
        assert [entry["text"] for entry in entries] == ["Hello"]


def test_secrets_never_enter_the_engine_environment(qapp, monkeypatch):
    for name in ENV_VARS.values():
        monkeypatch.setenv(name, "offline-test")
    with Engine() as engine:
        env = engine.process.processEnvironment()
        for name in ENV_VARS.values():
            assert not env.contains(name)
        assert engine.send("press")["action"] == "error"


def test_partial_profile_with_a_custom_voice_does_not_label_it_as_default(qapp):
    with Engine() as engine:
        cfg = engine.configure({"voice_id": "manual_voice"})
        assert cfg["voice_name"] == ""
        assert cfg["voice_id"] == "manual_voice"
        settings = engine.configure({})
        assert (settings["voice_id"], settings["voice_name"]) == (FIRST_VOICE, "Eldrin")


def test_partial_unicode_history_survives_an_engine_restart(qapp):
    item = {"text": "中文 🙂 café" * 4500, "at": 42}
    with Engine() as engine:
        engine.configure({"speak": False})
        log = engine.send("load_history", history={"entries": [item] * 6})["history"]
        engine.restart({"speak": False})
        assert engine.send("load_history", history=log)["history"] == log
        assert engine.send("history", text="CAFÉ")["history"]["entries"][0]["text"] == item["text"]
