"""Build the Blood speech engine, and optionally package the app.

    python scripts/build.py            update build/s4ts-engine if it is out of date
    python scripts/build.py --bundle   also package the app in dist/ with PyInstaller

The app calls ensure_engine() when it runs from source.
"""

import argparse
import contextlib
import hashlib
import importlib.util
import json
import os
import platform
import re
import subprocess
import sys
import sysconfig
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt

ROOT = Path(__file__).resolve().parent.parent
WINDOWS = sys.platform == "win32"
ENGINE_NAME = "s4ts-engine.exe" if WINDOWS else "s4ts-engine"
_BUILD_SECONDS = 600
_RELEASES = "https://github.com/anomalyco/blood/releases"

# The machine field of each executable format, for the CPUs Blood builds for.
_MACHINES = {
    ("darwin", 0x0100000C): "darwin-arm64",
    ("darwin", 0x01000007): "darwin-x86_64",
    ("linux", 183): "linux-arm64",
    ("linux", 62): "linux-x86_64",
    ("win32", 0xAA64): "win32-arm64",
    ("win32", 0x8664): "win32-x86_64",
}


def ensure_engine() -> Path:
    """Return the path of an up-to-date engine, building it first if needed.

    Prints nothing. Raises RuntimeError with a message that says what to fix.
    """
    engine = ROOT / "build" / ENGINE_NAME
    stamp = ROOT / "build" / "s4ts-engine.json"
    try:
        # Taken before building, so an edit made meanwhile causes another build.
        inputs = _inputs()
        if _is_current(engine, stamp, inputs):
            return engine
        engine.parent.mkdir(exist_ok=True)
        with _lock(ROOT / "build" / "s4ts-engine.lock"):
            if not _is_current(engine, stamp, inputs):  # Nobody else built it meanwhile.
                _build(engine, inputs["target"])
                stamp.write_text(json.dumps(inputs | {"engine": _hash(engine)}), "utf-8")
    except OSError as error:
        raise RuntimeError(f"Could not build the speech engine: {error}") from error
    return engine


def manifest(field: str) -> str:
    """Return a text field of package.blood, such as version or toolchain."""
    text = (ROOT / "package.blood").read_text("utf-8")
    match = re.search(rf'^\s*{field}:\s*"([^"]+)"', text, re.MULTILINE)
    if match is None:
        raise RuntimeError(f"package.blood has no {field} field.")
    return match[1]


def _inputs() -> dict[str, str]:
    """Describe everything that decides what the build produces."""
    sources = [ROOT / "package.blood", *sorted((ROOT / "engine").rglob("*.blood"))]
    if (lock := ROOT / "package.lock").exists():
        sources.append(lock)
    digest = hashlib.sha256()
    for path in sources:
        digest.update(f"{path.relative_to(ROOT).as_posix()} {_hash(path)}\n".encode())
    return {
        "target": _target(),
        "cpu": _environment()["BLOOD_CPU"],
        "sources": digest.hexdigest(),
    }


def _is_current(engine: Path, stamp: Path, inputs: dict[str, str]) -> bool:
    """Compare contents, as Git and shared folders do not keep modification times."""
    try:
        return json.loads(stamp.read_bytes()) == inputs | {"engine": _hash(engine)}
    except (OSError, ValueError):  # Not built here yet, or interrupted.
        return False


@contextlib.contextmanager
def _lock(path: Path) -> Iterator[None]:
    """Let one process build at a time. Blood stops the older of two builds.

    The system drops the lock if its holder dies, so it is never left behind.
    """
    with path.open("ab") as file:
        file.seek(0)
        if fcntl:
            fcntl.flock(file, fcntl.LOCK_EX)
            yield
            return
        deadline = time.monotonic() + _BUILD_SECONDS
        while True:
            try:
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.1)
        try:
            yield
        finally:
            msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)


def _build(engine: Path, target: str) -> None:
    compiler = _find_compiler(manifest("toolchain"))
    # The engine only appears under its real name once it is complete and checked.
    with tempfile.TemporaryDirectory(
        prefix="engine-", dir=engine.parent, ignore_cleanup_errors=True
    ) as folder:
        output = Path(folder) / ENGINE_NAME
        code, log = _run([compiler, "build", "--release", "--no-color", "-o", output])
        if code != 0 or not output.is_file():
            raise RuntimeError(
                f"Blood could not build the speech engine (exit code {code}).\n{log}"
            )
        built = _binary_target(output)
        if built != target:
            raise RuntimeError(
                f"{compiler} built an engine for {built}, but this Python needs "
                f"{target}. Use a Python and a Blood compiler for the same system."
            )
        for attempt in range(6):
            try:
                os.replace(output, engine)
                break
            except PermissionError as error:
                # A new Windows binary may be locked briefly while it is scanned.
                if not WINDOWS or attempt == 5:
                    raise RuntimeError(
                        f"Could not replace {engine}. Close S4TS and try again."
                    ) from error
                time.sleep(0.1)


def _find_compiler(version: str) -> Path:
    """Return a compiler that uses the pinned version for this project.

    Blood reads the pin and switches by itself when that version is installed, so
    the user's default version can stay different.
    """
    name = "blood.exe" if WINDOWS else "blood"
    home = Path.home() / ".blood"
    path = os.environ.get("PATH", "").split(os.pathsep)
    folders = [Path(entry.strip('"')) for entry in path]
    folders.append(home / "bin")
    if WINDOWS and (local := os.environ.get("LOCALAPPDATA")):
        folders.append(Path(local) / "Programs" / "Blood" / "bin")
    folders.append(home / "toolchains" / f"v{version}")

    # A relative PATH entry could run a program from the current directory.
    compilers = [folder / name for folder in folders if folder.is_absolute()]
    rejected = []
    for compiler in dict.fromkeys(compilers):
        if not os.access(compiler, os.X_OK):
            continue
        try:
            code, output = _run([compiler, "--version"])
        except (OSError, RuntimeError) as error:
            rejected.append((compiler, error))
            continue
        found = re.match(r"blood (\S+)", output)
        if code == 0 and found and found[1] == version:
            return compiler
        rejected.append((compiler, output or f"exit code {code}"))

    lines = [f"Building the speech engine needs Blood {version}."]
    if rejected:
        lines += ["Found only:", *(f"  {path}: {why}" for path, why in rejected)]
    if rejected and not WINDOWS:  # Blood cannot download itself there yet.
        lines.append(f"Run: {rejected[0][0]} toolchain install {version}")
    else:
        lines.append(f"Install v{version} from {_RELEASES}")
    raise RuntimeError("\n".join(lines))


def _run(command: list[str | Path]) -> tuple[int, str]:
    """Run Blood in the project folder and return its exit code and output."""
    try:
        result = subprocess.run(
            command,
            check=False,
            cwd=ROOT,
            env=_environment(),
            stdin=subprocess.DEVNULL,  # Never wait for an answer to a prompt.
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=_BUILD_SECONDS,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(
            f"{command[0]} did not finish within {_BUILD_SECONDS // 60} minutes."
        ) from error
    return result.returncode, result.stdout.decode("utf-8", "replace").strip()


def _environment() -> dict[str, str]:
    environment = dict(os.environ)
    environment.pop("ELEVENLABS_API_KEY", None)
    environment.pop("SIXTYDB_API_KEY", None)
    environment.pop("BLOOD_TOOLCHAIN", None)  # It would override package.blood.
    # Blood's default needs AVX2 on x86-64, which not every user's computer has.
    environment.setdefault("BLOOD_CPU", "generic")
    return environment


def _target() -> str:
    """Return the system and CPU of this Python, which PyInstaller also targets."""
    machine = platform.machine()
    if WINDOWS:  # There, platform reports the computer even when Python is emulated.
        machine = sysconfig.get_platform().removeprefix("win-")
    machine = machine.lower()
    machine = {"amd64": "x86_64", "aarch64": "arm64"}.get(machine, machine)
    return f"{sys.platform}-{machine}"


def _binary_target(path: Path) -> str:
    """Read the system and CPU from an executable's header."""
    data = path.read_bytes()
    key = None
    if data[:4] == b"\xcf\xfa\xed\xfe":
        key = "darwin", int.from_bytes(data[4:8], "little")
    elif data[:4] == b"\x7fELF":
        key = "linux", int.from_bytes(data[18:20], "little")
    elif data[:2] == b"MZ":
        header = int.from_bytes(data[60:64], "little")
        key = "win32", int.from_bytes(data[header + 4 : header + 6], "little")
    return _MACHINES.get(key, "an unknown system")


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description="Build S4TS.")
    parser.add_argument("--bundle", action="store_true", help="also package the app in dist/")
    options = parser.parse_args()
    try:
        print(ensure_engine())
    except RuntimeError as error:
        print(error, file=sys.stderr)
        return 1
    if not options.bundle:
        return 0
    if importlib.util.find_spec("PyInstaller") is None:
        print(
            "Packaging needs PyInstaller. Run: "
            f"{sys.executable} -m pip install -r requirements-dev.txt",
            file=sys.stderr,
        )
        return 1
    command = [sys.executable, "-m", "PyInstaller", "--noconfirm", "S4TS.spec"]
    result = subprocess.run(command, check=False, cwd=ROOT)
    if result.returncode:
        return result.returncode
    app = ROOT / "dist" / "S4TS" / ("S4TS.exe" if WINDOWS else "S4TS")
    if sys.platform == "darwin":
        app = ROOT / "dist" / "S4TS.app" / "Contents" / "MacOS" / "S4TS"
    try:
        test = subprocess.run([app, "--self-test"], check=False, cwd=ROOT, timeout=60)
    except (subprocess.TimeoutExpired, OSError) as exc:
        print(f"Could not verify the packaged application. {exc}", file=sys.stderr)
        return 1
    if test.returncode:
        print("The packaged application failed its self-test.", file=sys.stderr)
        return 1
    print(f"Verified {app}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
