"""60db text-to-speech via POST /tts-synthesize.

https://docs.60db.ai/api-reference/tts/text-to-speech
"""

import base64
import json
import time

import httpx

DEFAULT_VOICE_ID = "fbb75ed2-975a-40c7-9e06-38e30524a9a1"  # 60db's documented default

_URL = "https://api.60db.ai/tts-synthesize"
_SAMPLE_RATE = 24000
_MAX_TEXT_CHARS = 5000  # documented limit per request
# The response carries the audio twice (WAV and raw PCM) in base64, about 128 kB per
# second of speech, so this allows roughly 17 minutes: ample for 5000 characters.
_MAX_RESPONSE_BYTES = 128 * 1024 * 1024
# Nothing arrives until synthesis finishes, so the read timeout has to cover it.
_TIMEOUT = httpx.Timeout(10, read=120)
_DOWNLOAD_DEADLINE_SECONDS = 180

_STATUS_ERRORS = {
    400: "60db rejected the request. Check the voice ID and text.",
    401: "60db rejected the API key.",
    402: "Your 60db account is out of credits.",
    403: "This 60db API key is not allowed to use text-to-speech.",
    404: "60db could not find that voice. Check the voice ID.",
    413: "The text is too long for 60db.",
    422: "60db rejected the request. Check the voice ID and text.",
    429: "60db is rate limiting requests. Wait a moment and try again.",
}


def synthesize(api_key: str, text: str, *, voice_id: str) -> bytes:
    """Return ``text`` spoken as a 24 kHz mono 16-bit WAV file.

    A blank ``voice_id`` selects the default voice. Blocks until the audio is ready.
    Every failure raises a RuntimeError that is safe to show to the user. Requests are
    billed, so nothing is retried.
    """
    api_key, text = api_key.strip(), text.strip()
    # Also keeps malformed keys out of httpx, whose header errors quote the value.
    if not api_key or not all("!" <= char <= "~" for char in api_key):
        raise RuntimeError("Enter a valid 60db API key.")
    if not text:
        raise RuntimeError("There is no text to speak.")
    if len(text) > _MAX_TEXT_CHARS:
        raise RuntimeError(f"60db accepts at most {_MAX_TEXT_CHARS} characters.")

    # Server messages and original exceptions are dropped: they can echo the request.
    try:
        body = _post(api_key, text, voice_id.strip() or DEFAULT_VOICE_ID)
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ProxyError):
        raise RuntimeError("Could not connect to 60db. Check your internet connection.") from None
    except httpx.TimeoutException:
        raise RuntimeError(
            "60db took too long to respond. The request may still be billed."
        ) from None
    except httpx.HTTPError:
        raise RuntimeError(
            "The connection to 60db was lost. The request may still be billed."
        ) from None
    except (OSError, ValueError, ImportError):  # bad certificate or proxy settings
        raise RuntimeError(
            "Could not send the 60db request. Check your network and proxy settings."
        ) from None

    try:
        audio = base64.b64decode(json.loads(body)["audio_base64"], validate=True)
    except (KeyError, TypeError, ValueError):
        audio = b""
    if len(audio) <= 44 or audio[:4] != b"RIFF" or audio[8:12] != b"WAVE":
        raise RuntimeError("60db did not return any playable audio.")
    return audio


def _post(api_key: str, text: str, voice_id: str) -> bytearray:
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept-Encoding": "identity",  # so the size limit counts real bytes
    }
    payload = {
        "text": text,
        "voice_id": voice_id,
        "audio_config": {
            "audio_encoding": "LINEAR16",
            "sample_rate_hertz": _SAMPLE_RATE,
        },
        "timestamp_type": "NONE",
        "audio_enhance": False,  # adds latency; the old WebSocket flow never had it
    }
    deadline = time.monotonic() + _DOWNLOAD_DEADLINE_SECONDS
    body = bytearray()
    with (
        httpx.Client(timeout=_TIMEOUT) as client,
        client.stream("POST", _URL, headers=headers, json=payload) as response,
    ):
        if response.status_code != 200:
            raise RuntimeError(
                _STATUS_ERRORS.get(
                    response.status_code,
                    f"60db is unavailable (HTTP {response.status_code}). Try again later.",
                )
            )
        for chunk in response.iter_bytes():
            body += chunk
            if len(body) > _MAX_RESPONSE_BYTES:
                raise RuntimeError("60db returned more audio than expected.")
            if time.monotonic() > deadline:
                raise httpx.ReadTimeout("download deadline exceeded")
    return body
