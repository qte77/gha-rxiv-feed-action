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

import csv
import sys
from pathlib import Path

from src.fetchers.common import _write_csv_row, upgrade_csv_header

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


_ARXIV_RENAMES = {"Published": "Date", "ID": "DOI", "Categories": "Category"}


def rename_arxiv_columns(csv_path: Path) -> bool:
    """Rename arXiv ``Published``/``ID``/``Categories`` to ``Date``/``DOI``/``Category`` (#107).

    ``Date`` keeps the first 10 characters of ``Published``. Only files whose
    column 1 is ``ISOWeek`` are touched; the legacy ``Weekday`` files keep their
    own schema. Returns False when nothing changed, so a re-run is a no-op.
    """
    with open(csv_path, newline="", encoding="UTF8") as f:
        rows = list(csv.reader(f))
    if not rows or rows[0][:2] != ["Published", "ISOWeek"]:
        return False
    rows[0] = [_ARXIV_RENAMES.get(c, c) for c in rows[0]]
    for row in rows[1:]:
        row[0] = row[0][:10]
    with open(csv_path, "w", newline="", encoding="UTF8") as f:
        for row in rows:
            _write_csv_row(f, row)
    return True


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
                renamed = server_dir.name == "arxiv" and rename_arxiv_columns(csv_path)
                if upgrade_csv_header(str(csv_path), header) or renamed:
                    upgraded += 1
                    print(f"upgraded {csv_path}")
    print(f"upgraded {upgraded} CSV file(s) under {root}", file=sys.stderr)
    return upgraded


if __name__ == "__main__":
    sys.exit(0 if main(sys.argv[1] if len(sys.argv) > 1 else "data") >= 0 else 1)
