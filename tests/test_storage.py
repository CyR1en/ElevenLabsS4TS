import json
import os

import keyring
import pytest

from s4ts import storage
from s4ts.storage import Store, read_legacy


class FakeKeyring:
    def __init__(self):
        self.data = {}
        self.locked = False

    def _check(self):
        if self.locked:
            raise keyring.errors.KeyringLocked("locked")

    def get_password(self, service, user):
        self._check()
        return self.data.get((service, user))

    def set_password(self, service, user, value):
        self._check()
        self.data[service, user] = value

    def delete_password(self, service, user):
        self._check()
        if (service, user) not in self.data:
            raise keyring.errors.PasswordDeleteError("not found")
        del self.data[service, user]


class NativeKeyring(FakeKeyring):
    __module__ = "keyring.backends.macOS"


class PlaintextKeyring(FakeKeyring):
    __module__ = "keyrings.alt.file"


class Chain:
    def __init__(self, *backends):
        self.backends = backends


@pytest.fixture(autouse=True)
def native(monkeypatch):
    """Replace the real keyring and environment keys for every test."""
    for name in storage.ENV_VARS.values():
        monkeypatch.delenv(name, raising=False)
    backend = NativeKeyring()
    monkeypatch.setattr(keyring, "get_keyring", lambda: backend)
    return backend


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "config")


def files(store):
    return sorted(path.name for path in store.root.iterdir())


def test_default_root():
    from PySide6.QtCore import QCoreApplication, QStandardPaths

    name = QCoreApplication.applicationName()
    QStandardPaths.setTestModeEnabled(True)
    try:
        root = Store().root
        assert root.is_absolute()
        assert root.name == "S4TS"
    finally:
        QStandardPaths.setTestModeEnabled(False)
        QCoreApplication.setApplicationName(name)


def test_settings_round_trip(store):
    assert store.read_settings() == {}
    assert not store.root.exists()
    settings = {"voice_name": "Zoë 声", "hotkey": "F9", "max_tokens": 5, "nested": [{"a": None}]}
    store.write_settings({"old": True})
    store.write_settings(settings)
    assert store.read_settings() == settings
    assert "Zoë 声" in (store.root / "settings.json").read_text("utf-8")
    assert files(store) == ["settings.json"]


@pytest.mark.parametrize("content", [b"", b"{oops", b"[1]", b"null", b'{"a": "\xff"}'])
def test_corrupt_settings_are_reported_and_backed_up(store, content):
    store.root.mkdir()
    path = store.root / "settings.json"
    for n in (1, 2):
        path.write_bytes(content)
        with pytest.raises(RuntimeError, match="damaged"):
            store.read_settings()
        assert path.read_bytes() == content
        store.write_settings({"n": n})
        assert store.read_settings() == {"n": n}
        assert (store.root / f"settings.corrupt-{n}.json").read_bytes() == content


def test_unreadable_settings_are_not_replaced(store):
    path = store.root / "settings.json"
    path.mkdir(parents=True)
    with pytest.raises(RuntimeError, match="Could not read"):
        store.write_settings({"a": 1})
    assert files(store) == ["settings.json"]


def test_failed_write_keeps_old_settings(store, monkeypatch):
    store.write_settings({"a": 1})

    def fail(*_):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail)
        with pytest.raises(RuntimeError, match="No space left"):
            store.write_settings({"a": 2})
    with pytest.raises(ValueError):
        store.write_settings({"a": float("nan")})
    assert store.read_settings() == {"a": 1}
    assert files(store) == ["settings.json"]


@pytest.mark.parametrize(
    "settings",
    [
        {"api_key": "hunter2"},
        {"ELEVENLABS_API_KEY": "hunter2"},
        {"providers": [{"sixtydb": {"apiKey": "hunter2"}}]},
        {"auth-token": "hunter2"},
    ],
)
def test_secret_fields_are_refused(store, settings):
    with pytest.raises(ValueError) as error:
        store.write_settings(settings)
    assert "hunter2" not in str(error.value)
    assert not store.root.exists()


def test_keyring_key(store, native):
    assert (store.key("elevenlabs"), store.key_source("elevenlabs")) == ("", "none")
    assert store.set_key("elevenlabs", " abc= \n") is True
    assert (store.key("elevenlabs"), store.key_source("elevenlabs")) == ("abc=", "keyring")
    assert store.key("sixtydb") == ""
    assert Store(store.root).key("elevenlabs") == "abc="
    assert not store.root.exists()

    assert store.set_key("elevenlabs", "") is True
    assert store.set_key("elevenlabs", "") is True  # already gone
    assert native.data == {}
    assert store.key_source("elevenlabs") == "none"


def test_environment_wins(store, monkeypatch):
    store.set_key("sixtydb", "stored")
    monkeypatch.setenv("SIXTYDB_API_KEY", "from-env")
    assert (store.key("sixtydb"), store.key_source("sixtydb")) == ("from-env", "environment")
    monkeypatch.setenv("SIXTYDB_API_KEY", " ")
    assert (store.key("sixtydb"), store.key_source("sixtydb")) == ("stored", "keyring")


def test_plaintext_backend_is_not_used(store, monkeypatch):
    plaintext = PlaintextKeyring()
    monkeypatch.setattr(keyring, "get_keyring", lambda: plaintext)
    assert store.set_key("elevenlabs", "abc") is False
    assert (store.key("elevenlabs"), store.key_source("elevenlabs")) == ("abc", "session")
    assert plaintext.data == {}
    assert Store(store.root).key("elevenlabs") == ""
    assert not store.root.exists()

    assert store.set_key("elevenlabs", "") is False
    assert store.key_source("elevenlabs") == "none"


def test_native_member_of_chain_is_used(store, native, monkeypatch):
    plaintext = PlaintextKeyring()
    monkeypatch.setattr(keyring, "get_keyring", lambda: Chain(plaintext, native))
    assert store.set_key("elevenlabs", "abc") is True
    assert plaintext.data == {}
    assert store.key("elevenlabs") == "abc"


def test_broken_keyring_falls_back_to_session(store, monkeypatch):
    def broken():
        raise RuntimeError("bad backend")

    monkeypatch.setattr(keyring, "get_keyring", broken)
    assert store.key("elevenlabs") == ""
    assert store.set_key("elevenlabs", "abc") is False
    assert store.key_source("elevenlabs") == "session"


def test_session_change_hides_stale_keyring_value(store, native):
    store.set_key("elevenlabs", "old")
    native.locked = True
    assert (store.key("elevenlabs"), store.key_source("elevenlabs")) == ("", "none")
    assert store.set_key("elevenlabs", "new") is False
    native.locked = False
    assert (store.key("elevenlabs"), store.key_source("elevenlabs")) == ("new", "session")

    native.locked = True
    assert store.set_key("elevenlabs", "") is False
    native.locked = False
    assert (store.key("elevenlabs"), store.key_source("elevenlabs")) == ("", "none")

    assert store.set_key("elevenlabs", "newer") is True
    assert (store.key("elevenlabs"), store.key_source("elevenlabs")) == ("newer", "keyring")


def test_unknown_provider(store):
    for call in (store.key, store.key_source, lambda name: store.set_key(name, "x")):
        with pytest.raises(ValueError, match="Unknown provider"):
            call("other")


def test_legacy_import(tmp_path):
    path = tmp_path / "config.txt"
    content = (
        "API_KEY = abc=def==\nVoice = Zoë = Calm\nInput = Mic\nOutput = Speakers\n"
        "T_Mode = True\nProvider = elevenlabs\n"
        "SixtyDB_API_KEY = replace this with your 60db API key\nSixtyDB_Voice_ID = id-1\n"
    )
    path.write_text(content, "utf-8")
    settings, keys = read_legacy(path)
    assert settings == {
        "provider": "elevenlabs",
        "sixtydb_voice_id": "id-1",
        "voice_name": "Zoë = Calm",
        "voice_id": "",
        "speak": False,
    }
    assert keys == {"elevenlabs": "abc=def=="}
    assert "abc" not in json.dumps(settings)
    assert path.read_text("utf-8") == content


def test_legacy_sixtydb(tmp_path):
    path = tmp_path / "config.txt"
    path.write_text(
        "API_KEY = replace this with your eleven labs API key\nVoice = id-1\nT_Mode = 0\n"
        "Provider = SixtyDB\nSixtyDB_API_KEY = k\nSixtyDB_Voice_ID = id-1\n"
    )
    assert read_legacy(path) == (
        {"provider": "sixtydb", "sixtydb_voice_id": "id-1", "speak": True},
        {"sixtydb": "k"},
    )


def test_legacy_system_encoding_and_missing_file(tmp_path, monkeypatch):
    path = tmp_path / "config.txt"
    path.write_bytes("Voice = Zoë\nnot a setting\n".encode("cp1252"))
    monkeypatch.setattr(storage.locale, "getencoding", lambda: "cp1252")
    assert read_legacy(path) == ({"voice_name": "Zoë", "voice_id": ""}, {})
    with pytest.raises(RuntimeError, match="Could not read"):
        read_legacy(tmp_path / "missing.txt")
