"""Which parts of the code may import which.

Reads the imports from the source, so an import inside a function counts too.
"""

import ast
import os
import sys
from pathlib import Path

import pytest

from lib.app_paths import IS_BUILD, REPO_ROOT
from refacdir.utils.package_files import PACKAGE_ROOT

pytestmark = pytest.mark.skipif(IS_BUILD, reason="a compiled build has no source files to read")

_PACKAGE = Path(PACKAGE_ROOT)
_EXTENSIONS = Path(REPO_ROOT) / "extensions"
_LIB = Path(REPO_ROOT) / "lib"


def _imports(path):
    """Every absolute name *path* imports, each ``from a import b`` as ``a.b``."""
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and not node.level:
            yield from (f"{node.module}.{alias.name}" for alias in node.names)


def _within(name, package):
    return name == package or name.startswith(package + ".")


def _offenders(paths, is_forbidden):
    return [f"{os.path.relpath(path, REPO_ROOT)}: {name}"
            for path in paths for name in _imports(path) if is_forbidden(name)]


def test_only_the_ui_package_and_the_windowed_app_import_the_ui():
    paths = [p for p in _PACKAGE.rglob("*.py") if p.relative_to(_PACKAGE).parts[0] not in ("ui", "app.py")]
    assert len(paths) > 50
    assert _offenders(paths, lambda name: _within(name, "refacdir.ui")) == []


def test_the_package_imports_no_entry_point():
    """Neither a launcher nor ``refacdir.app``, which would bring in the UI."""
    paths = list(_PACKAGE.rglob("*.py"))
    entry_points = ("refacdir.app", "app", "app_headless", "run")
    assert _offenders(paths, lambda name: any(_within(name, entry) for entry in entry_points)) == []


@pytest.mark.parametrize("launcher, module", [
    ("app.py", "refacdir.app"),
    ("app_headless.py", "refacdir.headless"),
    ("run.py", "refacdir.cli"),
])
def test_a_launcher_imports_only_its_module(launcher, module):
    """Anything else it held would be a second copy of a name tests patch."""
    imported = [name for name in _imports(Path(REPO_ROOT) / launcher)
                if name.split(".")[0] not in sys.stdlib_module_names]
    assert imported
    assert [name for name in imported if not _within(name, module)] == []


def test_src_holds_only_the_package():
    """It is on the import path, so anything else in it could hide a module."""
    names = {p.name for p in _PACKAGE.parent.iterdir()} - {"__pycache__", ".DS_Store"}
    assert names == {"refacdir"}


def test_nothing_imports_through_src():
    """``import src.refacdir`` would load second copies of the singletons."""
    root = Path(REPO_ROOT)
    paths = [p for tree in ("src", "lib", "extensions", "scripts", "test") for p in (root / tree).rglob("*.py")]
    paths += [root / name for name in ("app.py", "app_headless.py", "run.py", "build_exe.py")]
    assert _offenders(paths, lambda name: _within(name, "src")) == []


def test_extensions_import_nothing_from_the_package():
    paths = list(_EXTENSIONS.rglob("*.py"))
    assert paths
    assert _offenders(paths, lambda name: _within(name, "refacdir")) == []


def test_lib_imports_no_project_module():
    paths = list(_LIB.rglob("*.py"))
    assert paths
    assert _offenders(paths, lambda name: _within(name, "refacdir") or _within(name, "extensions")) == []
