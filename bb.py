#!/usr/bin/env python3
"""Макетки p-bit. Запуск из любой папки:  python3 tools/breadboard/bb.py serve --open
Подробности: tools/breadboard/README.md"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bbkit import deps  # noqa: E402

deps.ensure(str(Path(__file__).resolve()), sys.argv[1:])   # numpy и др. ставятся сами при первом запуске
from bbkit.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
