"""Entry point for the standalone (PyInstaller) builds.

Started with no arguments (for example by double-clicking it), it opens the
dashboard in the browser.
"""

import sys

from u1farm.__main__ import main

if __name__ == "__main__":
    args = sys.argv[1:]
    main(args or ["--open"])
