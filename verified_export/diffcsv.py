"""Determinism diff: compare two exports of the same dataset, ignoring only columns that legitimately change with the
calendar: any column where over half the cells (both files together) are time wording ("3 days ago", "today"), plus
any column named in `time_columns`. Every other column is compared cell by cell, exactly."""
import csv
from pathlib import Path

from .schema import REL

MOSTLY = 0.5


def time_columns(header, *bodies, named=()):
    out = []
    for i, h in enumerate(header):
        cells = [r[i] for body in bodies for r in body if i < len(r)]
        if h in named or (cells and sum(1 for v in cells if REL.search(v)) > MOSTLY * len(cells)):
            out.append(h)
    return out


def _read(p):
    with Path(p).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.reader(f))


def diff(a, b, named=()):
    """-> (identical, ignored_columns, problems)"""
    ra, rb = _read(a), _read(b)
    if not ra or not rb or ra[0] != rb[0]:
        return False, [], [f"headers differ: {ra[:1]} vs {rb[:1]}"]
    skip = time_columns(ra[0], ra[1:], rb[1:], named=named)
    keep = [i for i, h in enumerate(ra[0]) if h not in skip]
    probs = []
    if len(ra) != len(rb):
        probs.append(f"row counts differ: {len(ra) - 1} vs {len(rb) - 1}")
    for n, (x, y) in enumerate(zip(ra[1:], rb[1:]), 1):
        if len(x) != len(y):
            probs.append(f"row {n}: {len(x)} cells vs {len(y)} cells")
        for i in keep:
            vx, vy = (x[i] if i < len(x) else "<missing>"), (y[i] if i < len(y) else "<missing>")
            if vx != vy:
                probs.append(f"row {n} [{ra[0][i]}]: {vx!r} vs {vy!r}")
    return not probs, skip, probs
