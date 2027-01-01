import io
import json
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path

from mod_tools import ci_matrix, jar_check, lint, project, release_notes
from mod_tools.config import HarnessConfig, ModConfig, RequiredHook, Rule
from mod_tools.harness import protocol, script, session, verdict
from mod_tools.harness.launch import Launch
from mod_tools.report import ToolError


def class_bytes(major: int) -> bytes:
    return struct.pack(">IHH", 0xCAFEBABE, 0, major)


def build_jar(entries: dict[str, bytes | str]) -> io.BytesIO:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, value in entries.items():
            zf.writestr(name, value.encode("utf-8") if isinstance(value, str) else value)
    buf.seek(0)
    return buf


def make_fixture_repo(root: Path, mod_id: str = "demo", mod_name: str = "Demo") -> None:
    (root / "modern/versions/26.4").mkdir(parents=True)
    (root / "modern/neoforge/versions/26.4").mkdir(parents=True)
    (root / "legacy/gradle").mkdir(parents=True)
    (root / "tools").mkdir(parents=True)
    (root / "modern/gradle.properties").write_text(
        f"mod_id={mod_id}\nmod_name={mod_name}\nmod_version=1.0.0\nfabric_loader_min=0.15.0\n",
        encoding="utf-8",
    )
    (root / "modern/settings.gradle").write_text(
        "def nodes = ['26.4']\ndef forgeNodes = []\ndef neoforgeNodes = ['26.4']\nvcsVersion = '26.4'\n",
        encoding="utf-8",
    )
    (root / "modern/stonecutter.gradle").write_text("stonecutter.active '26.4'\n", encoding="utf-8")
    (root / "modern/versions/26.4/gradle.properties").write_text(
        "minecraft_version=26.4.1\njava_version=25\nminecraft_range_fabric=>=26.4 <26.5\n"
        "minecraft_range_neoforge=[26.4,26.5)\nneoforge_range=[26.4,)\n"
        "modrinth_versions=26.4 26.4.1\nmodrinth_loaders_fabric=fabric\n",
        encoding="utf-8",
    )
    (root / "modern/neoforge/versions/26.4/gradle.properties").write_text("loom.platform=neoforge\n", encoding="utf-8")
    (root / "legacy/settings.gradle.kts").write_text('for (mc in listOf("1.8.9")) {}\n', encoding="utf-8")
    (root / "legacy/gradle/gradle-daemon-jvm.properties").write_text("toolchainVersion=21\n", encoding="utf-8")
    (root / "tools/versions.md").write_text("| `26.4` | test |\n", encoding="utf-8")


class ProjectAndMatrixTest(unittest.TestCase):
    def test_project_and_ci_matrix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_fixture_repo(root)
            proj = project.Project(root)
            self.assertEqual(proj.mod_id, "demo")
            self.assertEqual(proj.archive, "demo")
            self.assertEqual([t.name for t in proj.targets], ["fabric-26.4", "neoforge-26.4", "forge-1.8.9"])

            full = ci_matrix.outputs(proj.nodes, "v1.0.0")
            self.assertEqual(full["jars"], 3)
            self.assertFalse(full["scoped"])

            scoped = ci_matrix.outputs(proj.nodes, "v1.0.0+mc26.4")
            self.assertEqual(scoped["jars"], 2)
            self.assertTrue(scoped["scoped"])
            self.assertEqual(scoped["scope_label"], "26.4")

            uploads, missing = ci_matrix.backfill_uploads(
                proj,
                ["demo-fabric-1.0.0+26.4.1.jar", "demo-forge-1.0.0+1.8.9.jar"],
                loader="fabric",
            )
            self.assertEqual(len(uploads), 1)
            self.assertEqual(uploads[0]["mc"], "26.4.1")
            self.assertEqual(missing, [])

    def test_release_notes(self) -> None:
        text = "# Changelog\n\n## 1.0.0\n- Initial\n\n## 0.9.0\n- Old\n"
        self.assertEqual(release_notes.section(text, "1.0.0"), "- Initial")
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(ToolError):
            release_notes.notes(Path(tmp) / "CHANGELOG.md", "9.9.9")


class LintTest(unittest.TestCase):
    def test_mixin_prefix_and_clean_tree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_fixture_repo(root, mod_id="windowstitlebardelete", mod_name="WTD")
            mixin = root / "modern/common/src/main/java/wvv/windowstitlebardelete/TestMixin.java"
            mixin.parent.mkdir(parents=True)
            mixin.write_text('@Inject(method = "foo")\nprivate void wtd$onFoo() {}\n', encoding="utf-8")
            files = tuple(sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()))
            tree = lint.Tree(root, files)
            proj = project.Project(root)
            cfg = ModConfig(root=root, mixin_prefix="wtd", package_root="wvv", uses_settings_ui=False)
            self.assertEqual(lint.lint(tree, proj, cfg), [])

            mixin.write_text('@Inject(method = "foo")\nprivate void badName() {}\n', encoding="utf-8")
            problems = lint.lint(tree, proj, cfg)
            self.assertTrue(any("wtd$" in p.message for p in problems))


class JarCheckTest(unittest.TestCase):
    def test_relocated_settings_ui_and_java8_bytecode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_fixture_repo(root)
            proj = project.Project(root)
            target = proj.find_target("fabric-26.4")
            entries: dict[str, bytes | str] = {
                "META-INF/MANIFEST.MF": "Manifest-Version: 1.0\n",
                "LICENSE": "Apache-2.0\n",
                "META-INF/licenses/settings-ui-LICENSE.txt": "Apache-2.0\n",
                "demo-icon.png": b"\x89PNG",
                "demo.mixins.json": json.dumps({"compatibilityLevel": "JAVA_25", "client": ["FooMixin"]}),
                "fabric.mod.json": json.dumps(
                    {
                        "icon": "demo-icon.png",
                        "mixins": ["demo.mixins.json"],
                        "depends": {"minecraft": ">=26.4 <26.5", "fabricloader": ">=0.15.0"},
                    }
                ),
                "dev/demo/modern/mixin/FooMixin.class": class_bytes(69),
                "dev/demo/settingsui/api/Menu.class": class_bytes(52),
                "dev/demo/settingsui/game/SettingsMenu.class": class_bytes(69),
                "assets/settingsui/lang/en_us.json": "{}",
            }
            sources = frozenset({"demo-icon.png", "demo.mixins.json", "fabric.mod.json", "dev/demo/modern/mixin/FooMixin.java"})
            with jar_check.Jar(build_jar(entries)) as jar:
                subject = jar_check.Subject(jar, target, target.properties(), proj.build_properties, sources, "demo")
                self.assertEqual(jar_check.examine(subject), [])

            entries["dev/settingsui/api/Leak.class"] = class_bytes(52)
            with jar_check.Jar(build_jar(entries)) as jar:
                subject = jar_check.Subject(jar, target, target.properties(), proj.build_properties, sources, "demo")
                errors = jar_check.examine(subject)
                self.assertTrue(any("un-relocated" in e for e in errors))


class HarnessTest(unittest.TestCase):
    def test_script_filtering_and_rewrites(self) -> None:
        target_old = project.Target("forge", "1.12.2", "1.12.2", 8, True, Path(), "demo")
        target_new = project.Target("fabric", "26.4", "26.4.1", 25, False, Path(), "demo")
        lines = [
            "modern: >=26.1: wait 5",
            "legacy: run execute at @p run playsound block.wool.step master @p",
            "quit",
        ]
        rules = (Rule(lambda t: t.legacy and t.at_least("1.12"), script.playsound_of_1_12),)
        self.assertEqual(script.compose(lines, target_old, rules), ["run playsound block.cloth.step master @p", "hooks", "quit"])
        self.assertEqual(script.compose(lines, target_new, rules), ["wait 5", "hooks", "quit"])

    def test_verdict_checks_hung_gl_and_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_fixture_repo(root)
            proj = project.Project(root)
            hcfg = HarnessConfig(required_hooks=(RequiredHook("frame", lambda _t: True),))
            cfg = ModConfig(root=root, harness=hcfg)
            ev = verdict.Evidence(
                harness_log=["> quit", "hooks: frame=1"],
                game_log="Demo ready\nGL_INVALID_OPERATION error\n/bad<--[HERE]\n",
                taken_commands=["quit"],
                image_sizes={},
                has_config=True,
                hung=True,
            )
            exp = verdict.Expectations(hooks=("frame",))
            failures = verdict.judge(ev, exp, proj, cfg, hcfg)
            self.assertTrue(any("exit after quit" in f for f in failures))
            self.assertTrue(any("GL error" in f for f in failures))
            self.assertTrue(any("rejected command" in f for f in failures))

    def test_session_hung_flag(self) -> None:
        class FakeSystem:
            def __init__(self) -> None:
                self.t = 0.0
                self.running = True

            def game_uses(self, _harness: Path) -> bool:
                return False

            def start(self, _launch: Launch) -> int:
                return 42

            def alive(self, _pid: int) -> bool:
                return self.running

            def stop(self, _pid: int, _harness: Path) -> None:
                self.running = False

            def sleep(self, seconds: float) -> None:
                self.t += seconds

            def now(self) -> float:
                return self.t

        with tempfile.TemporaryDirectory() as tmp:
            harness = Path(tmp) / "h"
            harness.mkdir()
            (harness / protocol.LOG).write_text("> quit\n", encoding="utf-8")
            launch = Launch(("true",), Path(tmp), harness / "game.log")
            got_gl, hung = session.play(launch, harness, 10, FakeSystem(), lambda _m: None)
            self.assertTrue(got_gl)
            self.assertTrue(hung)


if __name__ == "__main__":
    unittest.main()
