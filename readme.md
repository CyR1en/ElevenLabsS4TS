# S4TS

Hold a key and speak. When you let go, S4TS writes down what you said and says it again in the ElevenLabs voice you chose. It runs on Windows, macOS and Linux.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/speaking-black.png">
  <img alt="S4TS speaking a line. The window is a sheet of frosted glass. On its left are the voice's figure, its name and the talk key. On a panel to the right is everything said so far." src="docs/speaking-silver.png" width="980">
</picture>

The figure is from a [Chladni plate](https://en.wikipedia.org/wiki/Ernst_Chladni#Chladni_figures). Sand on a vibrating plate gathers into a figure, and here every voice has its own. Your microphone shakes the sand loose, and it settles again as the voice speaks. A red light behind it means the microphone is on.

## Open a packaged build

Extract the archive for your operating system and CPU. Keep the files together. Python and Blood are included.

| Platform | Launch |
| --- | --- |
| Windows x64 | Open the extracted `S4TS` folder and run `S4TS.exe`. |
| macOS on Apple Silicon | Move `S4TS.app` to Applications, then open it. |
| Linux x64 or ARM64 | Extract with `tar -xzf S4TS-linux-x64.tar.gz` or `tar -xzf S4TS-linux-arm64.tar.gz`, then run `./S4TS/S4TS`. |

If you have the project files instead, [run from source](#run-from-source). You can [check a build offline](#test-and-package) before entering an API key.

## Say your first line

1. **Connect.** S4TS opens on **Voices**. Paste an [ElevenLabs API key](https://elevenlabs.io/app/developers/api-keys) that has Text to Speech set to **Access** and Voices set to **Read**. Speech to Text is only needed for Scribe.
2. **Choose a voice.** Play the samples, then click a voice to use it. You can also paste a voice ID into the search field.
3. **Talk.** Hold the big key in the window, or hold **Ctrl+Shift+Space** (**⌘⇧Space** on macOS) in any app. Let go when you are done. **Esc** cancels. One recording can last two minutes.

The first time you talk, the Whisper Base model downloads, which can take a few minutes. To do that ahead of time, open **Settings → Recognition** and select **Download now**. The page shows the size and how far the download has come.

If something still has to be set up, the big key says what it is and takes you there.

To write down your words without speaking them, turn on **Text only** at the bottom of **Voices**. That needs no API key. While it is on, nothing is spoken and no voice credits are used.

## Use your voice in a call or game

**Settings → Calls and games** walks you through it and finds the cable for you. The link **Use it in a call or game** under the big key opens it too.

1. Install a virtual audio cable, such as [VB-CABLE](https://vb-audio.com/Cable/) on Windows or [BlackHole](https://existential.audio/blackhole/) on macOS. On Linux, select **Create the cable** and S4TS makes its own.
2. Set S4TS to play into the cable. You won't hear the voice yourself while it does.
3. In the other app, choose the far end of the cable as the microphone: **CABLE Output** for VB-CABLE, **BlackHole 2ch** for BlackHole, or **S4TS Microphone** on Linux.

On Linux this needs PulseAudio, or PipeWire with `pipewire-pulse`, and the tools `pactl` and `pacat`. Install `pulseaudio-utils` on Debian, Ubuntu and Fedora, or `libpulse` on Arch Linux. S4TS brings the cable back whenever it starts, so open it before the other app.

The voice starts after your words have been recognized and generated, so expect a pause before each line.

## Around the window

The left side is always there: the voice and the talk key. Select **Change** for another voice. The round button next to the talk key chooses the microphone, and where the voice plays. Drag any empty part of the glass to move the window. It opens where you left it.

The desktop shows through the window on macOS 26 or later, and on Windows 11 22H2 or later. Elsewhere, and if your system is set to show less transparency, the same window is solid. With reduced motion switched on, nothing in it moves by itself.

- **History** holds everything you have said. Copy, edit or delete a line, or save its audio. The play button is free: it plays the audio that S4TS already has. A line without audio has a waveform button instead, which makes new audio with the voice you use now and uses voice credits. S4TS keeps up to 128 MiB of audio, dropping the oldest first, until you quit. You can also type a line, or open a WAV or MP3 of up to 25 MiB with the paper clip.
- **Voices** lists the voices in your account with a free sample of each. Samples play on the system's default output. If that is a virtual cable, S4TS doesn't play them, so that nobody in a call hears them.
- **Settings** apply as soon as you change them. If a value can't be used, it stays in its field with the reason, and everything else is still saved.

If a recording can't be recognized, S4TS keeps it until you say or type another line, or quit. Select **Try again** under the big key, for example after changing the recognizer.

| Settings | What is there |
| --- | --- |
| **Voice** | Voice service and key, volume, voice model, delivery, likeness and speed |
| **Calls and games** | The guide above |
| **Shortcut** | The keys, hold or press to talk, the small display over other apps, and whether S4TS keeps running when closed |
| **Recognition** | Whisper, an installed [Hex CLI](https://github.com/anomalyco/hex/blob/dev/docs/cli.md) or [ElevenLabs Scribe](https://elevenlabs.io/docs/api-reference/speech-to-text/convert), the language, words to listen for and words to always change |
| **Text** | Copy or paste each line automatically, how long to keep history, and importing settings from S4TS 1 |

**Words to listen for** helps with names and terms. Whisper uses up to 400 characters of them, and Scribe charges extra. **Always change** fixes consistent mistakes before the words are spoken, one `heard => said` per line. The longest matching whole phrase wins, regardless of case. When a line was changed, History also shows what you said.

**Paste the text at the cursor** needs the global shortcut, with the same window in front until the end. Lines from the big key, the tray or a file are copied instead.

History lasts until you quit unless you choose 24 hours, 7 days or 30 days, which saves the text on this computer. S4TS asks before a shorter time would delete lines. It holds up to 100 lines or about 512 KiB. Cancelled recordings are not kept.

S4TS comes in silver and black, and follows the light or dark appearance of your system. It also follows the system's reduced motion setting where Qt 6.12 is available.

### Platform notes

| System | Setup |
| --- | --- |
| [Windows 10 (1809+) or 11](https://doc.qt.io/qt-6.12/windows.html) x64 | Allow desktop apps to use the microphone. S4TS prefers WASAPI. Use left Alt in custom shortcuts. If a target runs as administrator, Windows may block pasting into it. |
| macOS 15+ on Apple Silicon | Allow Microphone access. **Allow the shortcut…** in **Settings → Shortcut** asks for Input Monitoring, and **Allow pasting…** in **Settings → Text** asks for Accessibility. If running from source, macOS may show your terminal or Python. Reopen the app after granting access. |
| Linux | X11 supports global shortcuts and guarded paste. On native Wayland use the talk key in the window, the tray if available, and **Copy**. Sound needs the system's ALSA library (`libasound2`, or `alsa-lib` on Fedora and Arch Linux). The packaged app brings its own PortAudio. Check your desktop audio routes if a device is missing. |

Whisper uses the CPU by default. Apple Silicon offers [experimental Metal acceleration](https://github.com/OpenNMT/CTranslate2/blob/master/docs/hardware_support.md). NVIDIA users on Windows and Linux can select CUDA with the [required runtime libraries](https://github.com/SYSTRAN/faster-whisper#gpu). Use CPU if a GPU backend is unavailable.

## Run from source

Use Python **3.12** and [Blood 0.0.23](https://github.com/anomalyco/blood/releases/tag/v0.0.23). Run the commands from the repository root. The launcher builds the native engine on first use and rebuilds after Blood source changes. A packaged app includes the engine and Python runtime.

### Windows

Install 64-bit Python 3.12, LLVM with Clang 16+ and `lld-link`, and the Visual Studio C++ desktop build tools with a Windows SDK. Blood's [Windows toolchain](https://github.com/anomalyco/blood/blob/v0.0.23/docs/windows-bootstrap.md) is experimental. Download and inspect the [official PowerShell installer](https://raw.githubusercontent.com/anomalyco/blood/v0.0.23/tools/install/install.ps1), then run it with `-Version 0.0.23`.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe ui.py
```

### macOS and Linux

On macOS install Xcode Command Line Tools and a native arm64 Python 3.12. On Linux install Clang 16+, the C build tools and Python development headers for your interpreter, PortAudio, libsndfile and the [Qt platform libraries](https://doc.qt.io/qt-6/linux-requirements.html). On Debian-family systems these include `libportaudio2`, `libsndfile1`, `libgl1`, `libegl1`, `libxkbcommon-x11-0`, `libxcb-shape0` and `libxcb-cursor0`.

If Blood is missing, use its [official installer](https://raw.githubusercontent.com/anomalyco/blood/v0.0.23/tools/install/install.sh). If you already have Blood, `blood toolchain install 0.0.23` installs the pinned version.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python ui.py
```

If the compiler has a versioned name on Linux, set `BLOOD_CC=clang-16` in your environment before starting the app.

## Keys, data and older settings

- ElevenLabs uses [voice search](https://elevenlabs.io/docs/api-reference/voices/search), [text-to-speech](https://elevenlabs.io/docs/api-reference/text-to-speech/convert) and optional Scribe. Voice search requires permission to read voices. Give your key permission for the operations you choose. [60dB](https://docs.60db.ai/api-reference/tts/text-to-speech) is also available for speech with its own key and voice ID.
- API keys use the native system key store where available. If it cannot save a change, S4TS reports that the change lasts only for this session. The environment variables `ELEVENLABS_API_KEY` and `SIXTYDB_API_KEY` take precedence. Keep keys out of JSON and source control.
- Whisper processes audio locally after downloading model weights. Hex uses its local CLI with a temporary audio file. Scribe sends your input recording to ElevenLabs. Each synthesis sends the transcript or typed text to the selected voice provider. Cancelling stops subsequent steps, but an already submitted request can still be billed.
- The app stores `settings.json`, optional `history.json` and a few small notes, such as the window's position, in the user's S4TS configuration folder. These files are plain text. The usual locations are `%LOCALAPPDATA%\S4TS`, `~/Library/Preferences/S4TS` and `~/.config/S4TS`. Choosing **Until I quit** removes the saved history. Audio is never saved with it.
- To move from S4TS 1, open **Settings → Text → Import config.txt…**. Then choose the voice again in **Voices** and set your devices. The old file remains untouched and may contain plaintext keys. Remove it once everything works.

## Command line

Use the virtual environment's Python for these examples. The CLI prints the final text, saves generated speech to a **new** file, and leaves the clipboard, devices and desktop history alone.

```sh
python -m s4ts.cli transcribe recording.wav --recognizer whisper
python -m s4ts.cli process recording.wav --output spoken.mp3 --json
python -m s4ts.cli speak "Good morning" --output greeting.mp3
```

`process` transcribes your recording once and generates speech from the result. `speak` sends typed text directly to the voice provider. For `transcribe` and `process`, use `--recognizer hex` or `--recognizer elevenlabs` to override Whisper. With 60dB, give the output a `.wav` extension.

`--settings PATH` accepts a partial JSON configuration, using factory values for omitted fields. See [local dictation](examples/dictation.json), [voice playback](examples/readback.json) and the [full settings definition](engine/settings.blood). `--json` returns `original`, `spoken`, `final`, `output` and `error`. When speech generation succeeds, `final` matches `spoken`. A nonzero exit status means the job failed.

## Test and package

Run these in the virtual environment on each target OS. The tests use offline providers and simulated devices. Linux can also exercise PortAudio with file-backed ALSA devices and test global shortcuts on a private display with Xvfb, Openbox, xauth and xdotool. The self-test opens an offscreen window and exercises the native engine, local audio decoder and SDK imports with a temporary profile.

```sh
python -m pip install -r requirements-dev.txt
blood check
blood lint
blood test
python -m pytest -q
python -m ruff check .
python -m ruff format --check .
python ui.py --self-test
python scripts/build.py --bundle
```

| Platform | Open or run | Verify the packaged copy |
| --- | --- | --- |
| Windows | `dist\S4TS\S4TS.exe` | `Start-Process .\dist\S4TS\S4TS.exe -ArgumentList '--self-test' -PassThru -Wait` and check `ExitCode` |
| macOS | `dist/S4TS.app` | `dist/S4TS.app/Contents/MacOS/S4TS --self-test` |
| Linux | `dist/S4TS/S4TS` | `dist/S4TS/S4TS --self-test` |

The bundle command runs the packaged self-test before reporting success. With Whisper Base already cached, add a speech file after `--self-test` to check local recognition offline, for example `python ui.py --self-test recording.wav`.

Keep the entire app folder together. Whisper model weights are downloaded separately. Local builds are for the machine and operating system that produced them. Distribution signing and notarization are separate release steps.

### How the parts fit

[Blood](engine/session.blood) validates the configuration, controls recording and job transitions, guards against stale results, applies phrase replacements and manages text history. It exchanges JSON lines with the host through local process pipes. The [desktop controller](s4ts/controller.py) and [CLI](s4ts/cli.py) perform the requested work. Audio buffers and provider keys stay in the host. Long-running recognition, synthesis and audio operations run off the Qt UI thread.

The controls follow [Hex](https://github.com/anomalyco/hex). The app uses Qt for Python and the [official ElevenLabs SDK](https://github.com/elevenlabs/elevenlabs-python). The [window](s4ts/window.py), [plate](s4ts/plate.py) and [finishes](s4ts/style.py) are drawn by S4TS, on the [glass](s4ts/glass.py) of the system if it has any. The bundled typeface is [Mona Sans](https://github.com/github/mona-sans), under the [SIL Open Font License](assets/fonts/OFL.txt).
