import json
import os
from dataclasses import dataclass
from pathlib import Path

from mod_tools.harness import files, protocol
from mod_tools.harness.launch import Launch
from mod_tools.project import Target

HEAP = "3G"
FIRST_ARGUMENT_FILE_JAVA = 9


@dataclass(frozen=True)
class Spec:
    java: str
    jvm_args: tuple[str, ...]
    class_path: tuple[str, ...]
    main: str
    args: tuple[str, ...]
    cwd: Path
    added_environment: dict[str, str]


def spec_file(folder: Path, target: Target) -> Path:
    return folder / f"{target.run_task.rsplit(':', 1)[0].replace(':', '_')}.json"


def read(file: Path) -> Spec:
    record = json.loads(file.read_text(encoding="utf-8"))
    return Spec(
        java=record["java"],
        jvm_args=tuple(record["jvm_args"]),
        class_path=tuple(record["class_path"]),
        main=record["main"],
        args=tuple(record["args"]),
        cwd=Path(record["cwd"]),
        added_environment=record["added_environment"],
    )


def argument_file_line(argument: str) -> str:
    return '"' + argument.replace("\\", "\\\\").replace('"', '\\"') + '"'


def launch(spec: Spec, target: Target, mod_id: str, harness: Path, run_dir: Path, processors: int, heap: str = HEAP) -> Launch:
    prop = protocol.jvm_property(mod_id)
    replaced = ("-Djava.class.path=", prop, "-Xmx", "-Xms", "-XX:ActiveProcessorCount=")
    jvm_args = [argument for argument in spec.jvm_args if not argument.startswith(replaced)]
    own = [
        f"-Dmenu.press={Path(__file__).with_name('press.py')}",
        f"{prop}{harness}",
        f"-Xmx{heap}",
        f"-XX:ActiveProcessorCount={processors}",
    ]
    args = [argument.replace(str(spec.cwd), str(run_dir)) for argument in spec.args]
    environment = dict(spec.added_environment)
    class_path = os.pathsep.join(spec.class_path)
    if target.java >= FIRST_ARGUMENT_FILE_JAVA:
        argument_file = harness / "launch.args"
        rest = [*jvm_args, "-cp", class_path, spec.main, *args]
        files.write_lines(argument_file, [argument_file_line(argument) for argument in rest])
        command = (spec.java, *own, f"@{argument_file}")
    else:
        environment["CLASSPATH"] = class_path
        command = (spec.java, *own, *jvm_args, spec.main, *args)
    return Launch(command, run_dir, harness / "game.log", tuple(environment.items()))
