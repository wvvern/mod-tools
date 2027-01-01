import argparse
import shutil
from collections.abc import Iterable
from pathlib import Path

from mod_tools.harness import files
from mod_tools.report import ToolError

BASE_QUIET_OPTIONS = {
    "onboardAccessibility": "false",
    "narrator": "0",
    "pauseOnLostFocus": "false",
    "tutorialStep": "none",
    "skipMultiplayerWarning": "true",
    "joinedFirstServer": "true",
    "fullscreen": "false",
    "panoramaScrollSpeed": "0.0",
}


def quiet_options(mute_master: bool = True, extra: dict[str, str] | None = None) -> dict[str, str]:
    options = dict(BASE_QUIET_OPTIONS)
    if mute_master:
        options["soundCategory_master"] = "0.0"
    if extra:
        options.update(extra)
    return options


def mod_config(run_dir: Path, mod_id: str) -> Path:
    return run_dir / "config" / mod_id / "config.json"


def read_options(file: Path) -> dict[str, str]:
    options = {}
    for line in files.read_lines(file):
        key, separator, value = line.partition(":")
        if separator:
            options[key] = value
    return options


def write_options(file: Path, options: dict[str, str]) -> None:
    files.write_lines(file, (f"{key}:{value}" for key, value in options.items()))


def parse_option_lines(lines: Iterable[str]) -> dict[str, str]:
    options = {}
    for line in lines:
        key, separator, value = line.partition(":")
        if not separator or not key:
            raise ToolError(f"--option expects key:value, got {line!r}")
        options[key] = value
    return options


def add_option_argument(parser: argparse.ArgumentParser, example: str = "useVbo:false") -> None:
    parser.add_argument(
        "--option",
        action="append",
        default=[],
        metavar="KEY:VALUE",
        help=f"extra options.txt entry, repeatable (e.g. --option {example})",
    )


def set_top_level_toml_key(file: Path, key: str, value: str) -> None:
    kept = [line for line in files.read_lines(file) if line.split("=")[0].strip() != key]
    files.write_lines(file, [f"{key} = {value}", *kept])


def reset_mod_state(run_dir: Path, mod_id: str, config: Path | None = None, extra_files: Iterable[str] = ()) -> None:
    target = mod_config(run_dir, mod_id)
    target.unlink(missing_ok=True)
    for name in extra_files:
        (target.parent / name).unlink(missing_ok=True)
    if config:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(config, target)


def delete_test_world(run_dir: Path, world_name: str) -> None:
    if world_name:
        shutil.rmtree(run_dir / "saves" / world_name, ignore_errors=True)
