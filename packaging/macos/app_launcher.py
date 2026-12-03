"""Entry point of the macOS app (U1 Farm.app).

Finder starts it with no useful arguments, so it always runs in desktop-app
mode: the farm runs in the background, the dashboard opens in the browser,
and Settings → Quit U1 Farm stops it. Arguments given on the command line
(for the build's smoke test) are passed on.
"""

import sys

from u1farm.__main__ import main

if __name__ == "__main__":
    # Older macOS versions pass a -psn_… process serial number: not ours
    args = [a for a in sys.argv[1:] if not a.startswith("-psn_")]
    main(["--app", *args])
