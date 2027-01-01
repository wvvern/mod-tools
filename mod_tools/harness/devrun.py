import shutil
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from mod_tools.config import HarnessConfig
from mod_tools.harness import protocol, rundir, verdict
from mod_tools.harness.verdict import Expectations
from mod_tools.project import Project, Target

FIRST_BACKEND_CHOICE = "26.2"


class FabricLoader(StrEnum):
    FABRIC = "fabric"
    QUILT = "quilt"
    QUILT_DEV = "quilt-dev"

    @property
    def on_quilt(self) -> bool:
        return self is not FabricLoader.FABRIC

    @property
    def release_jar(self) -> bool:
        return self is FabricLoader.QUILT


@dataclass(frozen=True)
class RunOptions:
    suite: Path
    extra_suites: tuple[Path, ...] = ()
    out: Path = Path("build/screenshots")
    timeout: int = 600
    config: Path | None = None
    game_options: tuple[tuple[str, str], ...] = ()
    gui_scale: int = 0
    backend: str = ""
    vulkan_validation: bool = False
    fabric_loader: FabricLoader = FabricLoader.FABRIC
    folder_per_suite: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    def forced_backend(self, target: Target) -> str:
        return self.backend if not target.legacy and target.at_least(FIRST_BACKEND_CHOICE) else ""

    def all_suites(self) -> list[Path]:
        return [*self.extra_suites, self.suite]

    def run_dir(self, target: Target) -> Path:
        return target.project_dir / "runs" / self.suite.stem if self.folder_per_suite else target.run_dir

    def harness_name(self, target: Target) -> str:
        return f"{target.name}-{self.suite.stem}" if self.folder_per_suite else target.name

    def out_dir(self, proj: Project, target: Target) -> Path:
        out = proj.root / self.out
        return (out / self.suite.stem if self.folder_per_suite else out) / target.name

    def label(self, target: Target) -> str:
        return f"{target.name} {self.suite.stem}"


def loader_config(target: Target, options: RunOptions, harness_config: HarnessConfig) -> dict[str, tuple[str, str]]:
    if target.legacy or target.loader == "fabric":
        return {}
    config = {"fml.toml": ("earlyWindowControl", "false")}
    if target.loader == "neoforge":
        disable_b3d = harness_config.disable_b3d_validation is not None and harness_config.disable_b3d_validation(target, options)
        config["neoforge-client.toml"] = ("enableB3DValidationLayer", "false" if disable_b3d else "true")
    return config


def replace_release_jar(proj: Project, target: Target, mods: Path, loader: FabricLoader) -> None:
    for jar in mods.glob(proj.jar_glob):
        jar.unlink()
    if loader.release_jar:
        mods.mkdir(parents=True, exist_ok=True)
        shutil.copy2(target.jar(proj.mod_version(), harness=True), mods)


def prepare_run_dir(proj: Project, target: Target, options: RunOptions, harness_config: HarnessConfig) -> None:
    run_dir = options.run_dir(target)
    base_options = rundir.quiet_options(harness_config.mute_master_volume, harness_config.extra_quiet_options)
    game_options = base_options | {"guiScale": str(options.gui_scale)} | dict(options.game_options)
    rundir.write_options(run_dir / "options.txt", game_options)
    replace_release_jar(proj, target, run_dir / "mods", options.fabric_loader)
    for file, (key, value) in loader_config(target, options, harness_config).items():
        rundir.set_top_level_toml_key(run_dir / "config" / file, key, value)
    rundir.reset_mod_state(run_dir, proj.mod_id, options.config, harness_config.extra_state_files)
    rundir.delete_test_world(run_dir, harness_config.test_world)
    if harness_config.prepare_run_dir_hook is not None:
        harness_config.prepare_run_dir_hook(target, options, run_dir, proj)


def gradle_properties(target: Target, harness: Path, options: RunOptions, harness_config: HarnessConfig) -> dict[str, str | bool]:
    props: dict[str, str | bool] = {
        "harness": str(harness),
        "backend": options.forced_backend(target),
        "vulkanValidation": options.vulkan_validation,
        "quilt": options.fabric_loader.on_quilt,
        "quiltJar": options.fabric_loader.release_jar,
        "harness_window": protocol.WINDOW_PROPERTY,
    }
    if harness_config.extra_gradle_properties is not None:
        props.update(harness_config.extra_gradle_properties(target, options))
    return props


def expectations(target: Target, options: RunOptions, commands: Iterable[str], harness_config: HarnessConfig) -> Expectations:
    if harness_config.required_hooks_fn is not None:
        hooks = harness_config.required_hooks_fn(target, options, commands)
    else:
        hooks = verdict.required_hooks(target, commands, harness_config.required_hooks)
    extra = harness_config.extra_expectations(target, options, commands) if harness_config.extra_expectations else {}
    return Expectations(
        hooks=hooks,
        backend=options.forced_backend(target),
        quilt_loader=options.fabric_loader.on_quilt,
        release_jar=options.fabric_loader.release_jar,
        extra=extra,
    )
