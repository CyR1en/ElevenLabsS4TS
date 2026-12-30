"""These run the real SDK and httpx client. Only the network transport is replaced."""

import json
import logging
import math
import traceback
from email import message_from_bytes

import httpx
import pytest

from s4ts import eleven
from s4ts.catalog import Voice, split_name

KEY = "sk_test_secret_key"
WAV = b"RIFF\x24\x00\x00\x00WAVEfmt " + bytes(40)
MP3 = b"\xff\xfb\x90\x64" + bytes(100)
VOICE = "JBFqnCBsd6RMkjVDRZzb"


class Server:
    """Records requests and plays back responses. The last response repeats."""

    def __init__(self):
        self.requests = []
        self.responses = []

    def handle(self, _transport, request):
        request.read()
        self.requests.append(request)
        index = min(len(self.requests), len(self.responses)) - 1
        response = self.responses[index]
        if isinstance(response, Exception):
            raise response
        return response


class Chunks(httpx.SyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks
        self.closed = False

    def __iter__(self):
        yield from self.chunks

    def close(self):
        self.closed = True


@pytest.fixture
def server(monkeypatch):
    fake = Server()
    monkeypatch.setattr(
        httpx.HTTPTransport,
        "handle_request",
        lambda transport, request: fake.handle(transport, request),
    )
    return fake


def transcribe(audio=WAV, key=KEY, **changes):
    options = {"model": "scribe_v3", "language": "", "vocabulary": []}
    return eleven.transcribe(key, audio, **(options | changes))


def synthesize(text="Hello", key=KEY, **changes):
    options = {
        "voice_id": VOICE,
        "model": "eleven_flash_v2_5",
        "stability": 0.4,
        "similarity": 0.75,
        "speed": 1.1,
    }
    return eleven.synthesize(key, text, **(options | changes))


CALLS = [lambda: eleven.list_voices(KEY), transcribe, synthesize]


def form(request):
    """Return the multipart fields as {name: [(filename, type, value), ...]}."""
    header = b"Content-Type: " + request.headers["content-type"].encode() + b"\r\n\r\n"
    fields = {}
    for part in message_from_bytes(header + request.content).get_payload():
        name = part.get_param("name", header="content-disposition")
        value = part.get_payload(decode=True)
        fields.setdefault(name, []).append((part.get_filename(), part.get_content_type(), value))
    return fields


def values(request, name):
    return [value.decode() for _, _, value in form(request).get(name, [])]


def page(*voices, token=None, more=None):
    return httpx.Response(
        200,
        json={
            "voices": [{"voice_id": i, "name": n} for i, n in voices],
            "has_more": token is not None if more is None else more,
            "total_count": 0,
            "next_page_token": token,
        },
    )


def transcript(text):
    return httpx.Response(
        200,
        json={"language_code": "en", "language_probability": 1, "text": text},
    )


def failure(http_status, code=None, **detail):
    if code:
        detail["code"] = code
    return httpx.Response(http_status, json={"detail": detail})


# list_voices


def test_voices_follow_pages_and_keep_same_named_voices(server):
    server.responses = [
        page(("a", "Sam"), ("b", "Sam"), token="next"),
        page(("a", "Sam"), ("c", None), ("d", " Two\nLines ")),
    ]
    assert eleven.list_voices(f" {KEY}\n") == [
        Voice("a", "Sam"),
        Voice("b", "Sam"),
        Voice("c", "c"),
        Voice("d", "Two Lines"),
    ]
    first, second = server.requests
    assert first.method == "GET"
    assert first.url.copy_with(query=None) == "https://api.elevenlabs.io/v2/voices"
    assert dict(first.url.params) == {
        "page_size": "100",
        "include_total_count": "false",
    }
    assert second.url.params["next_page_token"] == "next"
    assert first.headers["xi-api-key"] == KEY


@pytest.mark.parametrize(
    ("details", "about"),
    [
        ({"labels": {"accent": "british", "gender": "male"}}, "British male"),
        (
            {"labels": {"gender": "female", "descriptive": "well_spoken"}, "description": "Long"},
            "Female, well spoken",
        ),
        ({"labels": {}, "description": " Warm\n and low "}, "Warm and low"),
        ({"labels": {"language": "en"}}, ""),
        ({"labels": {}, "description": "a" * 161}, "A" + "a" * 158 + "…"),
    ],
)
def test_voices_are_described_and_can_be_heard(server, details, about):
    sample = "https://storage.example/a.mp3"
    voice = {"voice_id": "a", "name": "Ada - Calm", "preview_url": sample} | details
    server.responses = [
        httpx.Response(200, json={"voices": [voice], "has_more": False, "total_count": 1})
    ]
    assert eleven.list_voices(KEY) == [Voice("a", "Ada - Calm", about, sample)]


@pytest.mark.parametrize(
    ("name", "parts"),
    [
        ("Sarah - Mature, Confident", ("Sarah", "Mature, Confident")),
        ("Aeon | Calm - Deep", ("Aeon", "Calm - Deep")),
        ("Ada – Calm", ("Ada", "Calm")),
        ("Jean-Luc", ("Jean-Luc", "")),
        (" - Odd", (" - Odd", "")),
    ],
)
def test_names_keep_their_description_apart(name, parts):
    assert split_name(name) == parts


def test_sample_is_fetched_without_the_key(server):
    server.responses = [
        httpx.Response(302, headers={"location": "https://cdn.example/a.mp3"}),
        httpx.Response(200, content=MP3),
    ]
    assert eleven.fetch_sample("https://storage.example/a.mp3") == MP3
    assert [str(request.url) for request in server.requests][-1] == "https://cdn.example/a.mp3"
    assert all("xi-api-key" not in request.headers for request in server.requests)


@pytest.mark.parametrize("address", ["", "http://storage.example/a.mp3", "file:///etc/passwd"])
def test_sample_needs_a_secure_address(server, address):
    with pytest.raises(eleven.ElevenLabsError, match="no sample"):
        eleven.fetch_sample(address)
    assert not server.requests


def test_sample_failures_are_safe_to_show(server, monkeypatch):
    server.responses = [httpx.Response(404), httpx.ConnectError(KEY), httpx.Response(200)]
    for _ in range(2):
        with pytest.raises(eleven.ElevenLabsError, match="could not be downloaded") as caught:
            eleven.fetch_sample("https://storage.example/a.mp3")
        assert KEY not in str(caught.value)
    monkeypatch.setattr(eleven, "MAX_SAMPLE_BYTES", 100)
    chunks = Chunks([bytes(80)] * 5)
    server.responses = [httpx.Response(200, stream=chunks)]
    with pytest.raises(eleven.ElevenLabsError, match="could not be played"):
        eleven.fetch_sample("https://storage.example/a.mp3")
    assert chunks.closed


def test_no_voices(server):
    server.responses = [page()]
    assert eleven.list_voices(KEY) == []


def test_voices_stop_when_the_server_repeats_a_token(server):
    server.responses = [page(("a", "A"), token="same")]
    assert eleven.list_voices(KEY) == [Voice("a", "A")]
    assert len(server.requests) == 2


def test_voices_stop_without_a_token(server):
    server.responses = [page(("a", "A"), more=True)]
    assert eleven.list_voices(KEY) == [Voice("a", "A")]
    assert len(server.requests) == 1


def test_voices_stop_at_the_page_limit(server):
    server.responses = [page((str(n), "V"), token=str(n)) for n in range(100)]
    assert len(eleven.list_voices(KEY)) == eleven.MAX_VOICE_PAGES
    assert len(server.requests) == eleven.MAX_VOICE_PAGES


# transcribe


@pytest.mark.parametrize("model", ["scribe_v2", "scribe_v3"])
def test_transcribe_request(server, model):
    server.responses = [transcript(" Hello there. ")]
    text = transcribe(
        model=model,
        language=" EN ",
        vocabulary=["Blood", " Brood  War ", "", "Blood"],
    )
    assert text == "Hello there."
    (request,) = server.requests
    assert request.method == "POST"
    assert request.url == "https://api.elevenlabs.io/v1/speech-to-text"
    assert values(request, "model_id") == [model]
    assert values(request, "language_code") == ["en"]
    assert values(request, "keyterms") == ["Blood", "Brood War"]
    assert values(request, "tag_audio_events") == ["false"]
    assert values(request, "timestamps_granularity") == ["none"]
    assert form(request)["file"] == [("speech.wav", "audio/wav", WAV)]


def test_transcribe_omits_empty_options(server):
    server.responses = [transcript("")]
    assert transcribe() == ""
    fields = form(server.requests[0])
    assert "language_code" not in fields
    assert "keyterms" not in fields


@pytest.mark.parametrize("audio", [MP3, b"ID3\x04" + bytes(100)])
def test_transcribe_accepts_mp3(server, audio):
    server.responses = [transcript("Hi")]
    assert transcribe(audio) == "Hi"
    assert form(server.requests[0])["file"] == [("speech.mp3", "audio/mpeg", audio)]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"audio": b""}, "empty"),
        ({"audio": b"OggS" + bytes(50)}, "WAV or MP3"),
        ({"audio": b"\xff\xf1" + bytes(50)}, "WAV or MP3"),  # AAC
        ({"model": "scribe_v1"}, "speech-to-text model"),
        ({"language": "english"}, "language code"),
        ({"vocabulary": ["x" * 51]}, "50 characters"),
        ({"vocabulary": ["one two three four five six"]}, "5 words"),
        ({"vocabulary": ["[tag]"]}, "brackets"),
        ({"vocabulary": ["back\\slash"]}, "backslashes"),
        ({"vocabulary": [str(n) for n in range(1001)]}, "1,000 entries"),
        ({"key": " "}, "Enter your ElevenLabs API key"),
    ],
)
def test_transcribe_rejects_bad_input_without_a_request(server, changes, message):
    with pytest.raises(RuntimeError, match=message):
        transcribe(**changes)
    assert not server.requests


def test_transcribe_accepts_keyterms_at_the_limits(server):
    server.responses = [transcript("Hi")]
    terms = ["x" * 50, "one two three four five"]
    transcribe(vocabulary=terms)
    assert values(server.requests[0], "keyterms") == terms


def test_transcribe_limits_audio_size(server, monkeypatch):
    monkeypatch.setattr(eleven, "MAX_AUDIO_BYTES", len(WAV) - 1)
    with pytest.raises(RuntimeError, match="too long"):
        transcribe()
    assert not server.requests


# synthesize


@pytest.mark.parametrize(
    ("model", "settings"),
    [
        (
            "eleven_flash_v2_5",
            {"stability": 0.4, "similarity_boost": 0.75, "speed": 1.1},
        ),
        (
            "eleven_multilingual_v2",
            {"stability": 0.4, "similarity_boost": 0.75, "speed": 1.1},
        ),
        ("eleven_v3", {"stability": 0.5}),
        ("eleven_v4_turbo", {"stability": 0.4, "similarity_boost": 0.75}),
        ("eleven_v4", {"stability": 0.4, "similarity_boost": 0.75}),
    ],
)
def test_synthesize_sends_only_settings_the_model_applies(server, model, settings):
    server.responses = [httpx.Response(200, content=MP3)]
    assert synthesize(" Hello ", model=model) == MP3
    (request,) = server.requests
    assert request.method == "POST"
    assert request.url == (
        f"https://api.elevenlabs.io/v1/text-to-speech/{VOICE}?output_format=mp3_44100_128"
    )
    assert json.loads(request.content) == {
        "text": "Hello",
        "model_id": model,
        "voice_settings": settings,
    }


@pytest.mark.parametrize(("stability", "sent"), [(0, 0), (0.2, 0), (0.8, 1), (1, 1)])
def test_v3_stability_uses_the_nearest_preset(server, stability, sent):
    server.responses = [httpx.Response(200, content=MP3)]
    synthesize(model="eleven_v3", stability=stability)
    body = json.loads(server.requests[0].content)
    assert body["voice_settings"] == {"stability": sent}


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"text": " \n"}, "no text"),
        ({"text": "x" * 5001}, "5,000 characters"),
        ({"model": "eleven_monolingual_v1"}, "text-to-speech model"),
        ({"voice_id": ""}, "valid voice"),
        ({"voice_id": "../user"}, "valid voice"),
        ({"voice_id": "a?b=c"}, "valid voice"),
        ({"voice_id": VOICE + "\n"}, "valid voice"),
        ({"stability": 1.01}, "between 0 and 1"),
        ({"similarity": -0.1}, "between 0 and 1"),
        ({"stability": math.nan}, "between 0 and 1"),
        ({"speed": 0.69}, "between 0.7 and 1.2"),
        ({"speed": 1.21}, "between 0.7 and 1.2"),
    ],
)
def test_synthesize_rejects_bad_input_without_a_request(server, changes, message):
    with pytest.raises(RuntimeError, match=message):
        synthesize(**changes)
    assert not server.requests


@pytest.mark.parametrize("body", [b"", b"<html>oops</html>", WAV])
def test_synthesize_rejects_a_reply_that_is_not_mp3(server, body):
    server.responses = [httpx.Response(200, content=body)]
    with pytest.raises(RuntimeError, match="unexpected response"):
        synthesize()


# Shared failure handling


@pytest.mark.parametrize("call", CALLS)
@pytest.mark.parametrize("status", [408, 409, 429, 500, 503])
def test_failed_requests_are_not_retried(server, call, status):
    server.responses = [failure(status)]
    with pytest.raises(eleven.ElevenLabsError):
        call()
    assert len(server.requests) == 1


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (failure(401, "invalid_api_key"), "rejected the API key"),
        (failure(401, status="quota_exceeded"), "enough credits"),
        (failure(401, status="detected_unusual_activity"), "unusual activity. A VPN"),
        (failure(403, "feature_not_available"), "does not allow"),
        (failure(402, "insufficient_credits"), "enough credits"),
        (failure(403, "voice_access_denied"), "does not allow"),
        (failure(404, "voice_not_found"), "find that voice"),
        (failure(400, "unsupported_model"), "support that model"),
        (failure(400, "audio_too_short"), "too short"),
        (failure(400, "never_seen_before"), "rejected the request"),
        (failure(429, "rate_limit_exceeded"), "busy"),
        (failure(503), "having problems"),
        (httpx.Response(422, json={"detail": [{"msg": KEY}]}), "rejected the request"),
        (httpx.Response(502, text="<html>"), "having problems"),
        (httpx.Response(400, json=[KEY]), "rejected the request"),
        (httpx.ConnectError(KEY), "connection to ElevenLabs failed"),
        (httpx.RemoteProtocolError(KEY), "connection to ElevenLabs failed"),
        (httpx.ReadTimeout(KEY), "too long to respond"),
        (ValueError(KEY), "unexpected response"),
    ],
)
@pytest.mark.parametrize("call", CALLS)
def test_failures_have_friendly_messages(server, call, response, message):
    server.responses = [response]
    with pytest.raises(eleven.ElevenLabsError, match=message):
        call()


@pytest.mark.parametrize(
    "response",
    [
        failure(401, status="missing_permissions"),
        failure(403, "insufficient_permissions", message="Not allowed."),
    ],
)
@pytest.mark.parametrize(
    ("call", "setting"),
    [
        (CALLS[0], "Voices to Read"),
        (CALLS[1], "Speech to Text to Access"),
        (CALLS[2], "Text to Speech to Access"),
    ],
)
def test_a_missing_permission_is_named(server, call, setting, response):
    server.responses = [response]
    with pytest.raises(eleven.ElevenLabsError, match=f"open API Keys.* set {setting}") as caught:
        call()
    assert not isinstance(caught.value, eleven.RejectedKeyError)


def test_the_permission_that_the_server_names_comes_first(server):
    said = "The API key you used is missing the permission {} to execute this operation."
    server.responses = [
        failure(401, status="missing_permissions", message=said.format("voices_read"))
    ]
    with pytest.raises(eleven.ElevenLabsError, match="no access to Voices"):
        synthesize()
    server.responses = [
        failure(401, status="missing_permissions", message=said.format("never_seen"))
    ]
    with pytest.raises(eleven.ElevenLabsError, match="does not allow") as caught:
        synthesize()
    assert "never_seen" not in str(caught.value)


@pytest.mark.parametrize("call", CALLS)
def test_only_a_rejected_key_counts_as_one(server, call):
    for response, rejected in (
        (failure(401, "invalid_api_key"), True),
        (failure(401, status="quota_exceeded"), False),
        (failure(401, status="detected_unusual_activity"), False),
        (failure(403), False),
        (failure(500), False),
        (httpx.ConnectError(KEY), False),
    ):
        server.responses = [response]
        with pytest.raises(eleven.ElevenLabsError) as caught:
            call()
        assert isinstance(caught.value, eleven.RejectedKeyError) == rejected


@pytest.mark.parametrize("call", CALLS)
@pytest.mark.parametrize(
    "response",
    [
        failure(400, "invalid_parameters", message=f"PRIVATE {KEY}"),
        httpx.Response(500, text=f"PRIVATE {KEY}"),
        httpx.ConnectError(f"PRIVATE {KEY}"),
    ],
)
def test_failures_do_not_leak_the_key_or_body(server, caplog, call, response):
    caplog.set_level(logging.DEBUG)
    server.responses = [response]
    with pytest.raises(eleven.ElevenLabsError) as caught:
        call()
    error = caught.value
    assert error.__cause__ is None
    assert error.__context__ is None
    shown = "".join(traceback.format_exception(error)) + caplog.text
    assert KEY not in shown
    assert "PRIVATE" not in shown


@pytest.mark.parametrize("key", ["bad key", "clé", "a\r\nb", "x" * 257])
def test_malformed_keys_are_rejected_without_a_request(server, key):
    for call in (eleven.list_voices, lambda k: transcribe(key=k)):
        with pytest.raises(eleven.ElevenLabsError) as caught:
            call(key)
        assert key not in str(caught.value)
    assert not server.requests


@pytest.mark.parametrize("call", CALLS)
def test_redirects_are_not_followed(server, call):
    server.responses = [httpx.Response(307, headers={"location": "https://example.com/"})]
    with pytest.raises(eleven.ElevenLabsError, match="unexpected response"):
        call()
    assert len(server.requests) == 1


@pytest.mark.parametrize("call", CALLS)
def test_malformed_success_replies(server, call):
    for body in ("not json", "{}", "[]", "null"):
        server.responses = [httpx.Response(200, text=body)]
        with pytest.raises(eleven.ElevenLabsError, match="unexpected response"):
            call()


@pytest.mark.parametrize("call", CALLS)
def test_every_request_has_finite_timeouts(server, call):
    server.responses = [httpx.ReadTimeout("slow")]
    with pytest.raises(eleven.ElevenLabsError):
        call()
    timeout = server.requests[0].extensions["timeout"]
    assert timeout["connect"] == 10
    assert all(0 < timeout[name] <= 120 for name in ("read", "write", "pool"))


@pytest.mark.parametrize("call", CALLS)
def test_response_size_is_limited(server, monkeypatch, call):
    monkeypatch.setattr(eleven, "MAX_RESPONSE_BYTES", 10)
    stream = Chunks([MP3[:8], MP3[:8], MP3[:8]])
    server.responses = [httpx.Response(200, stream=stream)]
    with pytest.raises(eleven.ElevenLabsError, match="unexpected response"):
        call()
    assert stream.closed


@pytest.mark.parametrize("call", CALLS)
def test_slow_trickle_hits_the_deadline(server, monkeypatch, call):
    monkeypatch.setattr(eleven, "_CALL_SECONDS", -1)
    stream = Chunks([MP3])
    server.responses = [httpx.Response(200, stream=stream)]
    with pytest.raises(eleven.ElevenLabsError, match="too long to respond"):
        call()
    assert stream.closed
