"""The one place the storage layout is written down.

Two tools need these names. The landing client writes into them and the Terraform
creates them as containers on the storage account. Nothing joins two tools by itself,
so tests/test_terraform.py reads the configuration and compares it against this module.

The local landing root is a stand in for the ADLS account. Same relative paths, so the
only thing that changes when a subscription appears is the scheme and the account host.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

# Medallion containers. Raw holds the publisher's file exactly as it arrived and is
# never written to twice. Bronze holds what Auto Loader will read, which has to be a
# format Auto Loader can open, so the raw archive is expanded into it.
#
# The list lives in config/containers.json because the Terraform reads the same file.
# Two hand written copies of it would be two places to forget, and the thing that goes
# wrong is data landing at a path the external locations do not cover.
CONTAINER_CONFIG = Path(__file__).resolve().parents[1] / "config" / "containers.json"

CONTAINERS = tuple(json.loads(CONTAINER_CONFIG.read_text(encoding="utf-8")))

@dataclass(frozen=True)
class LandedPath:
    """Where one month of one dataset lives, as a container plus a key."""

    container: str
    key: str

    def as_abfss(self, account: str, filesystem_suffix: str = "dfs.core.windows.net") -> str:
        return f"abfss://{self.container}@{account}.{filesystem_suffix}/{self.key}"

    def as_local(self, root: Path) -> Path:
        return Path(root) / self.container / self.key


def raw_archive(dataset: str, year: int, month: int, filename: str) -> LandedPath:
    """Key for the publisher's archive as delivered.

    Hive style partition names on the prefix because every reader here understands
    them and the month is the only thing anybody filters on at this layer.
    """
    return LandedPath("raw", f"{dataset}/year={year}/month={month:02d}/{filename}")
