"""The package's layering: which way imports may point (import-linter, configured in pyproject.toml). Each layer may
import only the layers below it:

    app        __main__ > cli
    piece      the piece and its clips: where a caller builds a video
    leaves     adapters, follow, music, ramp, spans, transitions: independent of one another
    _native    the home of the Rust extension (`_native._core`); it imports only `errors` (the extension imports its
               `InvalidError` when it first raises one)
    errors     the exceptions; they import nothing from bullterrier_video, so every layer may raise them

These are architecture tests: their subject is the package's structure (its import graph and the modules a fresh
import loads), so, unlike behaviour tests, they read source (the linter).
"""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import bullterrier_video

PACKAGE = Path(bullterrier_video.__file__).parent
ROOT = PACKAGE.parent.parent  # the repository: pyproject.toml holds the contracts
LINT_IMPORTS = Path(sys.executable).with_name("lint-imports")  # `uv run lint-imports` from the repository root

LAYERS = "Layers: __main__ > cli > piece > adapters, follow, music, ramp, spans, transitions > _native > errors"


def lint(cwd: Path, pythonpath: Path | None = None) -> subprocess.CompletedProcess:
    # a wide terminal, so that a contract's name is on one line however long it is
    environment = {**os.environ, "COLUMNS": "1000", **({"PYTHONPATH": str(pythonpath)} if pythonpath else {})}
    return subprocess.run(
        [str(LINT_IMPORTS), "--no-cache"], cwd=cwd, env=environment, capture_output=True, encoding="utf-8", check=False
    )


def lint_a_copy_with(tmp_path: Path, module: str, line: str) -> subprocess.CompletedProcess:
    """Lint a copy of the package (and its contracts) in which `module` also has the import `line`."""
    shutil.copytree(PACKAGE, tmp_path / "bullterrier_video", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(ROOT / "pyproject.toml", tmp_path)
    target = tmp_path / "bullterrier_video" / module
    target.write_text(target.read_text(encoding="utf-8") + f"\n{line}  # injected by the test\n", encoding="utf-8")
    return lint(tmp_path, pythonpath=tmp_path)


def test_the_package_keeps_every_import_contract():
    result = lint(ROOT)
    assert result.returncode == 0, result.stdout + result.stderr
    # the contract was really checked (a dropped or renamed one cannot pass silently)
    assert re.search(rf"{re.escape(LAYERS)} KEPT", result.stdout), result.stdout


# One forbidden import per rule, each in a copy of the package: the linter must fail, naming the module and the rule.
FORBIDDEN = {
    "errors to cli": ("errors.py", "import bullterrier_video.cli", "bullterrier_video.errors"),
    "errors to the Rust extension's home": (
        "errors.py",
        "from bullterrier_video._native import _core",
        "bullterrier_video.errors",
    ),
    "the Rust extension's home to cli": (
        "_native/__init__.py",
        "import bullterrier_video.cli",
        "bullterrier_video._native",
    ),
    "cli to main": ("cli.py", "import bullterrier_video.__main__", "bullterrier_video.cli"),
    "piece to cli": ("piece.py", "import bullterrier_video.cli", "bullterrier_video.piece"),
    "adapters to piece": ("adapters/audio.py", "import bullterrier_video.piece", "bullterrier_video.adapters.audio"),
    "music to adapters, which are independent of it": (
        "music.py",
        "import bullterrier_video.adapters.audio",
        "bullterrier_video.music",
    ),
    "spans to music, which is independent of it": (
        "spans.py",
        "import bullterrier_video.music",
        "bullterrier_video.spans",
    ),
    "follow to music, which is independent of it": (
        "follow.py",
        "import bullterrier_video.music",
        "bullterrier_video.follow",
    ),
    "the Rust extension's home to piece": (
        "_native/__init__.py",
        "import bullterrier_video.piece",
        "bullterrier_video._native",
    ),
}


@pytest.mark.parametrize(("module", "line", "importer"), FORBIDDEN.values(), ids=FORBIDDEN.keys())
def test_a_forbidden_import_breaks_its_contract(module, line, importer, tmp_path):
    result = lint_a_copy_with(tmp_path, module, line)
    assert result.returncode != 0
    assert re.search(rf"{re.escape(LAYERS)} BROKEN", result.stdout), result.stdout + result.stderr
    assert importer in result.stdout, result.stdout


ALLOWED = {
    "cli to errors": ("cli.py", "import bullterrier_video.errors"),
    "cli to piece": ("cli.py", "import bullterrier_video.piece"),
    "piece to adapters": ("piece.py", "import bullterrier_video.adapters.audio"),
    "piece to music": ("piece.py", "import bullterrier_video.music"),
    "piece to spans": ("piece.py", "import bullterrier_video.spans"),
    "adapters to errors": ("adapters/audio.py", "import bullterrier_video.errors"),
    "music to the Rust extension": ("music.py", "from bullterrier_video._native import _core"),
    "cli to the Rust extension": ("cli.py", "from bullterrier_video._native import _core"),
    "the Rust extension's home to errors": ("_native/__init__.py", "import bullterrier_video.errors"),
}


@pytest.mark.parametrize(("module", "line"), ALLOWED.values(), ids=ALLOWED.keys())
def test_a_layer_may_import_the_layers_below_it(module, line, tmp_path):
    result = lint_a_copy_with(tmp_path, module, line)
    assert result.returncode == 0, result.stdout + result.stderr


def package_modules_loaded_by(module: str) -> list[str]:
    """The modules of the package a fresh interpreter has loaded after importing `module`, besides `module` and
    the packages holding it. The package's own `__init__`, which imports the extension, is replaced by an empty
    package of the same folder (with the version `cli` reads from it), so only what `module` itself imports shows."""
    code = (
        "import importlib.util, json, sys, types\n"
        "package = types.ModuleType('bullterrier_video')\n"
        "package.__path__ = list(importlib.util.find_spec('bullterrier_video').submodule_search_locations)\n"
        "package.__version__ = '0'\n"
        "sys.modules['bullterrier_video'] = package\n"
        f"import {module}\n"
        f"loaded = [m for m in sys.modules if m.startswith('bullterrier_video.') and not {module!r}.startswith(m)]\n"
        "json.dump(sorted(loaded), sys.stdout)\n"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, encoding="utf-8", check=False)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize(
    ("module", "leaf"),
    [
        pytest.param("bullterrier_video._native._core", True, id="the extension is a leaf"),
        pytest.param("bullterrier_video.cli", False, id="a module that imports others is not"),
    ],
)
def test_the_rust_extension_imports_nothing_from_the_package(module, leaf):
    """The import linter checks the extension's home (`_native`) but cannot read the compiled module in it: importing
    the module shows that it loads nothing else of the package either (it imports `errors` only when it first raises an
    `InvalidError`)."""
    assert (package_modules_loaded_by(module) == []) == leaf
