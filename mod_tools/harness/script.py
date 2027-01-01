import re
from collections.abc import Iterable
from pathlib import Path

from mod_tools.config import HarnessConfig, Rewrite, Rule
from mod_tools.harness import protocol
from mod_tools.project import Target
from mod_tools.report import ToolError

TARGET_PREFIX = re.compile(r"^(?:(modern|legacy|fabric|forge|neoforge)|(>=|<)(\d+(?:\.\d+)+)):\s*")
SCENE = "scene"
OLD_GROUND_OFFSET = 64
HEIGHT_WORDS = {"crack": (2,), "fill": (3, 6), "setblock": (3,), "tp": (4,), "summon": (4,), "particle": (4,)}
CUSTOM_NAME_STR = re.compile(r'\bCustomName:("(?:[^"\\]|\\.)*")')
PLAYSOUND = re.compile(r"^run execute at @p run playsound (\S+) (\S+) @p$")

SOUNDS_OF_1_12 = {
    "music_disc.": "record.",
    "entity.lightning_bolt.": "entity.lightning.",
    "block.note_block.": "block.note.",
    "block.wool.": "block.cloth.",
}
SOUNDS_OF_1_8 = {
    "music_disc.": "records.",
    "entity.lightning_bolt.": "ambient.weather.",
    "block.note_block.": "note.",
    "block.wool.step": "step.cloth",
    "block.stone.step": "step.stone",
}


def suite_file(suites_dir: Path, name_or_path: str) -> Path:
    given = Path(name_or_path)
    if given.name != name_or_path:
        if given.suffix == ".txt" and given.is_file():
            return given.resolve()
        raise ToolError(f"no suite file {name_or_path}")
    file = suites_dir / f"{name_or_path.removesuffix('.txt')}.txt"
    if not file.is_file():
        available = " ".join(sorted(suite.stem for suite in suites_dir.glob("*.txt")))
        raise ToolError(f"no suite {name_or_path}; the suites are: {available}")
    return file


def scene_file(suites_dir: Path, target: Target) -> Path:
    return suites_dir / ("scene-legacy.txt" if target.legacy else "scene-modern.txt")


def for_target(line: str, target: Target) -> str | None:
    while prefix := TARGET_PREFIX.match(line):
        build_or_loader, comparison, minecraft = prefix.groups()
        if minecraft:
            runs = target.at_least(minecraft) == (comparison == ">=")
        else:
            runs = build_or_loader in (target.loader, "legacy" if target.legacy else "modern")
        if not runs:
            return None
        line = line[prefix.end() :]
    return line


def entity_id(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def entity_ids_of_1_12(line: str) -> str | None:
    if line.startswith("run achievement "):
        return None
    line = re.sub(r"\b(type=!?)([A-Z]\w*)", lambda match: match.group(1) + entity_id(match.group(2)), line)
    return re.sub(r"^(run summon )([A-Z]\w*)", lambda match: f"{match.group(1)}minecraft:{entity_id(match.group(2))}", line)


def move_scene_up(line: str) -> str:
    words = line.split(" ")
    if len(words) < 5:
        return line
    verb = words[1] if words[0] == "run" else words[0]
    for index in HEIGHT_WORDS.get(verb, ()):
        try:
            height = float(words[index])
        except (IndexError, ValueError):
            continue
        if -OLD_GROUND_OFFSET <= height < 0:
            words[index] = f"{height + OLD_GROUND_OFFSET:g}"
    return " ".join(words)


def tp_from_player(line: str) -> str:
    return re.sub(r"^run tp @p ~ ~ ~ ", "run execute as @p at @p run tp @p ~ ~ ~ ", line)


def single_quoted(text: str) -> str:
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def custom_name_as_json(line: str) -> str:
    if not line.startswith("run "):
        return line
    return CUSTOM_NAME_STR.sub(lambda match: f"CustomName:{single_quoted(match.group(1))}", line)


def with_names(line: str, names: dict[str, str]) -> str:
    for name, old_name in names.items():
        line = line.replace(name, old_name)
    return line


def playsound_of_1_12(line: str) -> str:
    return with_names(PLAYSOUND.sub(r"run playsound \1 \2 @p", line), SOUNDS_OF_1_12)


def playsound_of_1_8(line: str) -> str:
    return with_names(PLAYSOUND.sub(r"run playsound \1 @p", line), SOUNDS_OF_1_8)


def rewritten(line: str | None, rewrites: Iterable[Rewrite]) -> str | None:
    for rewrite in rewrites:
        if line is None:
            break
        line = rewrite(line)
    return line


def expand_scene_macros(lines: Iterable[str], suites_dir: Path, target: Target) -> list[str]:
    expanded = []
    for line in lines:
        if (for_target(line, target) or "").strip() == SCENE:
            expanded += scene_file(suites_dir, target).read_text(encoding="utf-8").splitlines()
        else:
            expanded.append(line)
    return expanded


def compose(lines: Iterable[str], target: Target, rules: Iterable[Rule] = ()) -> list[str]:
    active = [rule.rewrite for rule in rules if rule.applies(target)]
    commands = []
    for line in lines:
        command = rewritten(for_target(line, target), active)
        if command is None:
            continue
        if command.strip() == protocol.QUIT:
            commands.append(protocol.HOOKS)
        commands.append(command)
    return commands


def check_target(suite: Path, target: Target, harness_config: HarnessConfig) -> None:
    fits = harness_config.target_checks.get(suite.stem)
    if fits and not fits(target):
        raise ToolError(f"the suite {suite.stem} is not for {target.name}")


def commands_of(suites: Iterable[Path], target: Target, suites_dir: Path, harness_config: HarnessConfig) -> list[str]:
    lines: list[str] = []
    if harness_config.auto_scene:
        lines += scene_file(suites_dir, target).read_text(encoding="utf-8").splitlines()
    for suite in suites:
        lines += suite.read_text(encoding="utf-8").splitlines()
    if harness_config.inline_scene_macro:
        lines = expand_scene_macros(lines, suites_dir, target)
    return compose(lines, target, harness_config.rules)


def wait_ticks(commands: Iterable[str]) -> int:
    return sum(int(word[1]) for word in (command.split() for command in commands) if len(word) == 2 and word[0] == "wait" and word[1].isdigit())
