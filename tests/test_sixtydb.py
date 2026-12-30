import base64
import functools
import io
import json
import traceback
import wave

import httpx
import pytest

from s4ts import sixtydb

KEY = "sk_live_secret123"


def make_wav(frames=b"\x01\x02" * 100):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(24000)
        wav.writeframes(frames)
    return buffer.getvalue()


def encoded(audio):
    return base64.b64encode(audio).decode()


class FakeServer:
    """Records requests and answers with ``reply``, a response or an exception."""

    def __init__(self):
        self.requests = []
        self.reply = httpx.Response(200, json={"audio_base64": encoded(make_wav())})

    def __call__(self, request):
        self.requests.append(request)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


@pytest.fixture(autouse=True)
def server(monkeypatch):
    fake = FakeServer()
    client = functools.partial(httpx.Client, transport=httpx.MockTransport(fake))
    monkeypatch.setattr(httpx, "Client", client)
    return fake


def fail(key=KEY, text="hello", voice_id="voice"):
    """Return the error message after checking that no traceback shows the key."""
    with pytest.raises(RuntimeError) as caught:
        sixtydb.synthesize(key, text, voice_id=voice_id)
    assert type(caught.value) is RuntimeError
    assert KEY not in "".join(traceback.format_exception(caught.value))
    return str(caught.value)


def test_returns_wav_from_documented_request(server):
    audio = sixtydb.synthesize(f" {KEY}\n", " héllo ", voice_id="voice")

    assert audio == make_wav()
    [request] = server.requests
    assert request.method == "POST"
    assert str(request.url) == "https://api.60db.ai/tts-synthesize"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert json.loads(request.content) == {
        "text": "héllo",
        "voice_id": "voice",
        "audio_config": {"audio_encoding": "LINEAR16", "sample_rate_hertz": 24000},
        "timestamp_type": "NONE",
        "audio_enhance": False,
    }


def test_blank_voice_uses_default(server):
    sixtydb.synthesize(KEY, "hello", voice_id=" ")
    assert json.loads(server.requests[0].content)["voice_id"] == (sixtydb.DEFAULT_VOICE_ID)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"key": " "}, "API key"),
        ({"key": f"{KEY}\r\nX-Evil: 1"}, "API key"),
        ({"key": f"{KEY}\u2019"}, "API key"),
        ({"key": "replace this with your 60db API key"}, "API key"),
        ({"text": " \n"}, "no text"),
        ({"text": "x" * 5001}, "5000"),
    ],
)
def test_invalid_input_is_never_sent(server, overrides, message):
    assert message in fail(**overrides)
    assert server.requests == []


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (400, "voice ID"),
        (401, "API key"),
        (402, "credits"),
        (403, "not allowed"),
        (404, "voice"),
        (429, "rate limiting"),
        (500, "HTTP 500"),
        (503, "HTTP 503"),
    ],
)
def test_http_errors_are_friendly_and_not_retried(server, status, message):
    server.reply = httpx.Response(status, json={"message": f"bad {KEY}"})
    assert message in fail()
    assert len(server.requests) == 1


def test_redirects_are_not_followed(server):
    server.reply = httpx.Response(307, headers={"Location": "https://evil.example/"})
    assert "HTTP 307" in fail()
    assert len(server.requests) == 1


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (httpx.ConnectError(KEY), "Could not connect"),
        (httpx.ConnectTimeout(KEY), "Could not connect"),
        (httpx.ReadTimeout(KEY), "may still be billed"),
        (httpx.RemoteProtocolError(KEY), "may still be billed"),
        (OSError(KEY), "Could not send"),
    ],
)
def test_transport_errors_are_sanitized_and_not_retried(server, error, message):
    server.reply = error
    assert message in fail()
    assert len(server.requests) == 1


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"<html>",
        b"[]",
        b"{}",
        b'{"audio_base64": null}',
        b'{"audio_base64": "not base64!"}',
        json.dumps({"audio_base64": encoded(b"x" * 100)}).encode(),
        json.dumps({"audio_base64": encoded(make_wav(b""))}).encode(),
    ],
)
def test_unusable_audio_is_reported(server, body):
    server.reply = httpx.Response(200, content=body)
    assert "playable audio" in fail()


def test_response_size_is_bounded(server, monkeypatch):
    monkeypatch.setattr(sixtydb, "_MAX_RESPONSE_BYTES", 1000)
    sent = []

    def endless():
        while True:
            sent.append(1)
            yield b"x" * 400

    server.reply = httpx.Response(200, content=endless())
    assert "more audio than expected" in fail()
    assert len(sent) == 3


def test_slow_download_is_abandoned(monkeypatch):
    monkeypatch.setattr(sixtydb, "_DOWNLOAD_DEADLINE_SECONDS", -1)
    assert "too long" in fail()
