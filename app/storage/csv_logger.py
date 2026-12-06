"""CSV persistence."""

import csv
import os


def _append_csv(path: str, header: list, rows: list):
    """Appends rows to a CSV file."""
    file_exists = os.path.isfile(path)
    with open(path, mode="a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if not file_exists:
            writer.writerow(header)
        writer.writerows(rows)
