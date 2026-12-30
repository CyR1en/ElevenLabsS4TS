"""The real command line and Blood engine. Only the recognizers, voices and key store are fake."""

import io
import json
import sys

import pytest

from s4ts import cli, local
from s4ts.speech import Speech

WAV = b"RIFF\x24\x00\x00\x00WAVEfmt " + bytes(40)
MP3 = b"ID3" + bytes(40)


@pytest.fixture(autouse=True)
def calls(monkeypatch, qapp):
    """Replace everything that reads keys, contacts a provider or loads a model."""
    log = []

    class FakeStore:
        def read_settings(self):
            return {}

        def key(self, provider):
            log.append(("key", provider))
            return "secret"

    class FakeSpeech(Speech):
        heard = " Try blood lang "

        def transcribe(self, audio):
            log.append((self.cfg["recognizer"], audio))
            return self.heard

        def synthesize(self, text):
            sixtydb = self.cfg["provider"] == "sixtydb"
            log.append((self.cfg["sixtydb_voice_id" if sixtydb else "voice_id"], text))
            return WAV if sixtydb else MP3

    monkeypatch.setattr(cli, "Store", FakeStore)
    monkeypatch.setattr(cli, "Speech", FakeSpeech)
    monkeypatch.setattr(local, "find_hex", lambda: "/fake/hex")
    return log


@pytest.fixture
def recording(tmp_path):
    path = tmp_path / "in.wav"
    path.write_bytes(WAV)
    return str(path)


@pytest.fixture
def settings(tmp_path):
    def write(**values):
        path = tmp_path / "settings.json"
        path.write_text(json.dumps(values), "utf-8")
        return f"--settings={path}"

    return write


def test_transcribe_is_text_only_and_prints_utf8(calls, recording, settings, tmp_path, monkeypatch):
    monkeypatch.setattr(cli.Speech, "heard", "Olá, 世界")
    stdout = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", newline="")
    monkeypatch.setattr(sys, "stdout", stdout)
    option = settings(speak=True, delivery="paste")
    before = {path: path.read_bytes() for path in tmp_path.iterdir()}

    assert cli.main(["transcribe", recording, option]) == 0
    stdout.flush()
    assert stdout.buffer.getvalue().decode("utf-8") == "Olá, 世界\n"
    assert calls == [("whisper", WAV)]
    assert {path: path.read_bytes() for path in tmp_path.iterdir()} == before


def test_process_transcribes_only_the_input(calls, recording, settings, tmp_path, capsys):
    output = tmp_path / "out.mp3"
    option = settings(replacements=[{"phrase": "blood lang", "replacement": "Blood"}], speak=False)
    arguments = ["process", recording, "--output", str(output), option, "--json"]

    assert cli.main([*arguments, "--recognizer=elevenlabs", "--voice-id=Voice1"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "original": "Try blood lang",
        "spoken": "Try Blood",
        "final": "Try Blood",
        "output": str(output),
        "error": None,
    }
    assert output.read_bytes() == MP3
    assert calls == [
        ("key", "elevenlabs"),
        ("elevenlabs", WAV),
        ("Voice1", "Try Blood"),
    ]


def test_speak_uses_only_the_voice_provider(calls, settings, tmp_path, capsys):
    output = tmp_path / "out.wav"
    option = settings(provider="sixtydb", recognizer="elevenlabs", post_stt=True)
    assert cli.main(["speak", "Hello", "--output", str(output), option, "--voice-id=v60"]) == 0
    assert capsys.readouterr().out == "Hello\n"
    assert output.read_bytes() == WAV
    assert calls == [("key", "sixtydb"), ("v60", "Hello")]


@pytest.mark.parametrize(
    ("name", "message"),
    [("old.mp3", "already exists"), ("new.wav", "End --output with .mp3"), ("no/a.mp3", "folder")],
)
def test_bad_output_is_refused_before_any_request(calls, tmp_path, capsys, name, message):
    (tmp_path / "old.mp3").write_bytes(b"keep")
    assert cli.main(["speak", "Hello", "--output", str(tmp_path / name)]) == 1
    assert message in capsys.readouterr().err
    assert calls == []
    assert [path.name for path in tmp_path.iterdir()] == ["old.mp3"]
    assert (tmp_path / "old.mp3").read_bytes() == b"keep"


def test_missing_key_stops_before_recognition(calls, recording, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli.Store, "key", lambda *_: "")
    assert cli.main(["process", recording, "--output", str(tmp_path / "out.mp3")]) == 1
    assert "Add an ElevenLabs key" in capsys.readouterr().err
    assert calls == []


def test_failed_speech_keeps_the_transcript(recording, tmp_path, monkeypatch, capsys):
    def fail(*_):
        raise ValueError("Authorization: secret")

    monkeypatch.setattr(cli.Speech, "synthesize", fail)
    output = tmp_path / "out.mp3"
    assert cli.main(["process", recording, "--output", str(output)]) == 1
    printed = capsys.readouterr()
    assert printed.out == ""
    assert "This operation failed." in printed.err
    assert "Original text: Try blood lang" in printed.err
    assert "secret" not in printed.err
    assert not output.exists()


def test_empty_recording_transcript_skips_synthesis(
    calls, recording, tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(cli.Speech, "heard", "")
    output = tmp_path / "out.mp3"
    arguments = ["process", recording, "--output", str(output), "--json"]
    assert cli.main(arguments) == 1
    result = json.loads(capsys.readouterr().out)
    assert "No speech detected" in result["error"]
    assert (result["original"], result["final"]) == ("", "")
    assert result["output"] is None
    assert calls == [("key", "elevenlabs"), ("whisper", WAV)]
    assert not output.exists()


def test_unusable_settings_file_is_reported(calls, recording, tmp_path, capsys):
    path = tmp_path / "bad.json"
    path.write_text("[]")
    assert cli.main(["transcribe", recording, "--settings", str(path)]) == 1
    assert "not a valid settings file" in capsys.readouterr().err
    assert calls == []


def test_speak_saves_typed_text_without_recognition(calls, settings, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(local, "find_hex", lambda: pytest.fail("Unexpected recognizer lookup"))
    output = tmp_path / "Spoken.MP3"
    option = settings(recognizer="hex", speak=False)
    args = [
        "speak",
        "Try Blood",
        "--output",
        str(output),
        "--json",
        option,
    ]
    assert cli.main(args) == 0
    assert output.read_bytes() == MP3
    result = json.loads(capsys.readouterr().out)
    assert result["original"] == ""
    assert result["spoken"] == result["final"] == "Try Blood"
    assert len(calls) == 2
    assert calls[0] == ("key", "elevenlabs")
    assert calls[1][1] == "Try Blood"


@pytest.mark.parametrize(
    ("command", "option"),
    [
        ("process", "--post-stt"),
        ("process", "--no-post-stt"),
        ("speak", "--post-stt"),
        ("speak", "--recognizer=hex"),
    ],
)
def test_retired_options_fail_before_any_request(command, option, calls, tmp_path, capsys):
    output = tmp_path / "voice.mp3"
    with pytest.raises(SystemExit) as error:
        cli.main([command, "Test", "--output", str(output), option])
    assert error.value.code == 2
    assert option in capsys.readouterr().err
    assert calls == []
    assert not output.exists()
