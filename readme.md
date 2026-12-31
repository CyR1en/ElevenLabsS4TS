# S4TS

Hold a key and speak. When you let go, S4TS writes down what you said and says it again in the ElevenLabs voice you chose. It runs on Windows, macOS and Linux.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/speaking-black.png">
  <img alt="S4TS speaking a line. The window is a sheet of frosted glass. On its left are the voice's figure, its name and the talk key. On a panel to the right is everything said so far." src="docs/speaking-silver.png" width="980">
</picture>

The figure is from a [Chladni plate](https://en.wikipedia.org/wiki/Ernst_Chladni#Chladni_figures). Sand on a vibrating plate gathers into a figure, and here every voice has its own. Your microphone shakes the sand loose, and it settles again as the voice speaks. A red light behind it means the microphone is on.

## Open a packaged build

Extract the archive for your computer and keep its files together. Nothing else has to be installed on Windows and macOS.

| Platform | Launch |
| --- | --- |
| Windows x64 | Open the extracted `S4TS` folder and run `S4TS.exe`. |
| macOS on Apple silicon | Move `S4TS.app` to Applications, then open it. |
| Linux x64 or ARM64 | Extract with `tar -xzf S4TS-linux-x64.tar.gz` or `tar -xzf S4TS-linux-arm64.tar.gz`, then run `./S4TS/S4TS`. |

The builds are not signed by a registered developer. If your system blocks a downloaded copy, choose **Open Anyway** in **System Settings → Privacy & Security** on macOS, or **More info → Run anyway** on Windows.

There are no ready-made downloads yet. [Build it yourself](#build-and-test), or take an archive from a run of the [Build workflow](.github/workflows/build.yml).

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

The left side is always there: the voice and the talk key. Select **Change** for another voice. Below its name are the credits your ElevenLabs account has left, which stand out in the last tenth of your plan. Rest the pointer on them to see when they reset. The round button next to the talk key chooses the microphone, and where the voice plays. Drag any empty part of the glass to move the window. It opens where you left it.

The desktop shows through the window on macOS 26 or later, and on Windows 11 22H2 or later. Elsewhere, and if your system is set to show less transparency, the same window is solid. With reduced motion switched on, nothing in it moves by itself.

- **History** holds everything you have said. Copy, edit or delete a line, or save its audio. The play button is free: it plays the audio that S4TS already has. A line without audio has a waveform button instead, which makes new audio with the voice you use now and uses voice credits. S4TS keeps up to 128 MiB of audio, dropping the oldest first, until you quit. You can also type a line, or open a WAV or MP3 of up to 25 MiB with the paper clip.
- **Voices** lists the voices in your account with a free sample of each. Samples play on the system's default output. If that is a virtual cable, S4TS doesn't play them, so that nobody in a call hears them.
- **Settings** apply as soon as you change them. If a value can't be used, it stays in its field with the reason, and everything else is still saved.

If a recording can't be recognized, S4TS keeps it until you say or type another line, or quit. Select **Try again** under the big key, for example after changing the recognizer.

| Settings | What is there |
| --- | --- |
| **Voice** | Voice service and key, ElevenLabs credits, volume, voice model, delivery, likeness and speed |
| **Calls and games** | The guide above |
| **Shortcut** | The keys, hold or press to talk, the small display over other apps, and whether S4TS keeps running when closed |
| **Recognition** | Whisper, an installed [Hex CLI](https://github.com/anomalyco/hex/blob/dev/docs/cli.md) or [ElevenLabs Scribe](https://elevenlabs.io/docs/api-reference/speech-to-text/convert), the language, words to listen for and words to always change |
| **Text** | Copy or paste each line automatically, how long to keep history, and importing settings from S4TS 1 |

**Words to listen for** helps with names and terms. Whisper uses up to 400 characters of them, and Scribe charges extra. **Always change** fixes consistent mistakes before the words are spoken, one `heard => said` per line. The longest matching whole phrase wins, regardless of case. When a line was changed, History also shows what you said.

**Paste the text at the cursor** needs the global shortcut, with the same window in front until the end. Lines from the big key, the tray or a file are copied instead.

History lasts until you quit unless you choose 24 hours, 7 days or 30 days, which saves the text on this computer. S4TS asks before a shorter time would delete lines. It holds up to 100 lines or about 512 KiB. Cancelled recordings are not kept.

S4TS comes in silver and black, and follows the light or dark appearance of your system.

### Platform notes

| System | Setup |
| --- | --- |
| Windows 10 or 11, x64 | Allow desktop apps to use the microphone. Use left Alt in custom shortcuts. If a target runs as administrator, Windows may block pasting into it. |
| macOS 15 or later, Apple silicon | Allow Microphone access. **Allow the shortcut…** in **Settings → Shortcut** asks for Input Monitoring, and **Allow pasting…** in **Settings → Text** asks for Accessibility. If you run it from source, macOS may show your terminal instead of S4TS. Reopen the app after granting access. |
| Linux, x64 or ARM64 | Needs Ubuntu 22.04, Debian 12 or something newer, a Vulkan driver and `libgomp1`. X11 supports global shortcuts and guarded paste. On native Wayland use the talk key in the window, the tray if available, and **Copy**. Screen readers can't read the window yet. |

Whisper uses the processor by default. On Apple silicon it can use the graphics processor, which is experimental. The packages don't include what NVIDIA cards need: to use one, replace the files in the `whisper` folder with a CUDA build of [whisper.cpp b5907](https://github.com/ggml-org/whisper.cpp/releases/tag/b5907), then choose **NVIDIA GPU**.

## Run from source

S4TS is written in [Blood](https://blood-lang.org), with C and Objective-C where it talks to the system. You need [Blood 0.0.28](https://github.com/anomalyco/blood/releases/tag/v0.0.28) and Python 3.9 or later. Python only runs the build script. If you already have Blood, `blood toolchain install 0.0.28` adds this version.

| System | Also needed |
| --- | --- |
| Windows | LLVM with Clang 19 or later, and the Visual Studio build tools with the C++ desktop workload. Blood's [support for Windows](https://github.com/anomalyco/blood/blob/v0.0.28/docs/windows-bootstrap.md) is experimental. |
| macOS | The Xcode Command Line Tools |
| Linux | Clang 19 or later, `lld`, and the development packages listed in the [Build workflow](.github/workflows/build.yml) |

Run these from the project's folder. The first one downloads Whisper. On Linux it also prints a command that installs [wgpu-native](https://github.com/gfx-rs/wgpu-native), which draws the window.

```sh
python3 scripts/build.py --libraries
blood build -o build/app/s4ts
build/app/s4ts
```

On Windows, use `python` instead of `python3` and build `build/app/s4ts.exe`.

## Keys, data and older settings

- ElevenLabs uses [voice search](https://elevenlabs.io/docs/api-reference/voices/search), [text-to-speech](https://elevenlabs.io/docs/api-reference/text-to-speech/convert) and optional Scribe. Voice search requires permission to read voices. Give your key permission for the operations you choose. To show your credits, S4TS asks for your [subscription](https://elevenlabs.io/docs/api-reference/user/subscription/get) when it starts, after each line, and when you come back to it after five minutes. That generates no speech, but the key needs access to **User**. Without it, only the credits are missing. [60dB](https://docs.60db.ai/api-reference/tts/text-to-speech) is also available for speech with its own key and voice ID.
- API keys use the native system key store where available. If it cannot save a change, S4TS reports that the change lasts only for this session. The environment variables `ELEVENLABS_API_KEY` and `SIXTYDB_API_KEY` take precedence. Keep keys out of JSON and source control.
- Whisper processes audio locally after downloading model weights. Hex uses its local CLI with a temporary audio file. Scribe sends your input recording to ElevenLabs. Each synthesis sends the transcript or typed text to the selected voice provider. Cancelling stops subsequent steps, but an already submitted request can still be billed.
- The app stores `settings.json`, optional `history.json` and a few small notes, such as the window's position, in the user's S4TS configuration folder. These files are plain text. The usual locations are `%LOCALAPPDATA%\S4TS`, `~/Library/Preferences/S4TS` and `~/.config/S4TS`. Choosing **Until I quit** removes the saved history. Audio is never saved with it.
- To move from S4TS 1, open **Settings → Text → Import config.txt…**. Then choose the voice again in **Voices** and set your devices. The old file remains untouched and may contain plaintext keys. Remove it once everything works.

## Command line

The program is also a command. It prints the final text, saves generated speech to a **new** file, and leaves the clipboard, devices and history alone.

```sh
S4TS transcribe recording.wav --recognizer whisper
S4TS process recording.wav --output spoken.mp3 --json
S4TS speak "Good morning" --output greeting.mp3
```

On macOS it is `S4TS.app/Contents/MacOS/S4TS`, and on Windows `S4TS.com` in the app's folder.

`process` transcribes your recording once and generates speech from the result. `speak` sends typed text directly to the voice provider. For `transcribe` and `process`, use `--recognizer hex` or `--recognizer elevenlabs` to override Whisper. With 60dB, give the output a `.wav` extension.

`--settings PATH` accepts a partial JSON configuration, using factory values for omitted fields. See [local dictation](examples/dictation.json), [voice playback](examples/readback.json) and the [full settings definition](s4ts/core/settings.blood). `--json` returns `original`, `spoken`, `final`, `output` and `error`. When speech generation succeeds, `final` matches `spoken`. A nonzero exit status means the job failed.

## Build and test

```sh
blood check
blood test
python3 scripts/build.py
```

The tests use made-up services and devices, so they need no key, microphone or speaker. `scripts/build.py` builds the app for the computer it runs on, puts the app and its archive in `dist/`, and then starts the app's self-test, which draws the window without showing it. With a Whisper model already downloaded, give a speech file to check recognition too:

```sh
dist/S4TS.app/Contents/MacOS/S4TS --self-test recording.wav
```

The [Build workflow](.github/workflows/build.yml) does all of this for each system.

### How the parts fit

Everything is in [`s4ts`](s4ts), one folder for each part.

| Folder | What it does |
| --- | --- |
| [`core`](s4ts/core) | Settings, history, replacements, and the [session](s4ts/core/session.blood) that decides what comes next. It touches nothing outside itself. |
| [`voice`](s4ts/voice), [`ears`](s4ts/ears), [`sound`](s4ts/sound), [`store`](s4ts/store) | Voice services, speech recognition, devices and cables, and files and keys |
| [`work`](s4ts/work) | Runs the jobs beside the window, and drops results that are no longer wanted |
| [`look`](s4ts/look), [`window`](s4ts/window) | The finishes and the sand, and the window with its pages |
| [`cli`](s4ts/cli) | The command line |
| [`system`](s4ts/system), [`native`](s4ts/native) | What S4TS asks of the system, and the C and Objective-C that does it |
| [`trial`](s4ts/trial) | The made-up system that the tests use |

The controls follow [Hex](https://github.com/anomalyco/hex). S4TS uses Blood's own UI library, [whisper.cpp](https://github.com/ggml-org/whisper.cpp), [miniaudio](https://miniaud.io) and, on Linux, [wgpu-native](https://github.com/gfx-rs/wgpu-native). Their licences are in [`assets/licenses`](assets/licenses). The typeface is [Mona Sans](https://github.com/github/mona-sans), under the [SIL Open Font License](assets/fonts/OFL.txt).
