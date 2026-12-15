"""Entry point for the PyInstaller .exe.

Double-clicking an .exe opens a console window that closes the moment the
program exits, so on errors (and first-run setup) wait for Enter first.
"""

import sys
import traceback

from poe2pricer.__main__ import main


def run() -> int:
    try:
        code = main()
    except KeyboardInterrupt:
        return 0
    except SystemExit as exc:  # argparse errors / --help
        code = exc.code if isinstance(exc.code, int) else 0
    except Exception:
        traceback.print_exc()
        code = 1
    if code:
        try:
            input("\nPress Enter to close this window...")
        except EOFError:
            pass
    return code


if __name__ == "__main__":
    sys.exit(run())
