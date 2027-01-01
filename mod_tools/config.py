import argparse
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mod_tools.project import Project, Target

LintCheck = Callable[[Any, Project, "ModConfig"], Iterable[Any]]
JarCheck = Callable[[Any], Iterable[str]]
CommandHandler = Callable[[list[str], Project, "ModConfig"], int]
Rewrite = Callable[[str], str | None]


@dataclass(frozen=True)
class Rule:
    applies: Callable[[Target], bool]
    rewrite: Rewrite


@dataclass(frozen=True)
class RequiredHook:
    counter: str
    targets: Callable[[Target], bool]
    in_runs_with: tuple[str, ...] = ()
    and_with: tuple[str, ...] = ()


@dataclass(frozen=True)
class ResultCheck:
    verb: str
    pattern: re.Pattern[str]
    description: str


@dataclass(frozen=True)
class HarnessConfig:
    default_suite: str = "shots"
    suites_dir: Path | None = None
    test_world: str = ""
    isolate_audio: bool = False
    mute_master_volume: bool = True
    extra_quiet_options: dict[str, str] = field(default_factory=dict)
    extra_state_files: tuple[str, ...] = ()
    required_hooks: tuple[RequiredHook, ...] = ()
    required_hooks_fn: Callable[[Target, Any, Iterable[str]], tuple[str, ...]] | None = None
    rules: tuple[Rule, ...] = ()
    auto_scene: bool = False
    inline_scene_macro: bool = False
    target_checks: dict[str, Callable[[Target], bool]] = field(default_factory=dict)
    result_checks: tuple[ResultCheck, ...] = ()
    check_failed_compares: bool = False
    frame_compare_verbs: tuple[str, ...] = ()
    check_gl_errors: bool = True
    extra_cli_args: Callable[[argparse.ArgumentParser], None] | None = None
    parse_extra_options: Callable[[argparse.Namespace], dict[str, Any]] | None = None
    validate_options: Callable[[list[Target], Any, list[str]], None] | None = None
    prepare_run_dir_hook: Callable[[Target, Any, Path, Project], None] | None = None
    extra_gradle_properties: Callable[[Target, Any], dict[str, str | bool]] | None = None
    disable_b3d_validation: Callable[[Target, Any], bool] | None = None
    extra_verdicts: Callable[[Any, Any, Project], Iterable[str]] | None = None
    extra_expectations: Callable[[Target, Any, Iterable[str]], dict[str, Any]] | None = None


@dataclass(frozen=True)
class ModConfig:
    root: Path
    mixin_prefix: str = ""
    package_root: str = "dev"
    uses_settings_ui: bool = True
    legacy_uses_mixin: bool = True
    check_versions_table: bool = True
    require_root_icon: bool = True
    extra_generated_entries: tuple[str, ...] = ()
    extra_lint_checks: tuple[LintCheck, ...] = ()
    extra_jar_checks: tuple[JarCheck, ...] = ()
    extra_commands: dict[str, CommandHandler] = field(default_factory=dict)
    harness: HarnessConfig | None = None

    def resolved_mixin_prefix(self, proj: Project) -> str:
        return self.mixin_prefix or proj.mod_id

    def suites_path(self) -> Path:
        if self.harness and self.harness.suites_dir is not None:
            return self.harness.suites_dir
        return self.root / "tools" / "harness" / "suites"
