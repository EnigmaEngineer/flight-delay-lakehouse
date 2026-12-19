"""Validate databricks.yml against the Databricks CLI's own published JSON schema.

    python scripts/check_bundle.py

Needs the `databricks` CLI on PATH, because the schema comes from
`databricks bundle schema` rather than from a copy committed here. A committed copy
would be a snapshot of one CLI version and the thing it is meant to catch is a bundle
that a newer CLI refuses.

This is not `databricks bundle validate`. That command resolves authentication before
it says anything about the bundle, so it needs a reachable workspace and there is none.
Schema validation needs neither, which makes it the half that can run today.

WHAT IT CANNOT CATCH, measured on 2026-12-19 by feeding it documents it should refuse:

    mode: produciton        accepted. config.Mode is {"type": "string"}, no enumeration
    no bundle block         accepted. nothing at the top level is required

It does catch a wrong type and an unknown key. tests/test_bundle.py covers the wrong
values, and that is the division of labour between the two.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = ROOT / "databricks.yml"


def main() -> int:
    try:
        import yaml
    except ImportError:
        print("PyYAML is not installed. It is in requirements.txt.")
        return 2
    try:
        import jsonschema
    except ImportError:
        print("jsonschema is not installed, so only the parse happened.")
        jsonschema = None

    try:
        emitted = subprocess.run(
            ["databricks", "bundle", "schema"],
            capture_output=True,
            text=True,
            timeout=120,
            check=True,
        )
    except FileNotFoundError:
        print("the databricks CLI is not on PATH, so the schema could not be fetched.")
        return 2
    except subprocess.CalledProcessError as exc:
        print(f"databricks bundle schema failed: {exc.stderr[:400]}")
        return 2

    schema = json.loads(emitted.stdout)
    document = yaml.safe_load(BUNDLE.read_text(encoding="utf-8"))
    print(f"bundle: {BUNDLE.name}, schema keys: {len(schema.get('$defs', {}))}")

    if jsonschema is None:
        return 0

    validator = jsonschema.validators.validator_for(schema)(schema)
    errors = sorted(validator.iter_errors(document), key=lambda e: list(e.path))
    for error in errors:
        print(f"  {'/'.join(str(p) for p in error.path)}: {error.message[:200]}")
    print(f"{len(errors)} schema error(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
