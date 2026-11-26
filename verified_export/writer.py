"""CSV and report files. Never overwrites: every output name is reserved with exclusive-create.

CSV safety: a spreadsheet may run a cell that starts with = + - @ (or a tab or carriage return) as a formula, and the
cells come from a source we do not control. With csv_safe (the default) such a cell is written with a leading apostrophe.
Plain numbers such as -5 or +1.5 are left alone. A value that already starts with apostrophes before such a character gets
one more, so the step is exactly reversible: roundtrip.unprotect() undoes it, and the round-trip check compares the
original values."""
import csv
import json
import re
from pathlib import Path

from .roundtrip import fingerprint


_FORMULA_START = "=+-@\t\r"
_PLAIN_NUMBER = re.compile(r"[+-]?\d[\d,]*(\.\d+)?")
_QUOTES = re.compile(r"'*")


def protect(value: str) -> str:
    """The value as it is written when csv_safe is on."""
    n = _QUOTES.match(value).end()
    if value[n:n + 1] and value[n] in _FORMULA_START and not (n == 0 and _PLAIN_NUMBER.fullmatch(value)):
        return "'" + value
    return value


def slug(name):
    return re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-").lower()[:40] or "dataset"


def reserve(folder: Path, stem: str, suffix: str) -> Path:
    """Create an empty file whose name did not exist before, and return its path."""
    folder.mkdir(parents=True, exist_ok=True)
    n = 0
    while True:
        p = folder / f"{stem}{'' if n == 0 else f'_{n}'}{suffix}"
        try:
            p.open("x").close()
            return p
        except FileExistsError:
            n += 1


def headers(columns):
    """Header text as the source shows it; two columns with the same label are told apart by their key."""
    seen = {}
    for c in columns:
        seen[c.label] = seen.get(c.label, 0) + 1
    return [c.label if seen[c.label] == 1 else f"{c.label} [{c.key}]" for c in columns]


class StreamingCsv:
    """Writes the export row by row while it is verified (memory stays flat). The file lives in the run's raw folder and
    is moved into the output folder only when every check has passed; otherwise it is deleted. A trace file maps each CSV
    row to the stored page it came from. Per row, a fingerprint of the parsed values is kept for the round-trip check."""

    def __init__(self, csv_path: Path, trace_path: Path, columns, csv_safe=True):
        self.path, self.columns, self.csv_safe = csv_path, columns, csv_safe
        self._safe = protect if csv_safe else (lambda v: v)
        self._f = csv_path.open("w", encoding="utf-8-sig", newline="")
        self._w = csv.writer(self._f, lineterminator="\r\n")
        self._w.writerow([self._safe(h) for h in headers(columns)])
        self._t = trace_path.open("w", encoding="utf-8", newline="")
        self._tw = csv.writer(self._t, lineterminator="\r\n")
        self._tw.writerow(["csv_row", "row_id", "page", "row_in_page", "source_file"])
        self.fps, self.where = [], []

    def write(self, page, i, row):
        vals = [row.cells.get(c.key, "") for c in self.columns]
        self._w.writerow([self._safe(v) for v in vals])
        self.fps.append(fingerprint(vals))                # of the original values: the round trip must give them back
        self.where.append((page, i))
        self._tw.writerow([len(self.fps), self._safe(row.id), page, i + 1, f"pages/page_{page:04d}.html"])

    def close(self):
        self._f.close()
        self._t.close()


INDEX_FIELDS = ["finished_at", "run_id", "provider", "label", "dataset", "dataset_id", "rows_expected", "rows_collected",
                "status", "warnings", "csv", "report"]


def append_index(out_dir: Path, row: dict, csv_safe=True):
    """<output>/exports_index.csv: one line per run, appended, never rewritten. The dataset name comes from the source,
    so it gets the same formula protection as the data."""
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / "exports_index.csv"
    new = not p.exists()
    with p.open("a", encoding="utf-8-sig" if new else "utf-8", errors="backslashreplace", newline="") as f:
        w = csv.writer(f, lineterminator="\r\n")
        if new:
            w.writerow(INDEX_FIELDS)
        w.writerow([protect(str(row.get(k, ""))) if csv_safe else row.get(k, "") for k in INDEX_FIELDS])
    return p


def write_text(path: Path, text: str):
    """UTF-8, but a lone surrogate a hostile source smuggled in is written as \\udXXX instead of aborting the report."""
    with path.open("w", encoding="utf-8", errors="backslashreplace", newline="") as f:
        f.write(text)


def write_json(path: Path, obj):
    write_text(path, json.dumps(obj, indent=2, ensure_ascii=False, default=str))


def render_md(rep):
    L = [f"# Export report: {rep['status']}", "",
         f"- Dataset: **{rep['dataset'].get('name', '?')}** (id {rep['dataset'].get('id', '?')}), provider `{rep['provider']}`",
         f"- Run: `{rep['run_id']}`, started {rep.get('started_at')}, runtime {rep.get('runtime_s')} s",
         f"- Rows expected: {rep.get('expected_total')}, collected: {rep.get('collected')}, pages: {rep.get('pages')} x {rep.get('per_page')}",
         f"- Requests: {rep.get('requests')}, blocks: {len(rep.get('blocks', []))}"]
    if rep.get("csv"):
        L.append(f"- CSV: `{rep['csv']}` (sha256 `{rep.get('csv_sha256', '')[:16]}…`)")
    if rep.get("summary"):
        L += ["", "```", rep["summary"], "```"]
    L += ["", "## Columns", ""] + [f"{i}. {c['label']} (`{c['key']}`)" for i, c in enumerate(rep.get("columns", []), 1)]
    L += ["", "## Checks", "", "| Result | Layer | Check | Detail | Problems |", "|---|---|---|---|---|"]
    for c in rep.get("checks", []):
        L.append(f"| {c['status']} | {c['layer']} | {c['name']} | {c['detail'].replace('|', '/')[:200]} | {c['count']} |")
    bad = [c for c in rep.get("checks", []) if c["status"] in ("FAIL", "WARN") and c["examples"]]
    if bad:
        L += ["", "## Problems (first examples)", ""]
        for c in bad:
            L += [f"### {c['status']}: {c['name']}"] + [f"- {e}" for e in c["examples"]] + [""]
    return "\n".join(L) + "\n"
