import argparse
import shutil
import sys
from importlib import resources
from pathlib import Path

from mod_tools import build, ci_matrix, jar_check, lint, release_notes
from mod_tools.config import CommandHandler, ModConfig
from mod_tools.project import Project
from mod_tools.report import ToolError


def data_path(name: str) -> Path:
    return Path(str(resources.files("mod_tools.data").joinpath(name)))


def ci_init_gradle(arguments: list[str], _proj: Project, _config: ModConfig) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools ci-init-gradle", description="Install Gradle Maven Central mirror init script.")
    parser.add_argument("--dest", type=Path, default=Path.home() / ".gradle" / "init.d" / "maven-central-mirror.gradle")
    dest = parser.parse_args(arguments).dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(data_path("maven-central-mirror.gradle"), dest)
    return 0


def ruff_config(arguments: list[str], _proj: Project, _config: ModConfig) -> int:
    argparse.ArgumentParser(prog="python -m tools ruff-config", description="Print path to shared ruff.toml.").parse_args(arguments)
    print(data_path("ruff.toml"))
    return 0


def harness_command(arguments: list[str], proj: Project, config: ModConfig) -> int:
    from mod_tools.harness import run

    return run.main(arguments, proj, config)


def commands_of(config: ModConfig) -> dict[str, CommandHandler]:
    commands: dict[str, CommandHandler] = {
        "build": build.main,
        "lint": lint.main,
        "check-jar": jar_check.main,
        "release-notes": release_notes.main,
        "ci-matrix": ci_matrix.main,
        "backfill-matrix": ci_matrix.backfill_main,
        "ci-init-gradle": ci_init_gradle,
        "ruff-config": ruff_config,
    }
    if config.harness is not None:
        commands["harness"] = harness_command
    commands.update(config.extra_commands)
    return commands


def main(arguments: list[str], config: ModConfig) -> int:
    proj = Project(config.root)
    commands = commands_of(config)
    parser = argparse.ArgumentParser(prog="python -m tools", description=f"Build, check, and test tools for {proj.mod_name}.")
    parser.add_argument("command", choices=sorted(commands))
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    parsed = parser.parse_args(arguments)
    try:
        return commands[parsed.command](parsed.arguments, proj, config)
    except ToolError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except BrokenPipeError:
        return 0
