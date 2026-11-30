"""Entry script of the PyInstaller builds (Windows .exe, macOS .app); see poundsad.spec.

Same as ``python -m soundboard``. Kept outside the package so PyInstaller analyses
``soundboard`` as a normal package (relative imports, ``__file__`` next to ``locales/``).
"""
import multiprocessing
import os
import sys


def _fix_std_streams() -> None:
    # A windowed build (no console) starts with sys.stdout/sys.stderr set to None: anything
    # writing to them directly (sys.stderr.write, logging, faulthandler) would fail.
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))


if __name__ == "__main__":
    # The app does not use multiprocessing, but a frozen app must call this first if any
    # library ever does (otherwise a child process would start a second PoundSad).
    multiprocessing.freeze_support()
    _fix_std_streams()
    from soundboard.app import main

    raise SystemExit(main())
