#!/usr/bin/env python3
"""WiseWiki launcher: `python wisewiki.py <command>` from a checkout. The code lives in the wisewiki/ package."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from wisewiki.cli import main  # noqa: E402

if __name__ == "__main__":
    main()
