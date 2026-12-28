"""pytest configuration - ensure the project root is importable."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# config.py parses sys.argv when it is first imported, and pytest's own
# arguments would make it exit.  With this any test file can be run alone.
_argv, sys.argv = sys.argv, ["internets"]
try:
    import config  # noqa: E402, F401
except SystemExit:
    pass   # no config.ini yet: the tests that need it say so
finally:
    sys.argv = _argv
