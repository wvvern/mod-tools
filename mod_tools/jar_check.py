import argparse
import json
import re
import tomllib
import zipfile
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from fnmatch import fnmatchcase
from functools import cached_property
from pathlib import Path, PurePosixPath
from typing import IO, Any

from mod_tools.config import ModConfig
from mod_tools.project import Project, Target
from mod_tools.report import Problem, ToolError

CLASS_VERSION_OF_JAVA_0 = 44
JAVA_8_CLASS_VERSION = 52
FORGE_METADATA = "META-INF/mods.toml"
NEOFORGE_METADATA = "META-INF/neoforge.mods.toml"
CLASS_SUFFIX = re.compile(r"(\$.*)?\.class$")
SETTINGS_UI_LICENSE = "META-INF/licenses/settings-ui-LICENSE.txt"
SETTINGS_UI_LANG = "assets/settingsui/lang/en_us.json"


class Jar:
    def __init__(self, file: Path | IO[bytes]):
        self.zip = zipfile.ZipFile(file)
        self.names = frozenset(self.zip.namelist())

    def __enter__(self) -> "Jar":
        return self

    def __exit__(self, *_: object) -> None:
        self.zip.close()

    @cached_property
    def files(self) -> list[str]:
        return sorted(name for name in self.names if not name.endswith("/"))

    def text(self, name: str) -> str:
        return self.zip.read(name).decode("utf-8")

    def json(self, name: str) -> Any:
        return json.loads(self.text(name))

    def children(self, folder: str) -> set[str]:
        return {name[len(folder) :].split("/")[0] for name in self.names if name.startswith(folder) and name != folder}

    @cached_property
    def manifest(self) -> dict[str, str]:
        unfolded = self.text("META-INF/MANIFEST.MF").replace("\r\n", "\n").replace("\n ", "")
        return {key: value.strip() for key, _, value in (line.partition(":") for line in unfolded.splitlines()) if value}


@dataclass(frozen=True)
class Subject:
    jar: Jar
    target: Target
    node_properties: dict[str, str]
    build: dict[str, str]
    sources: frozenset[str]
    mod_id: str
    package_root: str = "dev"
    uses_settings_ui: bool = True
    legacy_uses_mixin: bool = True
    require_root_icon: bool = True
    extra_generated_entries: tuple[str, ...] = ()

    @property
    def mixin_level(self) -> str:
        return f"JAVA_{self.target.java}"

    @property
    def mixin_config(self) -> str:
        return f"{self.mod_id}.mixins.json"

    @property
    def legacy_mixin_config(self) -> str:
        return f"mixins.{self.mod_id}.json"

    @property
    def legacy_refmap(self) -> str:
        return f"mixins.{self.mod_id}.refmap.json"

    @property
    def settings_ui_prefix(self) -> str:
        return f"{self.package_root}/{self.mod_id}/settingsui/"


def mixin_config(subject: Subject, config: str, package: str) -> Iterator[str]:
    jar = subject.jar
    if config not in jar.names:
        yield f"missing {config}"
        return
    content = jar.json(config)
    classes = {name.removesuffix(".class") for name in jar.children(package) if "$" not in name}
    if sorted(content.get("client", [])) != sorted(classes):
        yield f"{config} client list does not match mixin classes in jar"
    if content.get("compatibilityLevel") != subject.mixin_level:
        yield f"{config} compatibilityLevel is not {subject.mixin_level}"


def modern_mixins(subject: Subject) -> Iterator[str]:
    yield from mixin_config(subject, subject.mixin_config, f"{subject.package_root}/{subject.mod_id}/modern/mixin/")


def legacy_mixins(subject: Subject) -> Iterator[str]:
    if not subject.legacy_uses_mixin:
        return
    yield from mixin_config(subject, subject.legacy_mixin_config, f"{subject.package_root}/{subject.mod_id}/legacy/mixin/")


def release_sources(proj: Project, target: Target) -> frozenset[str]:
    adapters = (proj.legacy, target.project_dir) if target.legacy else (proj.modern / "common", proj.modern / target.loader)
    core = proj.root / "core/src"
    source_sets = (
        core / "main",
        core / "release",
        *(adapter / sub for adapter in adapters for sub in ("src/main", "src/release")),
    )
    files = {
        "/".join(file.relative_to(folder).parts[1:]) for folder in source_sets if folder.is_dir() for file in folder.rglob("*") if file.is_file()
    }
    harness_file = proj.root / "harness-sources.txt"
    harness = (
        [line for line in harness_file.read_text(encoding="utf-8").splitlines() if line and not line.startswith("#")]
        if harness_file.is_file()
        else []
    )
    return frozenset(file for file in files if not any(fnmatchcase(file, pattern) for pattern in harness))


def is_expected_generated_entry(subject: Subject, name: str) -> bool:
    if name in ("META-INF/MANIFEST.MF", "LICENSE", FORGE_METADATA) or name in subject.extra_generated_entries:
        return True
    if subject.uses_settings_ui and (name.startswith(subject.settings_ui_prefix) or name in (SETTINGS_UI_LANG, SETTINGS_UI_LICENSE)):
        return True
    if subject.target.legacy and subject.legacy_uses_mixin:
        if name in ("META-INF/licenses/Mixin-LICENSE.txt", subject.legacy_refmap):
            return True
        if re.fullmatch(r"META-INF/services/org\.spongepowered\.asm\.service\.\w+|org/spongepowered/(asm|tools/agent)/.+", name):
            return True
    return False


def entries_without_source(subject: Subject) -> Iterator[str]:
    found = [
        name
        for name in subject.jar.files
        if CLASS_SUFFIX.sub(".java", name) not in subject.sources and not is_expected_generated_entry(subject, name)
    ]
    if found:
        yield f"jar has {len(found)} untracked entries (e.g. {found[0]})"


def settings_ui_relocation(subject: Subject) -> Iterator[str]:
    if not subject.uses_settings_ui:
        return
    unrelocated = [name for name in subject.jar.files if name.startswith("dev/settingsui/")]
    if unrelocated:
        yield f"jar has un-relocated settings-ui entries (e.g. {unrelocated[0]})"
    harness = [name for name in subject.jar.files if name.startswith(f"{subject.settings_ui_prefix}harness/")]
    if harness:
        yield f"jar has settings-ui harness entries (e.g. {harness[0]})"
    if f"{subject.settings_ui_prefix}api/Menu.class" not in subject.jar.names:
        yield f"jar is missing relocated settings-ui classes under {subject.settings_ui_prefix}"
    if SETTINGS_UI_LANG not in subject.jar.names:
        yield f"jar is missing {SETTINGS_UI_LANG}"


def names_of_missing_code(subject: Subject) -> Iterator[str]:
    classes = {name.removesuffix(".class") for name in subject.jar.files if name.endswith(".class")}
    packages = {parent.as_posix() for name in classes for parent in PurePosixPath(name).parents}
    name_in_mod = re.compile(re.escape(subject.package_root).encode() + rb"([/.])" + re.escape(subject.mod_id).encode() + rb"\1[\w$/.]+")
    for name in subject.jar.files:
        if name.startswith("org/"):
            continue
        data = subject.jar.zip.read(name)
        if b"harness" in data.lower():
            yield f"{name} references the test harness"
            return
        for path in sorted({match.group().decode().replace(".", "/").rstrip("/") for match in name_in_mod.finditer(data)}):
            if path not in classes and path not in packages:
                yield f"{name} references missing class/package {path}"


def licenses(subject: Subject) -> Iterator[str]:
    required = ["LICENSE"]
    if subject.uses_settings_ui:
        required.append(SETTINGS_UI_LICENSE)
    if subject.target.legacy and subject.legacy_uses_mixin:
        required.extend(["META-INF/licenses/Mixin-LICENSE.txt", "META-INF/licenses/ASM-LICENSE.txt"])
    for name in required:
        if name not in subject.jar.names:
            yield f"missing {name}"


def class_versions(subject: Subject) -> Iterator[str]:
    wanted = subject.target.java + CLASS_VERSION_OF_JAVA_0
    prefix = f"{subject.package_root}/"
    for name in sorted(subject.jar.names):
        if not (name.startswith(prefix) and name.endswith(".class")):
            continue
        with subject.jar.zip.open(name) as stream:
            major = int.from_bytes(stream.read(8)[6:8], "big")
        if subject.uses_settings_ui and name.startswith(subject.settings_ui_prefix):
            if major > wanted or major not in (JAVA_8_CLASS_VERSION, wanted):
                yield f"{name} has class version {major}, expected {JAVA_8_CLASS_VERSION} or {wanted}"
                return
        elif major != wanted:
            yield f"{name} has class version {major}, expected {wanted}"
            return


def expect(file: str, what: str, actual: str | None, wanted: str) -> Iterator[str]:
    if actual != wanted:
        yield f"{file} has {what} {actual}, expected {wanted}"


def icon(subject: Subject, file: str, name: str | None) -> Iterator[str]:
    if not name or name not in subject.jar.names:
        yield f"{file} icon {name} is missing from jar"
    elif subject.require_root_icon and "/" in name:
        yield f"{file} icon {name} is not a root-level jar entry"


def fabric_metadata(subject: Subject) -> Iterator[str]:
    mod = subject.jar.json("fabric.mod.json")
    depends = mod.get("depends", {})
    yield from expect("fabric.mod.json", "minecraft range", depends.get("minecraft"), subject.node_properties["minecraft_range_fabric"])
    yield from expect("fabric.mod.json", "fabricloader range", depends.get("fabricloader"), f">={subject.build['fabric_loader_min']}")
    yield from icon(subject, "fabric.mod.json", mod.get("icon"))
    if subject.mixin_config not in mod.get("mixins", []):
        yield f"fabric.mod.json does not list {subject.mixin_config} in mixins"


def forge_family_metadata(subject: Subject) -> Iterator[str]:
    jar, loader, node = subject.jar, subject.target.loader, subject.node_properties
    file = NEOFORGE_METADATA if NEOFORGE_METADATA in jar.names else FORGE_METADATA
    mods = tomllib.loads(jar.text(file))
    ranges = {dependency["modId"]: dependency["versionRange"] for group in mods.get("dependencies", {}).values() for dependency in group}
    yield from expect(file, "minecraft range", ranges.get("minecraft"), node[f"minecraft_range_{loader}"])
    yield from expect(file, f"{loader} range", ranges.get(loader), node[f"{loader}_range"])
    mod = mods["mods"][0]
    yield from icon(subject, file, mod.get("iconFile", mod.get("logoFile")))
    if loader == "forge":
        if subject.mixin_config not in [config.strip() for config in jar.manifest.get("MixinConfigs", "").split(",")]:
            yield f"manifest does not list {subject.mixin_config} in MixinConfigs"
    elif subject.mixin_config not in [mixin.get("config") for mixin in mods.get("mixins", [])]:
        yield f"{file} is missing [[mixins]] entry for {subject.mixin_config}"


def modern_metadata(subject: Subject) -> Iterator[str]:
    yield from fabric_metadata(subject) if subject.target.loader == "fabric" else forge_family_metadata(subject)


def legacy_metadata(subject: Subject) -> Iterator[str]:
    jar, minecraft = subject.jar, subject.target.minecraft
    mod = jar.json("mcmod.info")[0]
    yield from expect("mcmod.info", "mcversion", mod.get("mcversion"), minecraft)
    yield from icon(subject, "mcmod.info", mod.get("logoFile"))
    if not mod.get("version", "").endswith(f"+{minecraft}"):
        yield f"mcmod.info version {mod.get('version')} does not end with +{minecraft}"
    if subject.legacy_uses_mixin:
        yield from expect("manifest", "TweakClass", jar.manifest.get("TweakClass"), "org.spongepowered.asm.launch.MixinTweaker")
        yield from expect("manifest", "MixinConfigs", jar.manifest.get("MixinConfigs"), subject.legacy_mixin_config)
        if subject.legacy_refmap not in jar.names:
            yield f"missing {subject.legacy_refmap}"


COMMON_CHECKS = (entries_without_source, settings_ui_relocation, names_of_missing_code, licenses, class_versions)
MODERN_CHECKS = (*COMMON_CHECKS, modern_mixins, modern_metadata)
LEGACY_CHECKS = (*COMMON_CHECKS, legacy_metadata, legacy_mixins)


def examine(subject: Subject, extra_checks: Iterable[Any] = ()) -> list[str]:
    checks = (*(LEGACY_CHECKS if subject.target.legacy else MODERN_CHECKS), *extra_checks)
    return [message for check in checks for message in check(subject)]


def examine_file(file: Path, proj: Project, config: ModConfig) -> list[str]:
    target = proj.target_of_jar(file.name)
    try:
        jar = Jar(file)
    except (OSError, zipfile.BadZipFile):
        return ["cannot read jar"]
    with jar:
        try:
            subject = Subject(
                jar=jar,
                target=target,
                node_properties=target.properties(),
                build=proj.build_properties,
                sources=release_sources(proj, target),
                mod_id=proj.mod_id,
                package_root=config.package_root,
                uses_settings_ui=config.uses_settings_ui,
                legacy_uses_mixin=config.legacy_uses_mixin,
                require_root_icon=config.require_root_icon,
                extra_generated_entries=config.extra_generated_entries,
            )
            return examine(subject, config.extra_jar_checks)
        except (KeyError, ValueError) as error:
            return [f"jar check failed: {error}"]


def jar_files(arguments: list[Path]) -> list[Path]:
    files = []
    for argument in arguments:
        found = sorted(argument.glob("*.jar")) if argument.is_dir() else [argument]
        if not found:
            raise ToolError(f"no jars in {argument}")
        files += found
    return files


def main(arguments: list[str], proj: Project, config: ModConfig) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tools check-jar",
        description="Checks release jars: sources, references, licenses, class versions, mixins, icon, and metadata.",
    )
    parser.add_argument("jars", nargs="+", type=Path, help="release jars or directories containing release jars")
    failed = False
    for file in jar_files(parser.parse_args(arguments).jars):
        messages = examine_file(file, proj, config)
        failed = failed or bool(messages)
        for message in messages:
            print(Problem(file.as_posix(), message))
        if not messages:
            print(f"{file.as_posix()}: ok")
    return 1 if failed else 0
