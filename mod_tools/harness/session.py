import hashlib
import os
import shutil
import struct
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from mod_tools import report
from mod_tools.harness import files, protocol, rundir
from mod_tools.harness.launch import Launch
from mod_tools.harness.verdict import Evidence
from mod_tools.report import ToolError

POLL_SECONDS = 3
DELETE_TRIES = 15
EXIT_SECONDS = 60
LOADER_FAILURE = 'Uncaught exception in thread "main"'
NO_GL_CONTEXT = "X Error of failed request:  BadAlloc"
START_TRIES = 3
START_RETRY_SECONDS = 30
PNG_HEADER_SIZE = 24
PNG_WIDTH_AND_HEIGHT = slice(16, 24)


def harness_root(checkout: Path, mod_id: str) -> Path:
    checkout_id = hashlib.sha256(str(checkout).encode()).hexdigest()[:8]
    uid = os.getuid() if hasattr(os, "getuid") else 0
    return Path(tempfile.gettempdir()) / f"{mod_id}-harness-{uid}" / f"{checkout.name}-{checkout_id}"


@dataclass(frozen=True)
class Finished:
    harness: Path
    launch: Launch
    images: list[Path]
    hung: bool


class System(Protocol):
    def game_uses(self, harness: Path) -> bool: ...

    def start(self, launch: Launch) -> int: ...

    def alive(self, pid: int) -> bool: ...

    def stop(self, pid: int, harness: Path) -> None: ...

    def sleep(self, seconds: float) -> None: ...

    def now(self) -> float: ...


def open_harness(root: Path, name: str, commands: list[str], system: System) -> Path:
    harness = root / name
    if system.game_uses(harness):
        raise ToolError(f"a game with the harness {harness} is already running")
    for _ in range(DELETE_TRIES):
        shutil.rmtree(harness, ignore_errors=True)
        if not harness.exists():
            break
        system.sleep(1)
    if harness.exists():
        raise ToolError(f"cannot delete {harness}; stop the process that uses it")
    files.write_lines(harness / protocol.COMMANDS, commands)
    return harness


def wait_for_exit(pid: int, system: System) -> None:
    exit_by = system.now() + EXIT_SECONDS
    while system.now() < exit_by and system.alive(pid):
        system.sleep(1)


def play(launch: Launch, harness: Path, timeout: float, system: System, say: Callable[[str], None]) -> tuple[bool, bool]:
    pid = system.start(launch)
    deadline = system.now() + timeout
    got_gl_context = True
    quit_seen = False
    while system.now() < deadline:
        system.sleep(POLL_SECONDS)
        if not system.alive(pid):
            break
        game_log = files.read_text(launch.log)
        if LOADER_FAILURE in game_log:
            say("the loader did not start")
            break
        if NO_GL_CONTEXT in game_log:
            say("the GPU memory is full, so the game got no GL context")
            got_gl_context = False
            break
        if protocol.ran_quit(files.read_lines(harness / protocol.LOG)):
            quit_seen = True
            wait_for_exit(pid, system)
            break
    hung = quit_seen and system.alive(pid)
    if system.alive(pid):
        say("still running; stopping it")
        system.stop(pid, harness)
    return got_gl_context, hung


def collect(harness: Path, out: Path) -> list[Path]:
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True, exist_ok=True)
    images = sorted(harness.glob("*.png"))
    for kept in [*images, *harness.glob(protocol.LOG)]:
        shutil.copy2(kept, out)
    return images


def run(
    root: Path,
    label: str,
    harness_name: str,
    commands: list[str],
    launch_of: Callable[[Path], Launch],
    out: Path,
    timeout: float,
    system: System,
) -> Finished:
    def say(message: str) -> None:
        report.say(label, message)

    hung = False
    for tries_left in reversed(range(START_TRIES)):
        harness = open_harness(root, harness_name, commands, system)
        launch = launch_of(harness)
        say("launching hidden")
        got_gl_context, hung = play(launch, harness, timeout, system, say)
        if got_gl_context or not tries_left:
            break
        system.sleep(START_RETRY_SECONDS)
    images = collect(harness, out)
    say(f"{len(images)} screenshots -> {out}")
    return Finished(harness, launch, images, hung)


def png_size(file: Path) -> tuple[int, int] | None:
    with file.open("rb") as stream:
        header = stream.read(PNG_HEADER_SIZE)
    return struct.unpack(">II", header[PNG_WIDTH_AND_HEIGHT]) if len(header) == PNG_HEADER_SIZE else None


def read_evidence(harness: Path, game_log: Path, run_dir: Path, mod_id: str, hung: bool = False) -> Evidence:
    return Evidence(
        harness_log=files.read_lines(harness / protocol.LOG),
        game_log=files.read_text(game_log),
        taken_commands=files.read_lines(harness / protocol.TAKEN),
        image_sizes={image.name: png_size(image) for image in harness.glob("*.png")},
        has_config=rundir.mod_config(run_dir, mod_id).is_file(),
        hung=hung,
    )
