"""Entry point used by the install scripts.

Running this file (instead of `python -m dupefind`) keeps the current folder
off the import path, so a file named dupefind.py in the folder being scanned
can never shadow the real package.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))

from dupefind.cli import main  # noqa: E402

sys.exit(main())
