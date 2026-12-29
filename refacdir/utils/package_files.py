"""Read-only files that ship inside the package, such as the icon."""
import os

#: The refacdir package folder.
PACKAGE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def package_path(*parts: str) -> str:
    """Absolute path of a read-only file inside the package."""
    return os.path.join(PACKAGE_ROOT, *parts)
