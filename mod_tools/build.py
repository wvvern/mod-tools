import argparse
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from mod_tools import gradle
from mod_tools.config import ModConfig
from mod_tools.project import Node, Project, Target
from mod_tools.report import ToolError, say

JOBS = 8
LIBS = Path("build/libs")
HARNESS_LIBS = Path("build/harness-libs")
LOGS = Path("build/logs")
HELP = f"""Build release jars for selected targets and collect them into one directory.

Up to {JOBS} nodes build concurrently (logging to build/logs/<node>.log when building
multiple nodes). Jars are copied only after every build succeeds. Arguments after "--"
are forwarded to Gradle.

    python -m tools build                                    all targets -> build/libs
    python -m tools build fabric-26.4 neoforge-26.4
    python -m tools build fabric-1.20.1 --harness            harness jar -> build/harness-libs
    python -m tools build forge-1.8.9 --mod-version 1.2.0 --out dist -- --offline
"""


def wait_for_harness(root: Path) -> None:
    try:
        from mod_tools.harness import processes
    except ImportError:
        return
    processes.wait_for_tool(root, "harness")


def build_node(
    node: Node,
    wanted: list[Target],
    mod_version: str | None,
    harness: bool,
    gradle_arguments: list[str],
    log: Path | None,
) -> str | None:
    say(node.name, ", ".join(target.loader for target in wanted))
    flags = []
    if harness:
        flags += [*gradle.harness_cache(node.build_dir), "-PharnessJar"]
    if mod_version:
        flags.append(f"-Pmod_version={mod_version}")
    try:
        gradle.run(node.build_dir, *flags, *gradle_arguments, *(target.release_task for target in wanted), log=log)
    except ToolError as error:
        say(node.name, "FAIL")
        return str(error)
    say(node.name, "done")
    return None


def build(
    proj: Project,
    targets: set[Target],
    mod_version: str | None,
    out: Path,
    harness: bool,
    gradle_arguments: list[str],
) -> None:
    wait_for_harness(proj.root)
    jar_version = mod_version or proj.mod_version()
    work = [(node, wanted) for node in proj.nodes if (wanted := [t for t in node.targets if t in targets])]

    def run(node: Node, wanted: list[Target]) -> str | None:
        log = proj.root / LOGS / f"{node.name}.log" if len(work) > 1 else None
        return build_node(node, wanted, mod_version, harness, gradle_arguments, log)

    with ThreadPoolExecutor(max_workers=JOBS) as pool:
        failures = [reason for reason in pool.map(lambda item: run(*item), work) if reason]
    if failures:
        raise ToolError("\n".join(failures))
    out.mkdir(parents=True, exist_ok=True)
    for _, wanted in work:
        for target in wanted:
            for stale in out.glob(target.jar_name("*")):
                stale.unlink()
            shutil.copy2(target.jar(jar_version, harness=harness), out)
    for jar in sorted(out.glob(proj.jar_glob)):
        print(jar.name)


def main(arguments: list[str], proj: Project, _config: ModConfig) -> int:
    cut = arguments.index("--") if "--" in arguments else len(arguments)
    own, gradle_arguments = arguments[:cut], arguments[cut + 1 :]
    parser = argparse.ArgumentParser(prog="python -m tools build", description=HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("targets", nargs="*", metavar="TARGET", help="targets to build (e.g. fabric-26.4); defaults to all")
    parser.add_argument("--mod-version", help="override mod_version from modern/gradle.properties")
    parser.add_argument("--harness", action="store_true", help="include test harness classes (-PharnessJar -> build/harness-libs)")
    parser.add_argument("--out", type=Path, help="output directory relative to repo root")
    options = parser.parse_args(own)
    targets = {proj.find_target(name) for name in options.targets} or set(proj.targets)
    out = options.out or (HARNESS_LIBS if options.harness else LIBS)
    build(proj, targets, options.mod_version, proj.root / out, options.harness, gradle_arguments)
    return 0
