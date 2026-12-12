import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

REPO = Path(__file__).resolve().parents[1]

#: The feed's committed header. Extracted from the 2026-09 archive by
#: scripts/refresh_header_fixture.py rather than typed, and committed because
#: landing/ is gitignored and a check that reads it does not run in CI.
HEADER_FIXTURE = REPO / "tests" / "data" / "ontime-header-2026-09.json"

LANDED_ARCHIVE = (
    REPO / "landing" / "raw" / "bts_ontime" / "year=2026" / "month=09" / "2026_9.zip"
)


def feed_header():
    return json.loads(HEADER_FIXTURE.read_text(encoding="utf-8"))
