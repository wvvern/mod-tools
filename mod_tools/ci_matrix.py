import argparse
import json
import re
import sys

from mod_tools.config import ModConfig
from mod_tools.project import Node, Project, Target
from mod_tools.report import ToolError

HELP = """Emit CI matrix outputs for .github/workflows/ci.yml.

Each line has the form `name=value`.
  nodes        JSON build jobs per node (mc, java, gradle_java, targets, cache)
  uploads      JSON release upload jobs per jar (mc, loader, modrinth_loaders, game_versions, java)
  jars         total release jar count
  mod_version  mod version from the tag (empty when no tag is given)
  scoped       true for compatibility tags (vX.Y.Z+mc<node>[+<node>...]), else false
  scope_label  comma-separated node names for scoped tags, empty otherwise
"""

TAG_PATTERN = re.compile(r"^v(?P<version>[0-9A-Za-z._-]+)(?:\+mc(?P<nodes>[0-9A-Za-z._-]+(?:\+[0-9A-Za-z._-]+)*))?$")


def parse_tag(tag: str) -> tuple[str, tuple[str, ...]]:
    if not tag:
        return "", ()
    match = TAG_PATTERN.fullmatch(tag)
    if not match:
        raise ToolError(f"unsupported release tag {tag!r}; expected vX.Y.Z or vX.Y.Z+mc<node>[+<node>...]")
    raw_nodes = match["nodes"]
    if not raw_nodes:
        return match["version"], ()
    names = tuple(raw_nodes.split("+"))
    if len(set(names)) != len(names):
        raise ToolError(f"duplicate node in release tag {tag!r}")
    return match["version"], names


def select_nodes(nodes: tuple[Node, ...], wanted: tuple[str, ...]) -> tuple[Node, ...]:
    if not wanted:
        return nodes
    by_name = {node.name: node for node in nodes}
    unknown = [name for name in wanted if name not in by_name]
    if unknown:
        raise ToolError(f"unknown node(s) in release tag: {' '.join(unknown)}")
    wanted_set = set(wanted)
    return tuple(node for node in nodes if node.name in wanted_set)


def row(node: Node) -> dict:
    return {
        "mc": node.minecraft,
        "java": node.java,
        "gradle_java": node.gradle_java,
        "targets": " ".join(target.name for target in node.targets),
        "cache": node.legacy,
    }


def upload(target: Target, properties: dict[str, str]) -> dict:
    versions = properties.get("modrinth_versions", target.minecraft)
    loaders = target.loader
    if target.loader == "fabric":
        versions = properties.get("modrinth_versions_fabric", versions)
        loaders = properties.get("modrinth_loaders_fabric", loaders)
    return {
        "mc": target.minecraft,
        "loader": target.loader,
        "modrinth_loaders": " ".join(loaders.split()),
        "game_versions": " ".join(versions.split()),
        "java": str(target.java),
    }


def outputs(nodes: tuple[Node, ...], tag: str = "") -> dict[str, object]:
    mod_version, wanted = parse_tag(tag)
    selected = select_nodes(nodes, wanted)
    uploads = [upload(target, node.properties()) for node in selected for target in node.targets]
    scoped = bool(wanted)
    return {
        "nodes": [row(node) for node in selected],
        "uploads": uploads,
        "jars": len(uploads),
        "mod_version": mod_version,
        "scoped": scoped,
        "scope_label": ", ".join(node.name for node in selected) if scoped else "",
    }


def format_output(value: object) -> str:
    return value if isinstance(value, str) else json.dumps(value, separators=(",", ":"))


def backfill_uploads(
    proj: Project,
    assets: list[str],
    loader: str = "",
    mc: str = "",
    skip: set[str] | None = None,
) -> tuple[list[dict], list[str]]:
    present = set()
    for name in assets:
        match = proj.jar_name_pattern.fullmatch(name.strip())
        if match:
            present.add((match["loader"], match["minecraft"]))
    all_uploads = outputs(proj.nodes)["uploads"]
    assert isinstance(all_uploads, list)
    known_keys = {f"{item['loader']}-{item['mc']}" for item in all_uploads}
    known_loaders = {item["loader"] for item in all_uploads}
    skip_set = skip or set()

    if loader and loader not in known_loaders:
        raise ToolError(f"invalid loader {loader!r}; expected one of: {', '.join(sorted(known_loaders))}")
    unknown_skip = skip_set - known_keys
    if unknown_skip:
        raise ToolError(f"unknown skip target(s): {' '.join(sorted(unknown_skip))}")

    selected = []
    missing = []
    for item in all_uploads:
        key = f"{item['loader']}-{item['mc']}"
        if loader and item["loader"] != loader:
            continue
        if mc and item["mc"] != mc:
            continue
        if key in skip_set:
            continue
        if (item["loader"], item["mc"]) not in present:
            missing.append(key)
            continue
        selected.append(item)

    if not selected:
        unmatched = sorted(f"{ld}-{ver}" for ld, ver in present - {(item["loader"], item["mc"]) for item in all_uploads})
        extra = f" (unmatched release assets: {' '.join(unmatched)})" if unmatched else ""
        raise ToolError(f"no matching release jars to upload{extra}")
    return selected, missing


def main(arguments: list[str], proj: Project, _config: ModConfig) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools ci-matrix", description=HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tag", default="", help="release tag (e.g. v1.2.0 or v1.2.0+mc26.4)")
    tag = parser.parse_args(arguments).tag
    for name, value in outputs(proj.nodes, tag).items():
        print(f"{name}={format_output(value)}")
    return 0


def backfill_main(arguments: list[str], proj: Project, _config: ModConfig) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools backfill-matrix", description="Plan CurseForge backfill uploads from release assets.")
    parser.add_argument("--loader", default="")
    parser.add_argument("--mc", default="")
    parser.add_argument("--skip", default="")
    parsed = parser.parse_args(arguments)
    assets = sys.stdin.read().splitlines()
    uploads, missing = backfill_uploads(proj, assets, parsed.loader.strip(), parsed.mc.strip(), set(parsed.skip.split()))
    if missing:
        print(f"Skipped targets not in release: {' '.join(missing)}", file=sys.stderr)
    print(f"Planned {len(uploads)} backfill upload(s)", file=sys.stderr)
    print(f"uploads={format_output(uploads)}")
    return 0
