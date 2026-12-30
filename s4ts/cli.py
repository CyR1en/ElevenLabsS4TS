"""Run one job on a file or some text without the GUI.

    python -m s4ts.cli transcribe recording.wav
    python -m s4ts.cli process recording.wav --output speech.mp3
    python -m s4ts.cli speak "Hello" --output speech.mp3

The Blood engine picks each step, as it does for the app. "Playing" saves the audio.
"""

import argparse
import json
import os
import sys
from pathlib import Path

from PySide6.QtCore import QCoreApplication

from .engine import Engine
from .speech import Speech, read_audio
from .storage import Store

# What each provider returns, so that a bad --output is refused before it is billed.
_FORMATS = {"elevenlabs": ".mp3", "sixtydb": ".wav"}


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--settings", type=Path, metavar="PATH", help="use this settings file instead of the app's"
    )
    common.add_argument(
        "--json", action="store_true", help="print transcript and output details as JSON"
    )
    source = argparse.ArgumentParser(add_help=False)
    source.add_argument("file", type=Path, metavar="FILE", help="a WAV or MP3 recording")
    recognize = argparse.ArgumentParser(add_help=False)
    recognize.add_argument("--recognizer", choices=("whisper", "hex", "elevenlabs"))
    voice = argparse.ArgumentParser(add_help=False)
    voice.add_argument(
        "--output",
        type=Path,
        required=True,
        help="a new .mp3 file, or .wav if the voice provider is 60dB",
    )
    voice.add_argument("--voice-id", help="a voice of the provider chosen in the settings")

    parser = argparse.ArgumentParser(
        prog="python -m s4ts.cli",
        description="Transcribe and generate speech with the S4TS app's settings and API keys.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "transcribe", parents=[common, source, recognize], help="turn a recording into text"
    )
    commands.add_parser(
        "process",
        parents=[common, source, recognize, voice],
        help="transcribe a recording, then speak the text",
    )
    speak = commands.add_parser("speak", parents=[common, voice], help="turn text into speech")
    speak.add_argument("text", metavar="TEXT")
    return parser


def _settings(args: argparse.Namespace, store: Store) -> dict:
    """Return the saved settings with this command's choices applied. Nothing is saved."""
    if args.settings is None:
        settings = store.read_settings()
    else:
        try:
            settings = json.loads(args.settings.read_text(encoding="utf-8-sig"))
        except ValueError:
            settings = None
        if not isinstance(settings, dict):
            raise RuntimeError(f"{args.settings} is not a valid settings file.")

    options = vars(args)
    settings |= {"speak": args.command != "transcribe", "delivery": "none"}
    if options.get("recognizer"):
        settings["recognizer"] = args.recognizer
    if options.get("voice_id") is not None:
        name = "sixtydb_voice_id" if settings.get("provider") == "sixtydb" else "voice_id"
        settings[name] = args.voice_id
        if name == "voice_id":
            settings["voice_name"] = ""
    return settings


def _check_output(path: Path, suffix: str) -> None:
    if path.suffix.lower() != suffix:
        raise RuntimeError(
            f"This voice provider returns {suffix[1:].upper()} audio. End --output with {suffix}."
        )
    if os.path.lexists(path):
        raise RuntimeError(f"{path} already exists. Choose another --output.")
    if not path.parent.is_dir():
        raise RuntimeError(f"The folder {path.parent} does not exist.")
    if not os.access(path.parent, os.W_OK):
        raise RuntimeError(f"Cannot write to the folder {path.parent}.")


def _save(path: Path, clip: bytes) -> Path:
    with path.open("xb") as file:
        file.write(clip)
    return path


def _run(args: argparse.Namespace) -> dict:
    store = Store()
    settings = _settings(args, store)
    with Engine() as engine:
        cfg = engine.configure(settings)
        recording = clip = saved = None
        providers = set()
        if args.command != "transcribe":
            _check_output(args.output, _FORMATS[cfg["provider"]])
            providers.add(cfg["provider"])
        if args.command == "speak":
            event = {"kind": "speak", "text": args.text}
        else:
            recording = read_audio(args.file)
            event = {"kind": "file"}
            if cfg["recognizer"] == "elevenlabs":
                providers.add("elevenlabs")

        speech = Speech(cfg, {provider: store.key(provider) for provider in providers})
        command = engine.send(**event, access=speech.access(event["kind"]))
        while (action := command["action"]) in {"transcribe", "synthesize", "play"}:
            try:
                if action == "transcribe":
                    event = {"kind": "transcribed", "text": speech.transcribe(recording)}
                elif action == "synthesize":
                    clip = speech.synthesize(command["text"])
                    event = {"kind": "synthesized"}
                else:
                    saved = _save(args.output, clip)
                    event = {"kind": "played"}
            except (RuntimeError, OSError) as error:
                event = {"kind": "failed", "text": str(error)}
            except Exception:  # noqa: BLE001 - SDKs raise their own types
                # Their messages can include headers or the submitted text.
                event = {
                    "kind": "failed",
                    "text": "This operation failed. Check the selected model and connection.",
                }
            command = engine.send(**event, job=command["job"])

    done = action == "done"
    return {
        "original": command["original"],
        "spoken": command["spoken"],
        "final": command["text"] if done else "",
        "output": str(saved) if saved else None,
        "error": None if done else command["message"] or "Unexpected speech engine instruction.",
    }


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # Windows may default to a legacy code page.
        stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    args = _parser().parse_args(argv)
    _app = QCoreApplication.instance() or QCoreApplication([])
    try:
        result = _run(args)
    except KeyboardInterrupt:
        return 130
    except (RuntimeError, OSError, ValueError) as error:
        result = {"original": "", "spoken": "", "final": "", "output": None, "error": str(error)}

    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    elif not result["error"]:
        print(result["final"])
    if not result["error"]:
        return 0
    print(f"Error: {result['error']}", file=sys.stderr)
    if not args.json and result["original"]:
        print(f"Original text: {result['original']}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
