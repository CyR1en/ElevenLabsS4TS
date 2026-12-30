"""Settings and API-key persistence.

Settings are plain JSON; defaults, schema and validation belong to the Blood
engine. API keys come from the environment or the OS keyring and are otherwise
held in memory only. They are never written to a file or logged.
"""

import itertools
import json
import locale
import os
import re
import tempfile
from functools import cached_property
from pathlib import Path

APP_NAME = "S4TS"
ENV_VARS = {"elevenlabs": "ELEVENLABS_API_KEY", "sixtydb": "SIXTYDB_API_KEY"}

# Only encrypted, OS-provided stores. Anything else keyring may pick up
# (keyrings.alt plaintext files, null, fail) means session-only keys.
_NATIVE_BACKENDS = {
    "keyring.backends.macOS",
    "keyring.backends.Windows",
    "keyring.backends.SecretService",
    "keyring.backends.libsecret",
    "keyring.backends.kwallet",
}
_SECRET_FIELD = re.compile(r"apikey|secret|password|credential|token$")


class _CorruptSettings(RuntimeError):
    """The settings file was readable but is not a JSON object."""


class Store:
    def __init__(self, root: Path | None = None):
        self.root = Path(root) if root is not None else _default_root()
        self._rejected = False
        # Keys the keyring did not accept. "" marks a key whose removal failed.
        self._session: dict[str, str] = {}

    @property
    def _settings_path(self) -> Path:
        return self.root / "settings.json"

    def read_settings(self) -> dict:
        """Return saved settings, or {} if none; RuntimeError if unusable."""
        path = self._settings_path
        try:
            settings = json.loads(path.read_bytes().decode("utf-8"))
        except FileNotFoundError:
            return {}
        except OSError as exc:
            raise RuntimeError(f"Could not read settings from {path}: {exc.strerror}") from exc
        except ValueError:  # includes JSONDecodeError and UnicodeDecodeError
            settings = None
        if not isinstance(settings, dict):
            raise _CorruptSettings(
                f"The settings file {path} is damaged. Saving new settings keeps a backup."
            )
        return settings

    def reject_settings(self):
        """Preserve a valid JSON file the engine could not apply on startup."""
        self._rejected = True

    def write_settings(self, settings: dict) -> None:
        """Atomically replace the settings, backing up a damaged file first."""
        if not isinstance(settings, dict):
            raise TypeError("settings must be a dict")
        _reject_secrets(settings)
        data = json.dumps(settings, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
        encoded = data.encode("utf-8")

        try:
            self.read_settings()
            corrupt = self._rejected and self._settings_path.exists()
        except _CorruptSettings:
            corrupt = True

        path = self._settings_path
        temp = None
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            fd, temp = tempfile.mkstemp(prefix=".settings-", suffix=".tmp", dir=self.root)
            with os.fdopen(fd, "wb") as file:
                file.write(encoded)
                file.flush()
                os.fsync(file.fileno())
            if corrupt:
                with self._backup_path().open("xb") as backup:
                    os.chmod(backup.name, 0o600)
                    backup.write(path.read_bytes())
            os.replace(temp, path)
            self._rejected = False
            temp = None
        except OSError as exc:
            raise RuntimeError(f"Could not save settings to {path}: {exc.strerror}") from exc
        finally:
            if temp is not None:
                Path(temp).unlink(missing_ok=True)

    def _backup_path(self) -> Path:
        candidates = (self.root / f"settings.corrupt-{n}.json" for n in itertools.count(1))
        return next(path for path in candidates if not path.exists())

    def key(self, provider: str) -> str:
        """Return the provider's API key, or "" if there is none."""
        return self._lookup(provider)[0]

    def key_source(self, provider: str) -> str:
        """Return 'environment', 'keyring', 'session' or 'none'."""
        return self._lookup(provider)[1]

    def set_key(self, provider: str, value: str) -> bool:
        """Store a key, or delete it if blank.

        True means the keyring was updated, False that the change only lasts
        for this session. An environment key still takes precedence.
        """
        _env_var(provider)
        value = value.strip()
        if self._persist(provider, value):
            self._session.pop(provider, None)
            return True
        self._session[provider] = value
        return False

    def _lookup(self, provider: str) -> tuple[str, str]:
        if value := os.environ.get(_env_var(provider), "").strip():
            return value, "environment"
        # An entry here means the keyring is unusable or holds a stale key.
        if provider in self._session:
            value = self._session[provider]
            return value, "session" if value else "none"
        if self._keyring is not None:
            try:
                value = self._keyring.get_password(APP_NAME, provider)
            except Exception:  # noqa: BLE001 - backends raise their own types
                value = None
            if value:
                return value, "keyring"
        return "", "none"

    def _persist(self, provider: str, value: str) -> bool:
        backend = self._keyring
        if backend is None:
            return False
        try:
            if value:
                backend.set_password(APP_NAME, provider, value)
            elif backend.get_password(APP_NAME, provider) is not None:
                backend.delete_password(APP_NAME, provider)
        except Exception:  # noqa: BLE001 - backends raise their own types
            return False
        return True

    @cached_property
    def _keyring(self):
        """The native OS keyring backend, or None if there is none."""
        try:
            import keyring

            backend = keyring.get_keyring()
            # On Linux several stores are often chained, possibly with
            # plaintext ones, so choose a member instead of using the chain.
            for candidate in getattr(backend, "backends", [backend]):
                if type(candidate).__module__ in _NATIVE_BACKENDS:
                    return candidate
        except Exception:  # noqa: BLE001 - not installed or misconfigured
            return None
        return None


def _default_root() -> Path:
    from PySide6.QtCore import QCoreApplication, QStandardPaths

    QCoreApplication.setApplicationName(APP_NAME)
    location = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppConfigLocation)
    if not location:
        raise RuntimeError("Could not find a folder for S4TS settings.")
    return Path(location)


def _env_var(provider: str) -> str:
    try:
        return ENV_VARS[provider]
    except KeyError:
        raise ValueError(f"Unknown provider: {provider!r}") from None


def _reject_secrets(value) -> None:
    if isinstance(value, dict):
        for name, child in value.items():
            if _SECRET_FIELD.search(re.sub(r"[^a-z0-9]", "", str(name).lower())):
                raise ValueError(f"Use set_key() to save secret field {name!r}.")
            _reject_secrets(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            _reject_secrets(child)


def read_legacy(path: Path) -> tuple[dict, dict]:
    """Parse a v1 config.txt into (settings, keys) without changing anything.

    Both dicts hold only what the file defines, so importing one cannot erase
    an existing key. Audio devices are skipped: v1 stored labels, not IDs.
    """
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise RuntimeError(f"Could not read {path}: {exc.strerror}") from exc
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:  # v1 wrote in the system encoding
        text = raw.decode(locale.getencoding(), errors="replace")

    nodes = {}
    for line in text.splitlines():
        name, separator, value = line.partition("=")
        if separator:
            nodes[name.strip()] = value.strip()

    keys = {}
    for provider, name in (("elevenlabs", "API_KEY"), ("sixtydb", "SixtyDB_API_KEY")):
        value = nodes.get(name, "")
        if value and not value.lower().startswith("replace this with your"):
            keys[provider] = value

    settings = {}
    # Like v1, anything other than sixtydb means ElevenLabs.
    provider = "sixtydb" if nodes.get("Provider", "").lower() == "sixtydb" else "elevenlabs"
    if "Provider" in nodes:
        settings["provider"] = provider
    if voice := nodes.get("SixtyDB_Voice_ID"):
        settings["sixtydb_voice_id"] = voice
    # With 60db selected, v1 stored a 60db voice ID here instead of a name.
    if provider == "elevenlabs" and (voice := nodes.get("Voice")):
        settings["voice_name"] = voice
        settings["voice_id"] = ""
    transcript_only = {"1": True, "true": True, "0": False, "false": False}.get(
        nodes.get("T_Mode", "").lower()
    )
    if transcript_only is not None:
        settings["speak"] = not transcript_only
    return settings, keys
