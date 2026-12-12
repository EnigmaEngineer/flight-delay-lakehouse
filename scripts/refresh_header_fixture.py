"""Rewrites the committed header fixture from a landed archive.

The fixture exists because landing/ is gitignored, so a test that reads the real
archive does not run in CI and is not a gate. This is the one command that regenerates
it, so the committed copy is never typed by hand.

    python3 scripts/refresh_header_fixture.py

tests/test_bronze.py compares the committed copy against the landed archive whenever
the archive is present, which is how drift gets caught on this machine.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from flightdelay.schema_probe import read_header  # noqa: E402

ARCHIVE = ROOT / "landing" / "raw" / "bts_ontime" / "year=2026" / "month=09" / "2026_9.zip"
FIXTURE = ROOT / "tests" / "data" / "ontime-header-2026-09.json"


def main() -> int:
    if not ARCHIVE.is_file():
        print(f"{ARCHIVE} is not landed")
        return 2
    header = read_header(ARCHIVE)
    # JSON rather than one name per line. The feed's last column name is the empty
    # string and a line based file cannot say that unambiguously.
    FIXTURE.write_text(json.dumps(header, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {len(header)} columns to {FIXTURE.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
