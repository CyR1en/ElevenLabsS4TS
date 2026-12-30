# PyInstaller settings for the packaged app: python scripts/build.py --bundle
#
# dist/S4TS holds the app on every system. macOS also gets dist/S4TS.app, the one to
# open there, as only an app bundle can ask for the microphone.

import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

ROOT = Path(SPECPATH)
sys.path.insert(0, str(ROOT))

from scripts.build import ensure_engine, manifest

ICONS = {"win32": "s4ts.ico", "darwin": "s4ts.icns"}
icon = str(ROOT / "assets" / ICONS[sys.platform]) if sys.platform in ICONS else None

# pynput picks its backend by name at run time. PyInstaller's hook finds them by
# importing pynput, which fails on Linux without a display.
PYNPUT = {
    "win32": ["keyboard._win32", "mouse._win32"],
    "darwin": ["keyboard._darwin", "mouse._darwin"],
}.get(sys.platform, ["keyboard._xorg", "mouse._xorg"])

analysis = Analysis(
    [str(ROOT / "ui.py")],
    pathex=[str(ROOT)],
    binaries=[
        (str(ensure_engine()), "."),
        # Windows loads every DLL in this folder by name.
        *collect_dynamic_libs("ctranslate2"),
    ],
    datas=[
        (str(ROOT / "assets" / "s4ts.svg"), "assets"),
        (str(ROOT / "assets" / "fonts"), "assets/fonts"),
        *collect_data_files("faster_whisper"),  # The voice detection model.
    ],
    hiddenimports=[
        *(f"s4ts.{path.stem}" for path in sorted((ROOT / "s4ts").glob("[!_]*.py"))),
        *(f"pynput.{name}" for name in PYNPUT),
        "faster_whisper",
        "keyring",
    ],
    # Optional imports of the packages above that the app never reaches.
    excludes=[
        "_pytest",
        "numpy.f2py",
        "pygments",
        "pytest",
        "requests",
        "setuptools",
        "tkinter",
        "urllib3",
    ],
)

# The computer's own ALSA library knows where its plugins are, and they lead to the sound
# service. Ours would look in the folders of the system that built it, and find no devices.
analysis.binaries = [
    entry for entry in analysis.binaries if not entry[0].startswith("libasound.so")
]

exe = EXE(
    PYZ(analysis.pure),
    analysis.scripts,
    exclude_binaries=True,
    name="S4TS",
    icon=icon,
    console=False,
    upx=False,
)
app = COLLECT(exe, analysis.binaries, analysis.datas, name="S4TS", upx=False)

if sys.platform == "darwin":
    BUNDLE(
        app,
        name="S4TS.app",
        icon=icon,
        version=manifest("version"),
        bundle_identifier="io.github.cyr1en.s4ts",
        info_plist={
            "CFBundleVersion": manifest("version"),
            "LSMinimumSystemVersion": "15.0",  # Blood's engine needs it.
            "NSMicrophoneUsageDescription": (
                "S4TS records your voice to turn it into text and speech."
            ),
        },
    )
