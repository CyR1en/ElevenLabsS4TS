"""Blocking ElevenLabs calls. Every failure is an ElevenLabsError safe to show to the user."""

import re
import time
from collections.abc import Callable, Iterator

import httpx
from elevenlabs.client import ElevenLabs
from elevenlabs.core.api_error import ApiError
from elevenlabs.types import VoiceSettings

from .catalog import Voice

STT_MODELS = ("scribe_v3", "scribe_v2")
# The voice settings each model applies. The docs list the others as unavailable.
TTS_MODELS = {
    "eleven_flash_v2_5": {"stability", "similarity", "speed"},
    "eleven_multilingual_v2": {"stability", "similarity", "speed"},
    "eleven_v3": {"stability"},
    "eleven_v4_turbo": {"stability", "similarity"},
    "eleven_v4": {"stability", "similarity"},
}

MAX_TEXT_CHARS = 5_000  # The lowest per-request limit among TTS_MODELS (eleven_v3).
MAX_AUDIO_BYTES = 25 * 1024 * 1024
MAX_RESPONSE_BYTES = 32 * 1024 * 1024
MAX_VOICE_PAGES = 50
MAX_SAMPLE_BYTES = 8 * 1024 * 1024
MAX_KEYTERMS = 1_000
_CALL_SECONDS = 180
# The SDK retries twice by default, which can bill a request more than once.
_NO_RETRIES = {"max_retries": 0}

_BAD_KEY = "ElevenLabs rejected the API key. It may be incomplete, expired or deleted."
_NO_ACCESS = "Your ElevenLabs plan or API key does not allow this voice, model or feature."
_BLOCKED = (
    "ElevenLabs has paused free use here because of unusual activity. A VPN or proxy can cause "
    "that. Turn it off, or use a paid plan."
)
_NO_CREDITS = "Your ElevenLabs account does not have enough credits."
_BAD_VOICE = "ElevenLabs could not find that voice. Choose another one."
_BAD_MODEL = "ElevenLabs does not support that model for this request. Choose another one."
_BAD_AUDIO = "ElevenLabs could not read the recording. Try recording again."
_BUSY = "ElevenLabs is busy or your request limit was reached. Wait a moment and try again."
_DOWN = "ElevenLabs is having problems. Try again later."
_TIMED_OUT = "ElevenLabs took too long to respond. Try again."
_OFFLINE = "The connection to ElevenLabs failed. Check your internet connection."
_REJECTED = "ElevenLabs rejected the request. Check the voice, model and settings."
_UNEXPECTED = "ElevenLabs returned an unexpected response. Try again later."

# What each request needs, as the key's page on elevenlabs.io names it.
_PERMISSIONS = {
    "text_to_speech": ("Text to Speech", "Access"),
    "speech_to_text": ("Speech to Text", "Access"),
    "voices_read": ("Voices", "Read"),
}
# The first is sent with a 401 and is older. The docs list only the second.
_LACKING = {"missing_permissions", "insufficient_permissions"}
_CODE_MESSAGES = {
    "insufficient_credits": _NO_CREDITS,
    "quota_exceeded": _NO_CREDITS,  # Older code, sent with a 401.
    "detected_unusual_activity": _BLOCKED,  # Also sent with a 401.
    "voice_not_found": _BAD_VOICE,
    "invalid_voice_id": _BAD_VOICE,
    "model_not_found": _BAD_MODEL,
    "unsupported_model": _BAD_MODEL,
    "invalid_audio": _BAD_AUDIO,
    "invalid_audio_format": _BAD_AUDIO,
    "audio_too_short": "The recording is too short. Try again.",
    "audio_too_long": "The recording is too long.",
}
_STATUS_MESSAGES = {
    401: _BAD_KEY,
    402: _NO_CREDITS,
    403: _NO_ACCESS,
    408: _TIMED_OUT,
    413: "The request is too large for ElevenLabs.",
    429: _BUSY,
}


class ElevenLabsError(RuntimeError):
    """A message for the user. It never contains the API key or server text."""


class RejectedKeyError(ElevenLabsError):
    """The key itself is no good, whatever it is used for."""

    def __init__(self):
        super().__init__(_BAD_KEY)


def _about(voice) -> str:
    """Describe a voice in a few words, such as "British male, calm"."""
    labels = voice.labels or {}
    who = " ".join(labels.get(key) or "" for key in ("accent", "gender")).split()
    style = labels.get("descriptive") or labels.get("description") or ""
    parts = [" ".join(who), " ".join(style.split())]
    about = ", ".join(part for part in parts if part) or " ".join((voice.description or "").split())
    about = about.replace("_", " ")
    if len(about) > 160:
        about = about[:159].rstrip() + "…"
    return about[:1].upper() + about[1:]


def list_voices(api_key: str) -> list[Voice]:
    """Return the account's voices, up to MAX_VOICE_PAGES pages."""

    def fetch(client: ElevenLabs) -> list[Voice]:
        voices: dict[str, Voice] = {}
        tokens: set[str] = set()
        token = None
        for _ in range(MAX_VOICE_PAGES):
            page = client.voices.search(
                page_size=100,
                next_page_token=token,
                include_total_count=False,
                request_options=_NO_RETRIES,
            )
            for voice in page.voices:
                if voice.voice_id:
                    name = " ".join((voice.name or "").split()) or voice.voice_id
                    entry = Voice(voice.voice_id, name, _about(voice), voice.preview_url or "")
                    voices.setdefault(voice.voice_id, entry)
            token = page.next_page_token
            if not page.has_more or not token or token in tokens:
                break
            tokens.add(token)
        return list(voices.values())

    return _call(api_key, fetch, needs="voices_read", read_seconds=30)


def fetch_sample(address: str) -> bytes:
    """Download a voice's public sample. It is free and is sent no API key."""
    if not address.startswith("https://"):
        raise ElevenLabsError("This voice has no sample to play.")
    data = bytearray()
    try:
        with (
            httpx.Client(follow_redirects=True, timeout=httpx.Timeout(20, connect=10)) as http,
            http.stream("GET", address) as response,
        ):
            response.raise_for_status()
            for chunk in response.iter_bytes():
                data += chunk
                if len(data) > MAX_SAMPLE_BYTES:
                    raise ElevenLabsError("The sample could not be played.")
    except httpx.HTTPError:
        raise ElevenLabsError("The sample could not be downloaded. Try again.") from None
    return bytes(data)


def transcribe(
    api_key: str, audio: bytes, *, model: str, language: str, vocabulary: list[str]
) -> str:
    """Transcribe a WAV or MP3 recording. Silence returns "".

    An empty language means auto-detect. A non-empty vocabulary costs 20% more.
    """
    if model not in STT_MODELS:
        raise ElevenLabsError("Choose a supported speech-to-text model.")
    if not audio:
        raise ElevenLabsError("The recording is empty.")
    if len(audio) > MAX_AUDIO_BYTES:
        raise ElevenLabsError("The recording is too long.")
    if audio[:4] == b"RIFF" and audio[8:12] == b"WAVE":
        file = ("speech.wav", audio, "audio/wav")
    elif _is_mp3(audio):
        file = ("speech.mp3", audio, "audio/mpeg")
    else:
        raise ElevenLabsError("The recording must be a WAV or MP3 file.")

    options = {}
    if language := language.strip().lower():
        if not re.fullmatch(r"[a-z]{2,3}", language):
            raise ElevenLabsError("Use a two or three letter language code, such as en.")
        options["language_code"] = language
    if keyterms := _keyterms(vocabulary):
        options["keyterms"] = keyterms

    def convert(client: ElevenLabs) -> str:
        result = client.speech_to_text.convert(
            model_id=model,
            file=file,
            tag_audio_events=False,  # Otherwise "(laughter)" would be read aloud.
            timestamps_granularity="none",
            request_options=_NO_RETRIES,
            **options,
        )
        return result.text.strip()

    return _call(api_key, convert, needs="speech_to_text", read_seconds=120)


def synthesize(
    api_key: str,
    text: str,
    *,
    voice_id: str,
    model: str,
    stability: float,
    similarity: float,
    speed: float,
) -> bytes:
    """Return the text as 44.1 kHz, 128 kbps MP3 bytes.

    Settings missing from TTS_MODELS[model] are not sent, and eleven_v3 stability
    is rounded to 0, 0.5 or 1 because other values can be rejected.
    """
    if model not in TTS_MODELS:
        raise ElevenLabsError("Choose a supported text-to-speech model.")
    text = text.strip()
    if not text:
        raise ElevenLabsError("There is no text to speak.")
    if len(text) > MAX_TEXT_CHARS:
        raise ElevenLabsError(f"The text is too long. The limit is {MAX_TEXT_CHARS:,} characters.")
    # The SDK puts the ID in the URL path without escaping it.
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", voice_id):
        raise ElevenLabsError("Choose a valid voice.")
    if not (0 <= stability <= 1 and 0 <= similarity <= 1):
        raise ElevenLabsError("Stability and similarity must be between 0 and 1.")
    if not 0.7 <= speed <= 1.2:
        raise ElevenLabsError("Speed must be between 0.7 and 1.2.")

    if model == "eleven_v3":
        stability = round(stability * 2) / 2
    settings = {"stability": stability}
    if "similarity" in TTS_MODELS[model]:
        settings["similarity_boost"] = similarity
    if "speed" in TTS_MODELS[model]:
        settings["speed"] = speed

    def convert(client: ElevenLabs) -> bytes:
        audio = b"".join(
            client.text_to_speech.convert(
                voice_id,
                text=text,
                model_id=model,
                output_format="mp3_44100_128",
                voice_settings=VoiceSettings(**settings),
                request_options=_NO_RETRIES,
            )
        )
        if not _is_mp3(audio):
            raise ElevenLabsError(_UNEXPECTED)
        return audio

    return _call(api_key, convert, needs="text_to_speech", read_seconds=120)


def _is_mp3(data: bytes) -> bool:
    # An ID3 tag, or a frame header with the sync bits and MPEG layer III.
    return data[:3] == b"ID3" or (len(data) > 1 and data[0] == 0xFF and data[1] & 0xE6 == 0xE2)


def _keyterms(vocabulary: list[str]) -> list[str]:
    terms = list(dict.fromkeys(" ".join(term.split()) for term in vocabulary))
    terms = [term for term in terms if term]
    if len(terms) > MAX_KEYTERMS:
        raise ElevenLabsError(f"The vocabulary is limited to {MAX_KEYTERMS:,} entries.")
    for term in terms:
        if len(term) > 50 or term.count(" ") > 4 or re.search(r"[<>{}\[\]\\]", term):
            raise ElevenLabsError(
                f'Vocabulary entry "{term[:50]}" is not allowed. Use up to 5 words and '
                "50 characters, without brackets or backslashes."
            )
    return terms


class _LimitedStream(httpx.SyncByteStream):
    """Stops a response that is too large or that trickles in past the deadline."""

    def __init__(self, stream: httpx.SyncByteStream, deadline: float):
        self._stream = stream
        self._deadline = deadline

    def __iter__(self) -> Iterator[bytes]:
        size = 0
        for chunk in self._stream:
            size += len(chunk)
            if size > MAX_RESPONSE_BYTES:
                raise ElevenLabsError(_UNEXPECTED)
            if time.monotonic() > self._deadline:
                raise ElevenLabsError(_TIMED_OUT)
            yield chunk

    def close(self) -> None:
        self._stream.close()


def _call[T](
    api_key: str, action: Callable[[ElevenLabs], T], *, needs: str, read_seconds: float
) -> T:
    api_key = api_key.strip()
    if not api_key:
        raise ElevenLabsError("Enter your ElevenLabs API key.")
    # Header encoding errors would quote the key.
    if not re.fullmatch(r"[!-~]{1,256}", api_key):
        raise RejectedKeyError

    deadline = time.monotonic() + _CALL_SECONDS

    def limit(response: httpx.Response) -> None:
        response.stream = _LimitedStream(response.stream, deadline)

    # The SDK hands this to httpx, so it can set a shorter connect timeout than a float.
    timeout = httpx.Timeout(30, connect=10, read=read_seconds)
    try:
        # Following a redirect would forward the xi-api-key header to another host.
        with httpx.Client(follow_redirects=False, event_hooks={"response": [limit]}) as http:
            return action(ElevenLabs(api_key=api_key, timeout=timeout, httpx_client=http))
    except Exception as error:  # noqa: BLE001 - every failure must be sanitized.
        message = _message(error, needs)
    # Raised outside the handler, so no __context__ holds the request headers or body.
    raise RejectedKeyError if message == _BAD_KEY else ElevenLabsError(message)


def _lacking(detail: dict, needs: str) -> str:
    """Name the permission to turn on. The server's text names it in the API's own words."""
    named = re.search(r"permission (\w+_\w+)", str(detail.get("message")))
    if (needs := named[1] if named else needs) not in _PERMISSIONS:
        return _NO_ACCESS
    name, access = _PERMISSIONS[needs]
    return (
        f"Your ElevenLabs API key has no access to {name}. On elevenlabs.io, open API Keys, "
        f"edit the key and set {name} to {access}."
    )


def _message(error: Exception, needs: str) -> str:
    if isinstance(error, ElevenLabsError):
        return str(error)
    if isinstance(error, httpx.TimeoutException):
        return _TIMED_OUT
    if isinstance(error, httpx.TransportError):
        return _OFFLINE
    if not isinstance(error, ApiError):
        return _UNEXPECTED

    detail = error.body.get("detail") if isinstance(error.body, dict) else None
    if isinstance(detail, dict):
        for code in (detail.get("code"), detail.get("status")):
            if isinstance(code, str) and code in _LACKING:
                return _lacking(detail, needs)
            if isinstance(code, str) and code in _CODE_MESSAGES:
                return _CODE_MESSAGES[code]
    status = error.status_code or 0
    if status in _STATUS_MESSAGES:
        return _STATUS_MESSAGES[status]
    if status >= 500:
        return _DOWN
    return _REJECTED if status >= 400 else _UNEXPECTED
