#!/usr/bin/env python3
"""Run the tool straight from this folder, with nothing to install: python3 reviver.py --help"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from device_reviver.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
