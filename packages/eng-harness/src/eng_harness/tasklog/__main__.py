"""Module entry point: `python -m eng_harness.tasklog` (spec 0015 section 4.5.1)."""

import sys

from eng_harness.tasklog._cli import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
