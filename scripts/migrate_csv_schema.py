"""Migrate every per-server CSV to the current canonical header.

Walks ``<data_root>/<server>/<year>/*.csv`` and delegates each rewrite
to ``src.fetchers.common.upgrade_csv_header`` so the strict prefix-safety
rule applies uniformly — legacy files with renamed columns (e.g. arXiv
2024's ``Weekday`` vs current ``ISOWeek``) are left alone. Headers stay
in lockstep with ``src/app.py`` ``_BIORXIV_HEADER`` / ``_ARXIV_HEADER``.

Idempotent. Safe to re-run.

Usage:
    python -m scripts.migrate_csv_schema [data_root]   # from the repo root; default: data
"""

import sys
from pathlib import Path

from src.fetchers.common import rename_arxiv_columns, upgrade_csv_header

_BIORXIV = ["Date", "ISOWeek", "DOI", "Version", "Category", "Title", "Authors", "Abstract"]
_ARXIV = [
    "Date",
    "ISOWeek",
    "Updated",
    "DOI",
    "Version",
    "Title",
    "Category",
    "Authors",
    "Abstract",
]
_HEADERS = {"biorxiv": _BIORXIV, "medrxiv": _BIORXIV, "arxiv": _ARXIV}


def main(data_root: str = "data") -> int:
    """Return the number of CSV files actually upgraded."""
    root = Path(data_root)
    if not root.is_dir():
        print(f"data root not found: {root}", file=sys.stderr)
        return 0
    upgraded = 0
    for server_dir in sorted(root.iterdir()):
        if not server_dir.is_dir() or server_dir.name not in _HEADERS:
            continue
        header = _HEADERS[server_dir.name]
        for year_dir in sorted(server_dir.iterdir()):
            if not year_dir.is_dir() or not year_dir.name.isdigit():
                continue
            for csv_path in sorted(year_dir.glob("*.csv")):
                renamed = server_dir.name == "arxiv" and rename_arxiv_columns(str(csv_path))
                if upgrade_csv_header(str(csv_path), header) or renamed:
                    upgraded += 1
                    print(f"upgraded {csv_path}")
    print(f"upgraded {upgraded} CSV file(s) under {root}", file=sys.stderr)
    return upgraded


if __name__ == "__main__":
    sys.exit(0 if main(sys.argv[1] if len(sys.argv) > 1 else "data") >= 0 else 1)
