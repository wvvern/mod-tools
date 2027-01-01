# mod-tools

Shared build, lint, static release jar validation, headless Linux test harness, and reusable GitHub Actions workflows for Minecraft mods under `wvvern` (`albedo`, `letterpress`, `volume-mixer`, `windows-titlebar-delete`).

## Install in a mod

Pin a tag in `tools/requirements.txt`:

```text
mod-tools @ git+https://github.com/wvvern/mod-tools.git@v1.0.0
```

For local development with the headless harness:

```bash
pip install "mod-tools[harness] @ git+https://github.com/wvvern/mod-tools.git@v1.0.0"
# Or editable against a sibling checkout:
pip install -e "../mod-tools[harness]"
```

Wire a minimal `tools/__main__.py` and `tools/config.py`, then call `wvvern/mod-tools/.github/workflows/mod-ci.yml@<sha>` from `.github/workflows/ci.yml`.
