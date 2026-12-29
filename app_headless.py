#!/usr/bin/env python3
"""Starts RefacDir with no window, serving MCP."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

from refacdir.headless import run  # noqa: E402

if __name__ == "__main__":
    run()
