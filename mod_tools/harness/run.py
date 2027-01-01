import argparse
import dataclasses
import shutil
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

from mod_tools import cli, gradle
from mod_tools.config import HarnessConfig, ModConfig
from mod_tools.harness import devrun, files, launch_spec, rundir, script, session, verdict
from mod_tools.harness.devrun import FabricLoader, RunOptions
from mod_tools.harness.launch import Launch
from mod_tools.harness.session import System
from mod_tools.project import Project, Target
from mod_tools.report import ToolError, say

ALL = "all"
GAME_BYTES = 4 * 1024**3
THREADS_PER_GAME = 1.0
PREPARES = 2
GRADLE_BYTES = 6 * 1024**3
HELP = """Run harness test suites on target dev clients using isolated headless displays.

Screenshots and result.txt go to <out>/<target>/ (or <out>/<suite>/<target>/ when
multiple suites are specified). Exits 1 if any target fails.
"""


def run_target(
    proj: Project,
    config: ModConfig,
    harness_config: HarnessConfig,
    root: Path,
    target: Target,
    options: RunOptions,
    system: System,
    specs: Path,
    processors: int,
) -> bool:
    def launch_of(harness: Path) -> Launch:
        devrun.prepare_run_dir(proj, target, options, harness_config)
        spec = launch_spec.read(launch_spec.spec_file(specs, target))
        return launch_spec.launch(spec, target, proj.mod_id, harness, options.run_dir(target), processors)

    suites_dir = config.suites_path()
    label = options.label(target)
    out = options.out_dir(proj, target)
    suites = options.all_suites()
    commands = script.commands_of(suites, target, suites_dir, harness_config)
    finished = session.run(root, label, options.harness_name(target), commands, launch_of, out, options.timeout, system)
    evidence = session.read_evidence(finished.harness, finished.launch.log, options.run_dir(target), proj.mod_id, finished.hung)
    expected = devrun.expectations(target, options, commands, harness_config)
    failures = verdict.judge(evidence, expected, proj, config, harness_config)
    result = "FAIL" if failures else "PASS"
    suite_names = ", ".join(suite.name for suite in suites)
    summary = [result, f"target: {target.name}", f"commands: {suite_names}", f"screenshots: {len(finished.images)}"]
    files.write_lines(out / "result.txt", summary + failures)
    if failures and finished.launch.log.is_file():
        shutil.copy2(finished.launch.log, out)
    for line in [*failures, result]:
        say(label, line)
    return not failures


def run_job(
    proj: Project,
    config: ModConfig,
    harness_config: HarnessConfig,
    root: Path,
    target: Target,
    options: RunOptions,
    system: System,
    specs: Path,
    processors: int,
) -> bool:
    try:
        return run_target(proj, config, harness_config, root, target, options, system, specs, processors)
    except ToolError as error:
        say(options.label(target), f"FAIL: {error}")
        return False


def prepare(root: Path, node: list[Target], options: RunOptions, harness_config: HarnessConfig) -> Path | None:
    first = node[0]
    name = f"{first.build_dir.name}-{first.node}"
    specs = root / "launch" / name
    shutil.rmtree(specs, ignore_errors=True)
    properties = {
        **devrun.gradle_properties(first, root / "prepare", options, harness_config),
        "harnessLaunch": str(specs),
        "harnessLaunchScript": str(cli.data_path("launch-spec.gradle")),
    }
    log = root / f"{name}-prepare.log"
    try:
        gradle.run(
            first.build_dir,
            *gradle.harness_cache(first.build_dir),
            *gradle.property_flags(properties),
            *(target.run_task for target in node),
            log=log,
        )
    except ToolError as error:
        say(f"{first.node} prepare", f"FAIL: {error}")
        return None
    return specs


def nodes_of(targets: list[Target]) -> list[list[Target]]:
    nodes: dict[tuple[bool, str], list[Target]] = {}
    for target in targets:
        nodes.setdefault((target.legacy, target.node), []).append(target)
    return list(nodes.values())


def longest_first(
    jobs: list[tuple[Target, RunOptions]],
    suites_dir: Path,
    harness_config: HarnessConfig,
) -> list[tuple[Target, RunOptions]]:
    return sorted(
        jobs,
        key=lambda job: script.wait_ticks(script.commands_of(job[1].all_suites(), job[0], suites_dir, harness_config)),
        reverse=True,
    )


def game_slots(jobs: int, free_bytes: int, threads: int) -> int:
    return max(1, min(jobs, (free_bytes - PREPARES * GRADLE_BYTES) // GAME_BYTES, int(threads / THREADS_PER_GAME)))


def build_parser(harness_config: HarnessConfig) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m tools harness", description=HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("targets", nargs="+", metavar="TARGET", help=f'targets (e.g. fabric-26.4), or "{ALL}"')
    parser.add_argument("--suite", nargs="+", default=[harness_config.default_suite], help="suites to run (default: %(default)s)")
    parser.add_argument("--extra", nargs="+", default=[], metavar="SUITE", help="extra suites prepended before each suite")
    parser.add_argument("--out", type=Path, default=RunOptions.out, help="output directory relative to repo root (default: %(default)s)")
    parser.add_argument("--timeout", type=int, default=RunOptions.timeout, metavar="SECONDS")
    parser.add_argument("--jobs", type=int, default=0, help="max concurrent games (default: auto-sized from RAM and CPUs)")
    parser.add_argument("--config", type=Path, help="custom config.json to seed instead of defaults")
    rundir.add_option_argument(parser, "useVbo:false")
    parser.add_argument("--gui-scale", type=int, default=RunOptions.gui_scale, help="0 is auto")
    parser.add_argument("--backend", choices=("opengl", "vulkan"), default="", help="graphics backend for 26.2+")
    parser.add_argument("--vulkan-validation", action="store_true", help="enable Vulkan validation layers")
    parser.add_argument(
        "--loader",
        choices=[loader.value for loader in FabricLoader],
        default=FabricLoader.FABRIC.value,
        help="fabric target loader: quilt runs the harness jar on Quilt Loader; quilt-dev runs dev classes",
    )
    if harness_config.extra_cli_args is not None:
        harness_config.extra_cli_args(parser)
    return parser


def parse(arguments: list[str], proj: Project, config: ModConfig, harness_config: HarnessConfig) -> tuple[list[Target], list[RunOptions], int]:
    parsed = build_parser(harness_config).parse_args(arguments)
    suites_dir = config.suites_path()
    suite_paths = [script.suite_file(suites_dir, name) for name in parsed.suite]
    extra_paths = tuple(script.suite_file(suites_dir, name) for name in parsed.extra)
    targets = list(proj.targets) if parsed.targets == [ALL] else [proj.find_target(name) for name in parsed.targets]
    game_options = tuple(rundir.parse_option_lines(parsed.option).items())
    extra_values = harness_config.parse_extra_options(parsed) if harness_config.parse_extra_options else {}
    base = RunOptions(
        suite=suite_paths[0],
        extra_suites=extra_paths,
        out=parsed.out,
        timeout=parsed.timeout,
        config=parsed.config.resolve() if parsed.config else None,
        game_options=game_options,
        gui_scale=parsed.gui_scale,
        backend=parsed.backend,
        vulkan_validation=parsed.vulkan_validation,
        fabric_loader=FabricLoader(parsed.loader),
        folder_per_suite=len(suite_paths) > 1,
        extra=extra_values,
    )
    if base.fabric_loader.on_quilt and any(target.loader != "fabric" for target in targets):
        raise ToolError(f"--loader {base.fabric_loader} runs only fabric targets")
    for suite in suite_paths:
        for target in targets:
            script.check_target(suite, target, harness_config)
    if harness_config.validate_options is not None:
        harness_config.validate_options(targets, base, parsed.suite)
    jobs = parsed.jobs or len(targets) * len(suite_paths)
    runs = [dataclasses.replace(base, suite=suite) for suite in suite_paths]
    return targets, runs, jobs


def main(arguments: list[str], proj: Project, config: ModConfig) -> int:
    assert config.harness is not None
    harness_config = config.harness

    import psutil

    from mod_tools.harness import linux, processes

    targets, runs, jobs = parse(arguments, proj, config, harness_config)
    root = session.harness_root(proj.root, proj.mod_id)
    system = linux.Linux(root, isolate_audio=harness_config.isolate_audio)
    processes.wait_for_tool(proj.root, "build")
    threads = psutil.cpu_count() or 1
    slots = game_slots(jobs, psutil.virtual_memory().available, threads)
    processors = max(2, threads // slots)
    say("harness", f"{slots} games at the same time, {processors} processors each")
    suites_dir = config.suites_path()
    failed: list[str] = []
    passed: list[tuple[Target, Future[bool]]] = []
    with ThreadPoolExecutor(max_workers=slots) as games, ThreadPoolExecutor(max_workers=PREPARES) as prepares:

        def start(node: list[Target]) -> None:
            specs = prepare(root, node, runs[0], harness_config)
            if specs is None:
                failed.extend(target.name for target in node)
                return
            for target, options in longest_first([(target, options) for options in runs for target in node], suites_dir, harness_config):
                passed.append((target, games.submit(run_job, proj, config, harness_config, root, target, options, system, specs, processors)))

        for done in [prepares.submit(start, node) for node in nodes_of(targets)]:
            done.result()
        failed += [target.name for target, future in passed if not future.result()]
    failed = list(dict.fromkeys(failed))
    if failed:
        print(f"FAIL: {', '.join(failed)}")
    return 1 if failed else 0
