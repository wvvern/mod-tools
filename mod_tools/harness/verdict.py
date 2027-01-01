import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from mod_tools.config import HarnessConfig, ModConfig, RequiredHook
from mod_tools.harness import protocol
from mod_tools.project import Project, Target

DEATH = re.compile(r"\[CHAT\] ((?:Player\d+|Dev) (?!has (?:made|just earned|reached|completed) ).*)")
GL_ERROR = re.compile(r"GL_(?:INVALID|STACK|OUT)_\w+ error.*|\b128[0-6]: (?:Invalid|Stack|Out).*")
REJECTED_COMMAND = re.compile(r"^.*<--\[HERE\]\s*$", re.MULTILINE)
REJECTED_LEGACY_COMMAND = re.compile(
    r"\[CHAT\] (Unknown command\. Try /help for a list of commands|Usage: /.*|Invalid command syntax|'.*' is not (?:a valid \w+|true or false))"
)


@dataclass(frozen=True)
class Evidence:
    harness_log: list[str]
    game_log: str
    taken_commands: list[str]
    image_sizes: dict[str, tuple[int, int] | None]
    has_config: bool
    hung: bool = False


@dataclass(frozen=True)
class Expectations:
    hooks: tuple[str, ...]
    backend: str = ""
    quilt_loader: bool = False
    release_jar: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


def hook_applies(hook: RequiredHook, run: set[str]) -> bool:
    has_in = not hook.in_runs_with or bool(run.intersection(hook.in_runs_with))
    has_and = not hook.and_with or bool(run.intersection(hook.and_with))
    return has_in and has_and


def required_hooks(target: Target, commands: Iterable[str], hooks: Iterable[RequiredHook]) -> tuple[str, ...]:
    run = {text for command in commands for text in (command, protocol.verb(command))}
    return tuple(hook.counter for hook in hooks if hook.targets(target) and hook_applies(hook, run))


def size_text(size: tuple[int, int] | None) -> str:
    return f"{size[0]} x {size[1]}" if size else "not a PNG"


def unfinished_run_failures(evidence: Evidence, mod_id: str) -> list[str]:
    failures = []
    if not evidence.has_config:
        failures.append(f"missing config/{mod_id}/config.json in run dir")
    if not protocol.ran_quit(evidence.harness_log):
        failures.append("game did not reach quit")
    if evidence.hung:
        failures.append("game did not exit after quit")
    return failures


def game_log_failures(game: str, expected: Expectations, proj: Project, config: ModConfig, harness_config: HarnessConfig) -> list[str]:
    failures = []
    if harness_config.check_gl_errors:
        failures += [f"GL error: {error}" for error in dict.fromkeys(GL_ERROR.findall(game))]
    if expected.backend and not re.search(rf"(?i)Using graphics backend {expected.backend}\b", game):
        failures.append(f"game log missing 'Using graphics backend {expected.backend}'")
    if expected.quilt_loader and not re.search(r"with Quilt Loader \d", game):
        failures.append("game log missing Quilt Loader version line")
    if expected.release_jar and not re.search(rf"<mods>[\\/]{re.escape(proj.archive)}-fabric-\S+\.jar", game):
        failures.append(f"game log mod table missing {proj.mod_name} release jar")
    if f"{proj.mod_name} ready" not in game:
        failures.append(f"game log missing '{proj.mod_name} ready'")
    if config.uses_settings_ui and "Blur backdrop unavailable" in game:
        failures.append("settings UI blur backdrop fell back to opaque")
    rejected = REJECTED_COMMAND.findall(game) + REJECTED_LEGACY_COMMAND.findall(game)
    failures += [f"rejected command: {line.strip()}" for line in rejected]
    failures += [f"player died: {message}" for message in dict.fromkeys(DEATH.findall(game))]
    return failures


def hook_failures(log: list[str], hooks: tuple[str, ...]) -> list[str]:
    if not hooks:
        return []
    lines = protocol.hook_lines(log)
    if not lines:
        return ["harness log missing hooks line"]
    return [f"hook {hook} did not run: {line}" for line in lines for hook in hooks if not protocol.hook_ran(line, hook)]


def image_failures(evidence: Evidence) -> list[str]:
    failures = []
    for command in evidence.taken_commands:
        images, complete = protocol.images_of(command, evidence.image_sizes)
        if not complete:
            missing = "no image" if protocol.verb(command) == protocol.SCREENSHOT else "not all images"
            failures.append(f"{missing} for: {command}")
        for image in images:
            size = evidence.image_sizes[image]
            if size != protocol.WINDOW_SIZE:
                failures.append(f"{image} is {size_text(size)}, expected {size_text(protocol.WINDOW_SIZE)}")
    return failures


def result_failures(evidence: Evidence, harness_config: HarnessConfig) -> list[str]:
    verbs = [protocol.verb(command) for command in evidence.taken_commands]
    failures = []
    for check in harness_config.result_checks:
        ran = verbs.count(check.verb)
        logged = sum(check.pattern.search(line) is not None for line in evidence.harness_log)
        if logged < ran:
            failures.append(f"{ran} {check.verb} commands gave only {logged} {check.description}")
    for compare in harness_config.frame_compare_verbs:
        ran = verbs.count(compare)
        logged = protocol.frame_compare_results(evidence.harness_log, compare)
        if logged < ran:
            failures.append(f"{ran} {compare} commands gave only {logged} results")
    return failures


def judge(evidence: Evidence, expected: Expectations, proj: Project, config: ModConfig, harness_config: HarnessConfig) -> list[str]:
    log = evidence.harness_log
    failures = unfinished_run_failures(evidence, proj.mod_id)
    failures += game_log_failures(evidence.game_log, expected, proj, config, harness_config)
    failures += [f"harness error: {line}" for line in protocol.errors(log)]
    if harness_config.check_failed_compares:
        failures += [f"harness compare: {line}" for line in protocol.failed_compares(log)]
    failures += hook_failures(log, expected.hooks)
    failures += image_failures(evidence)
    failures += result_failures(evidence, harness_config)
    if harness_config.extra_verdicts is not None:
        failures += list(harness_config.extra_verdicts(evidence, expected, proj))
    return failures
