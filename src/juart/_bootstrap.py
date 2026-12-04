"""Private isolated entry point for project-owned hardware helpers only."""

import os
import runpy
import sys
from pathlib import Path

_MODULES = {
    "juart._memory_child",
    "juart.backends._quartus_worker",
    "juart.backends._macos_worker",
    "juart.backends._macos_memory",
}


def main() -> None:
    args = sys.argv[1:]
    if (
        not sys.flags.isolated
        or not sys.flags.no_site
        or len(args) < 3
        or args[0] not in _MODULES
        or args[2] != "--"
    ):
        raise SystemExit("Invalid private isolated helper arguments.")
    module, lease = args[0], int(args[1])
    # Keep the worker's copy open until Python exits, but never let vendor
    # subprocesses/daemons inherit it. Do this before importing any worker code.
    if sys.platform == "win32":
        os.set_handle_inheritable(lease, False)
    else:
        os.set_inheritable(lease, False)
    # -I -S excludes CWD, PYTHONPATH, user sites, .pth and sitecustomize. Add only
    # this installation, deriving its location from this trusted script itself.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    sys.argv = [module, *args[3:]]
    runpy.run_module(module, run_name="__main__")


if __name__ == "__main__":
    main()
