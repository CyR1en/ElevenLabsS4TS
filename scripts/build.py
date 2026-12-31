"""Build S4TS for this computer.

    python3 scripts/build.py              make the app and its archive in dist/, and test it
    python3 scripts/build.py --libraries  only get what `blood build` and `blood test` need

Needs Python 3.9 or later, and nothing else from it. What comes from elsewhere has its checksum here.
"""

import argparse
import hashlib
import io
import os
import platform
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD, DIST = ROOT / "build", ROOT / "dist"
BLOOD_RELEASES = "https://github.com/anomalyco/blood/releases"

# Whisper: https://github.com/ggml-org/whisper.cpp/releases/tag/b5907
WHISPER = "https://github.com/ggml-org/whisper.cpp/releases/download/b5907/"
WHISPER_FILES = {
    "macos-arm64": ("whisper-b5907-xcframework.zip", "2482ad38f3c8f25a0521d284c9ad3e5838aaa812f57c936f32624b9b7b1bc36c"),
    "windows-x64": ("whisper-bin-x64.zip", "ecca07b277d943e9b9f4712856a144b857271a6b333104e511e1988e80db582b"),
    "linux-x64": ("whisper-bin-ubuntu-x64.tar.gz", "a6199027fe5b4239c84171d2bca4c0ff44ec86a515494d5a39b237b212d429bd"),
    "linux-arm64": ("whisper-bin-ubuntu-arm64.tar.gz", "da2e86ac058e1db0281167355428665b82c0d92e4506d186a3894bec55ceefef"),
}
# What draws the window on Linux: https://github.com/gfx-rs/wgpu-native/releases/tag/v29.0.1.1
WGPU = "https://github.com/gfx-rs/wgpu-native/releases/download/v29.0.1.1/"
WGPU_FILES = {
    "linux-x64": ("wgpu-linux-x86_64-release.zip", "95a4d90c071005a98d03eab348beaa6b07e16eb00d1dcdb9f8348f75eb97ec5a"),
    "linux-arm64": ("wgpu-linux-aarch64-release.zip", "015fcdf1dbae82e614a783cc38017e5399ae0927a889fe9b69c9b664bc61b47a"),
}


class Problem(Exception):
    """Something that the person at the keyboard can fix."""


def manifest(field):
    """Return a text field of package.blood, such as version or toolchain."""
    found = re.search(rf'^\s*{field}:\s*"([^"]+)"', (ROOT / "package.blood").read_text("utf-8"), re.MULTILINE)
    if not found:
        raise Problem(f"package.blood has no {field}.")
    return found[1]


def this_target():
    system = {"darwin": "macos", "win32": "windows", "linux": "linux"}.get(sys.platform, sys.platform)
    machine = {"amd64": "x64", "x86_64": "x64", "aarch64": "arm64"}.get(platform.machine().lower(), platform.machine().lower())
    target = f"{system}-{machine}"
    if target not in WHISPER_FILES:
        raise Problem(f"S4TS can't be built for {target}. It can for {', '.join(WHISPER_FILES)}.")
    return target


def fetch(base, name, checksum):
    """Return the contents of a file, from build/downloads if it is there already."""
    kept = BUILD / "downloads" / name
    if not kept.is_file():
        print(f"Downloading {name}", file=sys.stderr, flush=True)
        kept.parent.mkdir(parents=True, exist_ok=True)
        part = kept.with_name(name + ".part")
        with urllib.request.urlopen(base + name, timeout=60) as answer, part.open("wb") as file:
            shutil.copyfileobj(answer, file)
        part.replace(kept)
    data = kept.read_bytes()
    if hashlib.sha256(data).hexdigest() != checksum:
        kept.unlink()
        raise Problem(f"{name} is not the file that S4TS was tested with. Try again.")
    return data


def write(path, data, runs=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(0o755 if runs else 0o644)


def put_whisper(target, folder):
    """Put Whisper into a folder, in the shape in which S4TS looks for it."""
    data = fetch(WHISPER, *WHISPER_FILES[target])
    if folder.exists():
        shutil.rmtree(folder)
    if target.startswith("linux"):
        with tarfile.open(fileobj=io.BytesIO(data)) as archive:
            for item in archive.getmembers():
                name = item.name.rpartition("/")[2]
                # Each library once, under the name by which the others ask for it.
                if re.fullmatch(r"lib(whisper|ggml|ggml-base)\.so\.\d+|libggml-cpu[\w-]*\.so", name):
                    write(folder / name, archive.extractfile(item).read(), runs=True)
        return
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if target.startswith("windows"):
            for name in archive.namelist():
                if re.fullmatch(r"Release/(whisper|ggml|ggml-base|ggml-cpu-\w+)\.dll", name):
                    write(folder / name.rpartition("/")[2], archive.read(name))
            return
        inside = "build-apple/whisper.xcframework/macos-arm64_x86_64/whisper.framework/Versions/A/"
        framework = folder / "whisper.framework"
        library = framework / "Versions" / "A" / "whisper"
        write(library, archive.read(inside + "whisper"), runs=True)
        write(framework / "Versions" / "A" / "Resources" / "Info.plist", archive.read(inside + "Resources/Info.plist"))
    run("lipo", library, "-thin", "arm64", "-output", library)
    (framework / "Versions" / "Current").symlink_to("A")
    for name in ("whisper", "Resources"):
        (framework / name).symlink_to(f"Versions/Current/{name}")
    run("codesign", "--force", "--sign", "-", framework)


def put_wgpu(target):
    """Get the library that draws the window. Only Linux needs one, and Blood takes its headers from the system's folders alone."""
    folder, ready = BUILD / "wgpu", True
    with zipfile.ZipFile(io.BytesIO(fetch(WGPU, *WGPU_FILES[target]))) as archive:
        for name in archive.namelist():
            # The other library in there would have to be on every computer.
            if name.endswith("lib/libwgpu_native.a") or re.search(r"include/.+\.h$", name):
                write(folder / name, archive.read(name))
                there = Path("/usr/local") / name
                ready = ready and there.is_file() and there.read_bytes() == archive.read(name)
    if ready:
        return None
    return f"cp -R {shlex.quote(str(folder / 'include'))} {shlex.quote(str(folder / 'lib'))} /usr/local/"


def run(*command, **more):
    """Run a program in the project's folder, and stop if it fails."""
    done = subprocess.run([str(word) for word in command], check=False, cwd=ROOT, stdin=subprocess.DEVNULL, **more)
    if done.returncode:
        said = (done.stdout or b"").decode("utf-8", "replace") + (done.stderr or b"").decode("utf-8", "replace")
        raise Problem(f"{Path(command[0]).name} failed with exit code {done.returncode}.\n{said}".rstrip())
    return done


def environment(target):
    """What the compiler finds in its environment."""
    env = {name: value for name, value in os.environ.items() if name not in ("ELEVENLABS_API_KEY", "SIXTYDB_API_KEY", "BLOOD_TOOLCHAIN")}
    if not target.startswith("macos"):
        # The defaults need AVX2, and on ARM what a Raspberry Pi 4 doesn't have.
        env.setdefault("BLOOD_CPU", "x86-64" if target.endswith("x64") else "generic")
    if target.startswith("linux"):
        env["BLOOD_NO_RELR"] = "1"  # Ubuntu 22.04 doesn't know this way to shorten a program.
        command = put_wgpu(target)
        if command:
            raise Problem(f"The window needs wgpu-native. Install it with this command, then try again:\n  sudo {command}")
        if "BLOOD_CC" not in env:
            newest = next((f"clang-{n}" for n in range(30, 18, -1) if shutil.which(f"clang-{n}")), None)
            if newest:
                env["BLOOD_CC"] = newest
    return env


def compiler(env):
    """Return the Blood that this project asks for."""
    version = manifest("toolchain")
    name = "blood.exe" if os.name == "nt" else "blood"
    folders = [Path(entry.strip('"')) for entry in env.get("PATH", "").split(os.pathsep)]
    folders += [Path.home() / ".blood" / "bin", Path.home() / ".blood" / "toolchains" / f"v{version}"]
    if env.get("LOCALAPPDATA"):
        folders.append(Path(env["LOCALAPPDATA"]) / "Programs" / "Blood" / "bin")
    for folder in folders:
        found = folder / name
        # A relative folder could hold anything.
        if folder.is_absolute() and os.access(found, os.X_OK):
            asked = subprocess.run([found, "--version"], check=False, cwd=ROOT, env=env, capture_output=True, timeout=60)
            if asked.stdout.decode("utf-8", "replace").split()[1:2] == [version]:
                return found
    raise Problem(f"This needs Blood {version}: {BLOOD_RELEASES}/tag/v{version}")


def put_common(folder):
    """The typeface and the licences of all that comes with S4TS."""
    shutil.copytree(ROOT / "assets" / "fonts", folder / "fonts")
    shutil.copytree(ROOT / "assets" / "licenses", folder / "licenses")


def pack_mac(program):
    app = DIST / "S4TS.app"
    if app.exists():
        shutil.rmtree(app)
    inside = app / "Contents"
    write(inside / "MacOS" / "S4TS", program.read_bytes(), runs=True)
    put_common(inside / "Resources")
    shutil.copy(ROOT / "assets" / "s4ts.icns", inside / "Resources")
    put_whisper("macos-arm64", inside / "Frameworks")
    about = {
        "CFBundleName": "S4TS",
        "CFBundleDisplayName": "S4TS",
        "CFBundleIdentifier": "io.github.cyr1en.s4ts",
        "CFBundleExecutable": "S4TS",
        "CFBundleIconFile": "s4ts.icns",
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": manifest("version"),
        "CFBundleVersion": manifest("version"),
        "LSMinimumSystemVersion": "15.0",
        "NSHighResolutionCapable": True,
        "NSMicrophoneUsageDescription": "S4TS records your voice to turn it into text and speech.",
    }
    write(inside / "Info.plist", plistlib.dumps(about))
    run("codesign", "--force", "--sign", "-", app)
    run("codesign", "--verify", "--deep", "--strict", app)
    archive = DIST / "S4TS-macOS-arm64.zip"
    archive.unlink(missing_ok=True)
    run("ditto", "-c", "-k", "--keepParent", app, archive)
    return inside / "MacOS" / "S4TS", archive


def windowed(program):
    """Return the program without the console window that Windows would open for it."""
    data = bytearray(program)
    header = int.from_bytes(data[60:64], "little")
    subsystem = header + 24 + 68
    if data[header : header + 4] != b"PE\0\0" or int.from_bytes(data[subsystem : subsystem + 2], "little") != 3:
        raise Problem("The program that Blood made for Windows has an unexpected shape.")
    data[subsystem : subsystem + 2] = (2).to_bytes(2, "little")
    return bytes(data)


def put_runtime(folder):
    """Microsoft's libraries for C and C++, which are not on every computer. Whisper and S4TS need them."""
    finder = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
    found = run(finder, "-latest", "-products", "*", "-find", r"VC\Redist\MSVC\**\x64\Microsoft.VC*\*.dll", capture_output=True)
    paths = {Path(line).name.lower(): Path(line) for line in found.stdout.decode("utf-8", "replace").splitlines() if "onecore" not in line.lower()}
    for name in ("vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll", "vcomp140.dll"):
        if name not in paths:
            raise Problem(f"Visual Studio came without {name}. Add the C++ desktop workload to it.")
        shutil.copy(paths[name], folder)


def nobody(item):
    """Leave out who made the archive."""
    item.uid = item.gid = 0
    item.uname = item.gname = ""
    return item


def pack_folder(target, program):
    folder = DIST / "S4TS"
    if folder.exists():
        shutil.rmtree(folder)
    put_common(folder)
    put_whisper(target, folder / "whisper")
    if target.startswith("windows"):
        app = folder / "S4TS.exe"
        write(app, windowed(program.read_bytes()))
        write(folder / "S4TS.com", program.read_bytes())  # The same, for a terminal. "S4TS" finds this one first.
        put_runtime(folder)
        archive = DIST / "S4TS-Windows-x64.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as out:
            for path in sorted(folder.rglob("*")):
                out.write(path, path.relative_to(DIST))
        return folder / "S4TS.com", archive
    app = folder / "S4TS"
    write(app, program.read_bytes(), runs=True)
    shutil.copy(ROOT / "assets" / "s4ts.svg", folder)
    archive = DIST / f"S4TS-{target}.tar.gz"
    with tarfile.open(archive, "w:gz") as out:
        out.add(folder, "S4TS", filter=nobody)
    return app, archive


def main():
    options = argparse.ArgumentParser(description="Build S4TS for this computer.")
    options.add_argument("--libraries", action="store_true", help="only get what `blood build` and `blood test` need")
    options.add_argument("--no-test", action="store_true", help="don't start the finished app, for a computer without graphics")
    options = options.parse_args()
    target = this_target()
    if options.libraries:
        put_whisper(target, BUILD / "app" / "whisper")
        command = put_wgpu(target) if target.startswith("linux") else None
        if command:
            print(f"Install wgpu-native with:\n  sudo {command}")
        return
    env = environment(target)
    program = BUILD / "app" / ("s4ts.exe" if os.name == "nt" else "s4ts")
    program.parent.mkdir(parents=True, exist_ok=True)
    DIST.mkdir(exist_ok=True)
    run(compiler(env), "build", "--release", "-o", program, env=env)
    app, archive = pack_mac(program) if target.startswith("macos") else pack_folder(target, program)
    if not options.no_test:
        run(app, "--self-test", timeout=120)
    print(f"{archive.relative_to(ROOT)}, {archive.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    try:
        main()
    except Problem as problem:
        sys.exit(str(problem))
    except (OSError, subprocess.TimeoutExpired) as problem:
        sys.exit(f"Could not build S4TS: {problem}")
