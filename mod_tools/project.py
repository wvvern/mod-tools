import re
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

from mod_tools.report import ToolError

MODERN_DIR = "modern"
SETTINGS = "modern/settings.gradle"
LEGACY_SETTINGS = "legacy/settings.gradle.kts"
BUILD_PROPERTIES = "modern/gradle.properties"
STONECUTTER = "modern/stonecutter.gradle"
LEGACY_DAEMON_JVM = "legacy/gradle/gradle-daemon-jvm.properties"

SETTINGS_LIST_OF_LOADER = {"fabric": "nodes", "forge": "forgeNodes", "neoforge": "neoforgeNodes"}
HARNESS_BUILD = "build-harness"
MODERN_GRADLE_JAVA = 25
LEGACY_JAVA = 8


def node_properties_file(node: str) -> str:
    return f"modern/versions/{node}/gradle.properties"


def loader_properties_file(loader: str, node: str) -> str:
    return f"modern/{loader}/versions/{node}/gradle.properties"


def parse_properties(text: str) -> dict[str, str]:
    properties = {}
    for line in text.splitlines():
        key, separator, value = line.partition("=")
        if separator and not line.lstrip().startswith("#"):
            properties[key.strip()] = value.strip()
    return properties


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def modern_node_lists(settings: str) -> dict[str, list[str]]:
    lists = {}
    for loader, name in SETTINGS_LIST_OF_LOADER.items():
        match = re.search(rf"^def {name} = \[(.*)\]$", settings, re.MULTILINE)
        if not match:
            raise ToolError(f"{SETTINGS} has no list {name} on one line")
        lists[loader] = re.findall(r"'([^']+)'", match.group(1))
    return lists


def legacy_versions(settings: str) -> list[str]:
    match = re.search(r"listOf\(([^)]*)\)", settings)
    if not match:
        raise ToolError(f"{LEGACY_SETTINGS} has no listOf(...) of its versions")
    return re.findall(r'"([^"]+)"', match.group(1))


def vcs_version(settings: str) -> str:
    match = re.search(r"vcsVersion = '([^']+)'", settings)
    if not match:
        raise ToolError(f"{SETTINGS} has no vcsVersion")
    return match.group(1)


@dataclass(frozen=True)
class Target:
    loader: str
    node: str
    minecraft: str
    java: int
    legacy: bool
    root: Path
    archive: str

    @property
    def name(self) -> str:
        return f"{self.loader}-{self.node}"

    @property
    def build_dir(self) -> Path:
        return self.root / ("legacy" if self.legacy else MODERN_DIR)

    @property
    def project_dir(self) -> Path:
        if self.legacy:
            return self.root / "legacy" / "versions" / self.node
        return self.root / MODERN_DIR / self.loader / "versions" / self.node

    @property
    def run_dir(self) -> Path:
        return self.project_dir / "run"

    @property
    def release_task(self) -> str:
        return f":{self.node}:build" if self.legacy else f":{self.loader}:{self.node}:releaseJar"

    @property
    def run_task(self) -> str:
        return f":{self.node}:runClientDev" if self.legacy else f":{self.loader}:{self.node}:runClient"

    def jar_name(self, mod_version: str) -> str:
        return f"{self.archive}-{self.loader}-{mod_version}+{self.minecraft}.jar"

    def jar(self, mod_version: str, harness: bool = False) -> Path:
        return self.project_dir / (HARNESS_BUILD if harness else "build") / "libs" / self.jar_name(mod_version)

    def at_least(self, minecraft: str) -> bool:
        return version_key(self.minecraft) >= version_key(minecraft)

    def properties(self) -> dict[str, str]:
        if self.legacy:
            return {}
        return parse_properties((self.root / node_properties_file(self.node)).read_text(encoding="utf-8"))


@dataclass(frozen=True)
class Node:
    name: str
    legacy: bool
    targets: tuple[Target, ...]
    gradle_java: int

    @property
    def minecraft(self) -> str:
        return self.targets[0].minecraft

    @property
    def java(self) -> int:
        return self.targets[0].java

    @property
    def build_dir(self) -> Path:
        return self.targets[0].build_dir

    def properties(self) -> dict[str, str]:
        return self.targets[0].properties()


class Project:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.modern = self.root / MODERN_DIR
        self.legacy = self.root / "legacy"
        self._node_props_cache: dict[str, dict[str, str]] = {}

    def read_properties(self, file: str) -> dict[str, str]:
        return parse_properties((self.root / file).read_text(encoding="utf-8"))

    @cached_property
    def build_properties(self) -> dict[str, str]:
        return self.read_properties(BUILD_PROPERTIES)

    @property
    def mod_id(self) -> str:
        return self.build_properties["mod_id"]

    @property
    def mod_name(self) -> str:
        return self.build_properties["mod_name"]

    @property
    def archive(self) -> str:
        return self.build_properties.get("archives_name", self.mod_id)

    @property
    def jar_glob(self) -> str:
        return f"{self.archive}-*.jar"

    @cached_property
    def jar_name_pattern(self) -> re.Pattern[str]:
        return re.compile(rf"{re.escape(self.archive)}-(?P<loader>[a-z]+)-(?P<version>.+)\+(?P<minecraft>[^+]+)\.jar")

    def mod_version(self) -> str:
        return self.build_properties["mod_version"]

    @cached_property
    def legacy_gradle_java(self) -> int:
        return int(self.read_properties(LEGACY_DAEMON_JVM)["toolchainVersion"])

    def node_properties(self, node: str) -> dict[str, str]:
        if node not in self._node_props_cache:
            file = node_properties_file(node)
            if not (self.root / file).is_file():
                raise ToolError(f"the node {node} has no {file}")
            self._node_props_cache[node] = self.read_properties(file)
        return self._node_props_cache[node]

    @cached_property
    def nodes(self) -> tuple[Node, ...]:
        lists = modern_node_lists((self.root / SETTINGS).read_text(encoding="utf-8"))
        found = []
        for name in lists["fabric"]:
            properties = self.node_properties(name)
            minecraft, java = properties["minecraft_version"], int(properties["java_version"])
            loaders = [loader for loader in SETTINGS_LIST_OF_LOADER if name in lists[loader]]
            node_targets = tuple(Target(loader, name, minecraft, java, legacy=False, root=self.root, archive=self.archive) for loader in loaders)
            found.append(Node(name, False, node_targets, MODERN_GRADLE_JAVA))
        for version in legacy_versions((self.root / LEGACY_SETTINGS).read_text(encoding="utf-8")):
            legacy_target = Target("forge", version, version, LEGACY_JAVA, legacy=True, root=self.root, archive=self.archive)
            found.append(Node(version, True, (legacy_target,), self.legacy_gradle_java))
        return tuple(found)

    @cached_property
    def targets(self) -> tuple[Target, ...]:
        return tuple(target for node in self.nodes for target in node.targets)

    def find_target(self, name: str) -> Target:
        for target in self.targets:
            if target.name == name:
                return target
        available = " ".join(target.name for target in self.targets)
        raise ToolError(f"no target {name}; the targets are: {available}")

    def target_of_jar(self, file_name: str) -> Target:
        match = self.jar_name_pattern.fullmatch(file_name)
        if match:
            for target in self.targets:
                if (target.loader, target.minecraft) == (match["loader"], match["minecraft"]):
                    return target
        raise ToolError(f"{file_name} is not the jar of a target ({self.archive}-<loader>-<mod version>+<minecraft version>.jar)")
