"""ci_browser_tests.py (v5.51) — one share of the browser tests, for CI.

They were most of a 25-minute run with a 30-minute limit. ci.yml runs this
as several jobs side by side; the other tests stay in one process, in a job
that has no browser and so skips these.

    python3 ci_browser_tests.py 2 4        # the second share of four
"""
import re
import sys
import unittest
from pathlib import Path

from test_time_travel import BROWSER_MODULES

HERE = Path(__file__).resolve().parent


def browser_files() -> set:
    """Every test file that opens a browser, itself or through another."""
    text = {p.stem: p.read_text(encoding="utf-8") for p in HERE.glob("test_*.py")}
    found = {n for n, s in text.items() if "sync_playwright" in s}
    while True:
        more = {n for n, s in text.items() if any(re.search(rf"^import {f}\b", s, re.M) for f in found)}
        if more <= found:
            return found
        found |= more


def share(which: int, of: int) -> list:
    names = []
    for module in sorted(BROWSER_MODULES):
        for suite in unittest.defaultTestLoader.loadTestsFromName(module):
            names += [t.id() for t in suite]
    return sorted(names)[which - 1::of]


def main() -> int:
    which, of = int(sys.argv[1]), int(sys.argv[2])
    if browser_files() != BROWSER_MODULES:
        print(f"BROWSER_MODULES in test_time_travel.py should be {sorted(browser_files())}")
        return 1
    for module in ("test_frame_render", "test_hf_render"):
        why = __import__(module)._why_skip()
        if why:                 # a skipped share would be a green one
            print(f"{module} cannot run here: {why}")
            return 1
    suite = unittest.defaultTestLoader.loadTestsFromNames(share(which, of))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() and result.testsRun else 1


if __name__ == "__main__":
    raise SystemExit(main())
