# -*- coding: utf-8 -*-
"""python -s -B manage.py <command> ... -- the project's single entry point (rawlayer/cli.py)."""
import sys

from rawlayer.cli import main

if __name__ == "__main__":
    sys.exit(main())
