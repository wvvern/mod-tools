from collections.abc import Iterable
from pathlib import Path


def read_text(file: Path) -> str:
    return file.read_text(encoding="utf-8", errors="replace") if file.is_file() else ""


def read_lines(file: Path) -> list[str]:
    return read_text(file).splitlines()


def write_lines(file: Path, lines: Iterable[str]) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(lines)
    file.write_text(f"{text}\n" if text else "", encoding="utf-8")
