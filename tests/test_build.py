import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from scripts import build

HEADERS = {
    "darwin-arm64": b"\xcf\xfa\xed\xfe\x0c\x00\x00\x01",
    "darwin-x86_64": b"\xcf\xfa\xed\xfe\x07\x00\x00\x01",
    "linux-arm64": b"\x7fELF" + bytes(14) + b"\xb7\x00",
    "linux-x86_64": b"\x7fELF" + bytes(14) + b"\x3e\x00",
    "win32-arm64": b"MZ" + bytes(58) + b"\x40\x00\x00\x00PE\x00\x00\x64\xaa",
    "win32-x86_64": b"MZ" + bytes(58) + b"\x40\x00\x00\x00PE\x00\x00\x64\x86",
}


class FakeBlood:
    """Stands in for running the compilers that install() puts on disk."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.versions = {}
        self.builds = []
        self.code = 0
        self.output = HEADERS["linux-x86_64"]

    def install(self, folder: str, version: str = "1.2.3") -> Path:
        path = self.folder / folder / ("blood.exe" if build.WINDOWS else "blood")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(mode=0o755)
        self.versions[path] = version
        return path

    def run(self, command):
        if command[1:] == ["--version"]:
            return 0, f"blood {self.versions[command[0]]} (#abc)"
        self.builds.append(command[0])
        if self.output is not None:
            command[-1].write_bytes(self.output)
        return self.code, "the compiler's log"


@pytest.fixture
def blood(tmp_path, monkeypatch):
    root = tmp_path / "project"
    (root / "engine").mkdir(parents=True)
    (root / "engine" / "main.blood").write_text("fn main() {}")
    (root / "package.blood").write_text(
        'Package {\n    version: "2.0.0"\n    toolchain: "1.2.3"\n}\n'
    )
    fake = FakeBlood(tmp_path)
    monkeypatch.setattr(build, "ROOT", root)
    monkeypatch.setattr(build, "_run", fake.run)
    monkeypatch.setattr(build, "_target", lambda: "linux-x86_64")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("PATH", str(tmp_path / "path"))
    monkeypatch.delenv("BLOOD_CPU", raising=False)
    return fake


def test_builds_once_and_prints_nothing(blood, capfd):
    compiler = blood.install("path")

    engine = build.ensure_engine()

    assert engine == build.ROOT / "build" / build.ENGINE_NAME
    assert engine.read_bytes() == blood.output
    assert build.ensure_engine() == engine
    assert blood.builds == [compiler]
    assert capfd.readouterr() == ("", "")


def test_a_current_engine_needs_no_compiler(blood):
    blood.install("path")
    build.ensure_engine()
    for compiler in blood.versions:
        compiler.unlink()

    build.ensure_engine()


@pytest.mark.parametrize("change", ["edit", "add", "pin", "damage", "system", "cpu"])
def test_rebuilds_when_stale(blood, monkeypatch, change):
    blood.install("path")
    engine = build.ensure_engine()
    if change == "edit":
        (build.ROOT / "engine" / "main.blood").write_text("fn main() { }")
    elif change == "add":
        (build.ROOT / "engine" / "new.blood").touch()
    elif change == "pin":
        blood.install("path", "1.2.4")
        (build.ROOT / "package.blood").write_text('toolchain: "1.2.4"')
    elif change == "damage":
        engine.write_bytes(blood.output[:10])
    elif change == "system":  # The same folder, opened on another computer.
        blood.output = HEADERS["linux-arm64"]
        monkeypatch.setattr(build, "_target", lambda: "linux-arm64")
    else:
        monkeypatch.setenv("BLOOD_CPU", "native")

    build.ensure_engine()

    assert len(blood.builds) == 2
    assert engine.read_bytes() == blood.output


@pytest.mark.parametrize(
    ("code", "output", "message"),
    [
        (1, b"partial", "exit code 1.*\nthe compiler's log"),
        (0, None, "the compiler's log"),
        (0, HEADERS["linux-arm64"], "linux-arm64, but this Python needs linux-x86_64"),
        (0, HEADERS["win32-x86_64"], "for win32-x86_64"),
        (0, b"", "an unknown system"),
    ],
)
def test_a_bad_build_never_replaces_the_engine(blood, code, output, message):
    blood.install("path")
    engine = build.ensure_engine()
    before = engine.read_bytes()
    (build.ROOT / "engine" / "main.blood").write_text("broken")
    blood.code, blood.output = code, output

    with pytest.raises(RuntimeError, match=message):
        build.ensure_engine()

    assert engine.read_bytes() == before
    assert {path.name for path in engine.parent.iterdir()} == {
        build.ENGINE_NAME,
        "s4ts-engine.json",
        "s4ts-engine.lock",
    }
    # The old engine is not mistaken for a current one afterwards.
    with pytest.raises(RuntimeError):
        build.ensure_engine()


def test_simultaneous_callers_share_one_build(blood, monkeypatch):
    blood.install("path")

    def slow(command):
        time.sleep(0.1)
        return blood.run(command)

    monkeypatch.setattr(build, "_run", slow)
    with ThreadPoolExecutor(3) as pool:
        engines = [pool.submit(build.ensure_engine) for _ in range(3)]
    assert len({engine.result() for engine in engines}) == 1
    assert len(blood.builds) == 1


def test_a_running_engine_that_cannot_be_replaced(blood, monkeypatch):
    blood.install("path")

    def locked(*_):
        raise PermissionError("in use")

    monkeypatch.setattr(build.os, "replace", locked)
    with pytest.raises(RuntimeError, match="Close S4TS"):
        build.ensure_engine()


@pytest.mark.parametrize("folder", ["path", "home/.blood/bin", "home/.blood/toolchains/v1.2.3"])
def test_finds_the_compiler(blood, folder):
    compiler = blood.install(folder)
    build.ensure_engine()
    assert blood.builds == [compiler]


def test_finds_the_windows_install(blood, monkeypatch):
    monkeypatch.setattr(build, "WINDOWS", True)
    compiler = blood.install("local/Programs/Blood/bin")
    build.ensure_engine()
    assert blood.builds == [compiler]


def test_skips_compilers_that_ignore_the_pin(blood):
    old = blood.install("path", "1.2.2")
    with pytest.raises(RuntimeError, match="needs Blood 1.2.3") as error:
        build.ensure_engine()
    assert f"{old}: blood 1.2.2" in str(error.value)

    compiler = blood.install("home/.blood/bin")
    build.ensure_engine()
    assert blood.builds == [compiler]


def test_never_runs_a_compiler_from_a_relative_path(blood, monkeypatch):
    blood.install("here")
    monkeypatch.chdir(blood.folder)
    monkeypatch.setenv("PATH", build.os.pathsep.join(["here", "", "."]))
    with pytest.raises(RuntimeError, match="Install v1.2.3 from https://"):
        build.ensure_engine()


def test_missing_sources_are_reported(blood):
    (build.ROOT / "package.blood").unlink()
    with pytest.raises(RuntimeError, match="package.blood"):
        build.ensure_engine()


@pytest.mark.parametrize("target", HEADERS)
def test_reads_the_target_from_a_binary(tmp_path, target):
    path = tmp_path / "engine"
    path.write_bytes(HEADERS[target])
    assert build._binary_target(path) == target


def test_the_pin_and_a_portable_cpu_apply(monkeypatch):
    monkeypatch.setenv("BLOOD_TOOLCHAIN", "local")
    monkeypatch.delenv("BLOOD_CPU", raising=False)
    environment = build._environment()
    assert "BLOOD_TOOLCHAIN" not in environment
    assert environment["BLOOD_CPU"] == "generic"
    monkeypatch.setenv("BLOOD_CPU", "native")
    assert build._environment()["BLOOD_CPU"] == "native"


def test_command_line(blood, capsys, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["build.py"])
    assert build.main() == 1
    assert "needs Blood 1.2.3" in capsys.readouterr().err

    blood.install("path")
    assert build.main() == 0
    assert build.ENGINE_NAME in capsys.readouterr().out


def test_build_subprocess_has_no_provider_keys(monkeypatch):
    for key in ("ELEVENLABS_API_KEY", "SIXTYDB_API_KEY"):
        monkeypatch.setenv(key, "offline-example")
        assert key not in build._environment()


@pytest.mark.parametrize(
    ("platform", "executable"),
    [
        ("win32", "dist/S4TS/S4TS.exe"),
        ("darwin", "dist/S4TS.app/Contents/MacOS/S4TS"),
        ("linux", "dist/S4TS/S4TS"),
    ],
)
def test_bundle_runs_the_frozen_self_test(blood, monkeypatch, platform, executable):
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        return build.subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(sys, "argv", ["build.py", "--bundle"])
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(build, "WINDOWS", platform == "win32")
    monkeypatch.setattr(build.subprocess, "run", run)
    blood.install("path")
    assert build.main() == 0
    assert calls == [
        [sys.executable, "-m", "PyInstaller", "--noconfirm", "S4TS.spec"],
        [build.ROOT / executable, "--self-test"],
    ]


def test_failed_frozen_bundle_is_not_reported_as_success(blood, monkeypatch):
    def run(args, **kwargs):
        return build.subprocess.CompletedProcess(args, int("--self-test" in args))

    monkeypatch.setattr(sys, "argv", ["build.py", "--bundle"])
    monkeypatch.setattr(build.subprocess, "run", run)
    blood.install("path")
    assert build.main() == 1
