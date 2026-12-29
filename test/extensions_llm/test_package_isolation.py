"""Guards that extensions.llm imports nothing from the application beyond
logging and translations, so it can be shared with other projects.

Reads the imports from the source, so an import inside a function counts too.
"""

import ast
import sys
from pathlib import Path

import pytest

from refacdir.utils.app_paths import IS_BUILD

pytestmark = pytest.mark.skipif(IS_BUILD, reason="a compiled build has no source files to read")

_ROOT = Path(__file__).resolve().parents[2]
_PACKAGE = _ROOT / "extensions" / "llm"
_ALLOWED_MODULES = {"refacdir.utils.logger", "refacdir.utils.translations"}


def _imported_modules(path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, f"{path.name} uses a relative import"
            yield node.module


def _is_allowed(module):
    top = module.split(".")[0]
    return (
        module in _ALLOWED_MODULES
        or module == "extensions.llm"
        or module.startswith("extensions.llm.")
        or top in sys.stdlib_module_names
    )


@pytest.mark.parametrize("path", sorted(_PACKAGE.rglob("*.py")), ids=lambda p: p.name)
def test_package_imports_only_logging_and_translations(path):
    assert [m for m in _imported_modules(path) if not _is_allowed(m)] == []


def test_package_was_found():
    assert (_PACKAGE / "client.py").is_file()
