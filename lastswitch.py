#!/usr/bin/env python3
"""Run the tool straight from this folder, with nothing to install: python3 lastswitch.py --help"""

import sys
from pathlib import Path

if sys.version_info < (3, 11):  # noqa: UP036 - a friendly message for people with an older one
    sys.exit("Sorry: this needs Python 3.11 or newer. Get it from https://www.python.org/downloads/")

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from lastswitch.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
