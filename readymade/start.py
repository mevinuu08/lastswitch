"""The ready-made downloads start here. See .github/workflows/downloads.yml."""

import multiprocessing
import sys

from lastswitch.cli import double_clicked

if __name__ == "__main__":
    multiprocessing.freeze_support()  # reading an app uses helper processes, which start here as well
    sys.exit(double_clicked(sys.argv[1:]))
