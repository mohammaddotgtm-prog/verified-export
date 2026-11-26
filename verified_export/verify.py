"""Streaming verification: one pass over the stored pages, counters and capped example lists, never all rows in memory.

Layer 1 (completeness) asks "did we get everything, exactly once, from a dataset that held still?".
Layer 2 (integrity) asks "is every value plausibly the value for its row and column?".
Any FAIL means the CSV is not published."""
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from . import rawbytes
from .schema import REL, UNSURE, ColumnSpec, dominant, generic_problems, signature, validator

KEEP = 10                    # examples kept per check
MANY_PAGES, MANY_CELLS = 3, 10
NO_SPEC = ColumnSpec()


@dataclass
class Check:
    name: str
    layer: int
    status: str              # PASS | WARN | FAIL
    detail: str
    count: int = 0
    examples: list = field(default_factory=list)

    def as_dict(self):
        return {"name": self.name, "layer": self.layer, "status": self.status, "detail": self.detail, "count": self.count,
                "examples": self.examples}


class Bag:
    """A problem counter that keeps only the first few examples."""

    def __init__(self):
        self.count, self.examples = 0, []

    def add(self, s):
        self.count += 1
        if len(self.examples) < KEEP:
            self.examples.append(s)

    def __bool__(self):
        return self.count > 0


def judged(name, layer, bag, ok_detail, bad_detail=None, warn=False):
    if not bag:
        return Check(name, layer, "PASS", ok_detail)
    return Check(name, layer, "WARN" if warn else "FAIL", bad_detail or ok_detail, bag.count, bag.examples)


def time_keys(provider, page):
    """Columns that change with the calendar: declared time_relative, or more than half of page 1's cells are time wording."""
    out = set()
    for c in page.columns:
        spec = provider.schema.get(c.key, NO_SPEC)
        vals = [r.cells.get(c.key, "") for r in page.rows]
        if spec.time_relative or (vals and sum(1 for v in vals if REL.search(v)) > len(vals) / 2):
            out.add(c.key)
    return out


def compare_pages(a, b, ignore):
    """Cell-by-cell differences between two reads of the same page -> ["row id [column]: 'x' vs 'y'"]."""
    out = []
    if [c.key for c in a.columns] != [c.key for c in b.columns]:
        return ["columns differ"]
    if [r.id for r in a.rows] != [r.id for r in b.rows]:
        return [f"row ids differ ({len(a.rows)} vs {len(b.rows)} rows)"]
    for ra, rb in zip(a.rows, b.rows):
        for c in a.columns:
            if c.key not in ignore and ra.cells.get(c.key) != rb.cells.get(c.key):
                out.append(f"row {ra.id} [{c.label}]: {ra.cells.get(c.key, '')[:50]!r} vs {rb.cells.get(c.key, '')[:50]!r}")
    return out


def locate_byte_issues(provider, raw, page):
    """-> ({(row_index, key) | ("header", key): [issue]}, issues, unlocated_count). Each replacement character is traced
    to the cell it landed in by parsing a copy of the page where every replacement is a unique marker character."""
    text, issues = rawbytes.decode(raw)
    if not issues:
        return {}, [], 0
    marked = rawbytes.marked_text(raw)
    found = defaultdict(list)
    if marked is not None:
        try:
            mp = provider.parse_page(marked)
        except Exception:
            mp = None
        if mp is not None and len(mp.rows) == len(page.rows):
            for c in mp.columns:
                for ch in c.label:
                    if (k := rawbytes.issue_index(ch)) is not None and k < len(issues):
                        found[("header", c.key)].append(issues[k])
            for i, r in enumerate(mp.rows):
                for key, v in r.cells.items():
                    for ch in v:
                        if (k := rawbytes.issue_index(ch)) is not None and k < len(issues):
                            found[(i, key)].append(issues[k])
    located = sum(len(v) for v in found.values())
    return dict(found), issues, len(issues) - located


class Scan:
    """Feed every page in order with `page()`, then call `finish()`."""

    def __init__(self, provider, first, sink):
        self.p, self.first, self.sink = provider, first, sink
        self.keys = [c.key for c in first.columns]
        self.labels = {c.key: c.label for c in first.columns}
        self.specs = {k: provider.schema.get(k, NO_SPEC) for k in self.keys}
        self.fns = {k: validator(s) for k, s in self.specs.items()}
        self.ids = set()
        self.unique_seen = {k: {} for k, s in self.specs.items() if s.unique}
        self.collected = 0
        self.pages_seen = []
        self.sig_page = {}                            # page -> {key: Counter}
        self.sig_all = defaultdict(Counter)
        self.bytes_pages, self.byte_cells = set(), 0
        b = self.b = defaultdict(Bag)

    def page(self, n, pg, byte_issues=None, unlocated=0):
        b, f, byte_issues = self.b, self.first, byte_issues or {}
        self.pages_seen.append(n)
        meta = (pg.dataset_id, pg.total, pg.pages, pg.per_page, pg.page)
        want = (f.dataset_id, f.total, f.pages, f.per_page, n)
        if meta != want:
            b["pager"].add(f"page {n}: dataset/total/pages/per-page/page = {meta}, expected {want}")
        expected = f.per_page if n < f.pages else f.total - f.per_page * (f.pages - 1)
        if len(pg.rows) != expected:
            b["counts"].add(f"page {n}: {len(pg.rows)} rows, expected {expected}")
        if [c.key for c in pg.columns] != self.keys or [c.label for c in pg.columns] != [self.labels[k] for k in self.keys]:
            b["columns"].add(f"page {n}: columns {[c.label for c in pg.columns][:6]}… differ from page 1")
        sig = self.sig_page[n] = defaultdict(Counter)

        for where, iss in byte_issues.items():
            self.bytes_pages.add(n)
            i, key = where
            label = self.labels.get(key, key)
            spec = self.specs.get(key, NO_SPEC)
            fatal = i == "header" or spec.identifying or key == self.p.id_column
            what = (f"page {n} header '{label}'" if i == "header" else
                    f"page {n} row {i + 1} id {pg.rows[i].id} column '{label}'")
            for issue in iss:
                self.byte_cells += 1
                (b["bytes_fatal"] if fatal else b["bytes_warn"]).add(
                    f"{what}: {'invalid byte(s) ' + issue['hex'].upper() if issue['kind'] == 'invalid' else 'literal U+FFFD sent by the server'}")
        if unlocated:
            b["bytes_warn"].add(f"page {n}: {unlocated} replacement character(s) outside any cell")

        for i, r in enumerate(pg.rows):
            self.collected += 1
            if r.id in self.ids:
                b["dup_ids"].add(f"page {n} row {i + 1}: id {r.id} seen before")
            self.ids.add(r.id)
            if not r.id or any(x != r.id for x in r.id_evidence):
                b["row_ids"].add(f"page {n} row {i + 1}: id {r.id!r} but the row also refers to {sorted(r.id_evidence)}")
            if self.p.id_column and r.cells.get(self.p.id_column, r.id) != r.id:
                b["row_ids"].add(f"page {n} row {i + 1}: id {r.id!r} but column '{self.labels.get(self.p.id_column)}' "
                                 f"shows {r.cells.get(self.p.id_column)!r}")
            if list(r.cells) != self.keys:
                b["cells"].add(f"page {n} row {i + 1} id {r.id}: cells {list(r.cells)[:6]}… not one per column in header order")
            for key in self.keys:
                v = r.cells.get(key, "")
                spec, fn, label = self.specs[key], self.fns[key], self.labels[key]
                where = f"page {n} row {i + 1} id {r.id} [{label}]"
                sig[key][signature(v)] += 1
                if v == "":
                    if spec.required:
                        b["required"].add(f"{where}: blank")
                    continue
                if fn and (msg := fn(v)):
                    (b["uncertain"] if msg.startswith(UNSURE) else b["formats"]).add(f"{where}: {msg} ({v[:60]!r})")
                probs = generic_problems(v, spec.multiline)
                if "encoding junk" in probs and (i, key) in byte_issues and not generic_problems(v.replace("�", ""), True):
                    probs.remove("encoding junk")     # backed by bytes the server really sent: judged by invalid_bytes
                if probs:
                    b["junk"].add(f"{where}: {', '.join(probs)} ({v[:60]!r})")
                if key in self.unique_seen:
                    if v in self.unique_seen[key]:
                        b["unique"].add(f"{where}: {v!r} also in row id {self.unique_seen[key][v]}")
                    else:
                        self.unique_seen[key][v] = r.id
            self.sink.write(n, i, r)
        for key, c in sig.items():
            self.sig_all[key].update(c)

    def _type_consistency(self):
        """A column whose value type on one page differs from the rest of the dataset. One column on a page: warn
        (sorting can cluster values). Two or more columns switching type on the same page: fail (a shifted row/column)."""
        warn, fail = Bag(), Bag()
        for n, cols in self.sig_page.items():
            switched = []
            for key, c in cols.items():
                g_sig, g_share = dominant(self.sig_all[key] - c)     # the rest of the dataset, without this page
                p_sig, p_share = dominant(c)
                nonempty = sum(v for s, v in c.items() if s != "empty")
                if g_sig and p_sig and p_sig != g_sig and g_share >= 0.8 and p_share >= 0.5 and nonempty >= 3:
                    switched.append(f"{self.labels[key]}: mostly {p_sig} here, {g_sig} elsewhere")
            if len(switched) >= 2:
                fail.add(f"page {n}: {'; '.join(switched)}")
            elif switched:
                warn.add(f"page {n}: {switched[0]}")
        return warn, fail

    def finish(self, x):
        """x: what the engine observed outside the scan (missing pages, settings, end re-read, double pass, details,
        round trip). Returns the full check list."""
        b, f = self.b, self.first
        miss = Bag()
        for n in x.get("missing_pages", []):
            miss.add(f"page {n} was not fetched or failed its hash check")
        cap = Bag()
        if f.total_capped:
            cap.add(f"the source shows a capped total ({f.total}+): the full dataset is not reachable this way")
        total = Bag()
        if self.collected != f.total:
            total.add(f"{self.collected} rows collected, the source says {f.total}")
        settings = Bag()
        for s in x.get("settings_changes", []):
            settings.add(s)
        end = Bag()
        for s in x.get("end_changes", []):
            end.add(s)
        dp = Bag()
        for s in x.get("double_pass_diffs", []):
            dp.add(s)
        rt = Bag()
        for s in x.get("roundtrip", []):
            rt.add(s)
        det_bad, det_inc, det_n = Bag(), 0, 0
        for row_id, key, verdict, detail in x.get("details", []):
            det_n += 1
            if verdict == "mismatch":
                det_bad.add(f"id {row_id} [{self.labels.get(key, key)}]: {detail}")
            elif verdict == "inconclusive":
                det_inc += 1
        bytes_fatal = Bag()
        for e in b["bytes_fatal"].examples:
            bytes_fatal.add(e)
        bytes_fatal.count = b["bytes_fatal"].count
        if len(self.bytes_pages) > MANY_PAGES or self.byte_cells > MANY_CELLS:
            bytes_fatal.add(f"invalid bytes on {len(self.bytes_pages)} pages / {self.byte_cells} cells: too widespread to trust")
        tw, tf = self._type_consistency()
        dp_detail = x.get("double_pass_note", "every page read twice and compared")
        return [
            judged("no_result_cap", 1, cap, "the total is exact (not capped)"),
            judged("all_pages_fetched", 1, miss, f"pages 1..{f.pages} all stored and hash-verified"),
            judged("pager_and_totals_consistent", 1, b["pager"], "dataset id, total, page count and page size identical on every page"),
            judged("rows_per_page_counts", 1, b["counts"], f"every page has {f.per_page} rows (last page: the remainder)"),
            judged("rows_equal_displayed_total", 1, total, f"{self.collected} rows = total shown ({f.total})"),
            judged("unique_row_ids", 1, b["dup_ids"], "no row id appears twice"),
            judged("columns_stable_and_every_cell_present", 1, b["columns"] if b["columns"] else b["cells"],
                   "same columns on every page; one cell per column in every row"),
            judged("settings_unchanged", 1, settings, x.get("settings_note", "settings snapshot identical before and after")),
            judged("total_and_page1_unchanged_at_end", 1, end, "page 1 re-read at the end: identical apart from time wording"),
            judged("double_pass_agreement", 1, dp, dp_detail),
            judged("invalid_bytes", 1, bytes_fatal if bytes_fatal else b["bytes_warn"],
                   "every response is valid UTF-8", "replacement characters in the data", warn=not bytes_fatal),
            judged("csv_roundtrip_matches_parsed", 1, rt, "the CSV read back by an independent reader matches every parsed cell"),
            judged("row_id_consistency", 2, b["row_ids"], "each row's id agrees with every other reference to it in the row"),
            judged("required_values_present", 2, b["required"], "no required cell is blank"),
            judged("column_formats", 2, b["formats"], "every declared column's values have the declared format"),
            judged("column_formats_uncertain", 2, b["uncertain"], "no unusual-but-plausible formats", warn=True),
            judged("no_junk_in_cells", 2, b["junk"], "no HTML/JSON fragments, mojibake, control characters, truncation or template leaks"),
            judged("unique_values", 2, b["unique"], "columns declared unique have no repeated value"),
            judged("column_type_consistency", 2, tf if tf else tw, "every column holds the same kind of value on every page",
                   warn=not tf),
            judged("detail_crosscheck", 2, det_bad,
                   x.get("details_note", f"{det_n} comparisons with detail records agree ({det_inc} inconclusive)")),
        ]
