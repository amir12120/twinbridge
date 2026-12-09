"""Entry point for `python3 -m tb` and the `amir` command."""

from __future__ import annotations

import sys

from tb.cli import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
