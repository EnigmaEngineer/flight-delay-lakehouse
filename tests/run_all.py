"""Run every check. One entry point, by hand and for the mutation pass.

`python3 -m pytest -q` from the repository root does the same thing. This exists so
anything driving the repository has a single command to call without knowing which test
framework sits underneath. The mutation harness needs it, because that harness invokes a
runner by path rather than guessing at a framework.

The whole suite is the oracle here and it can stay that way while it is this cheap. It
runs in well under a second, so a pass does not need a scoped oracle, and a scoped oracle
would report a mutant killed by an unnamed file as a survivor. Revisit if the suite grows
past a few seconds.
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def main():
    import pytest

    return pytest.main(["-q", "-p", "no:cacheprovider", os.path.join(ROOT, "tests")])


if __name__ == "__main__":
    raise SystemExit(main())
