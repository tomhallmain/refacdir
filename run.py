"""Runs batch actions from the command line."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

from refacdir.cli import main  # noqa: E402

if __name__ == "__main__":
    main()
