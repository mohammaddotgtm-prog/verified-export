"""CSV round trip: read the written (not yet published) CSV back with a reader that shares no code with the writer, and
compare every cell with the value the parser produced. Any difference fails the run, so no CSV is published.

The writer (writer.StreamingCsv) keeps one 16-byte fingerprint per row of the parsed values, so memory stays flat; when a
row's fingerprint differs, the row is re-parsed from its stored page to name the exact cell."""
import hashlib
import re

_QUOTED = re.compile(r'"((?:[^"]|"")*)"')
_PLAIN = re.compile(r'[^,"\r\n]*')


_PROTECTED = re.compile(r"'+[=+\-@\t\r]")


def unprotect(cell):
    """Undo writer.protect(): drop one leading apostrophe from a cell that starts with apostrophes and then a formula
    character. (Written separately from the writer on purpose: the round trip must not trust the code it checks.)"""
    return cell[1:] if _PROTECTED.match(cell) else cell


_NUMBER = re.compile(r"[+-]?\d[\d,]*(\.\d+)?")


def runnable(cell):
    """True if a spreadsheet could run the cell as a formula (a plain number does not count)."""
    return cell[:1] in ("=", "+", "-", "@", "\t", "\r") and not _NUMBER.fullmatch(cell)


def fingerprint(values):
    h = hashlib.blake2b(digest_size=16)
    for v in values:
        b = v.encode("utf-8", "surrogatepass")
        h.update(len(b).to_bytes(8, "little"))
        h.update(b)
    return h.digest()


class CsvFormatError(Exception):
    pass


def _record(text, lineno):
    """One RFC 4180 record (without its CRLF) -> list of fields."""
    out, pos, n = [], 0, len(text)
    while True:
        if pos < n and text[pos] == '"':
            m = _QUOTED.match(text, pos)
            if not m:
                raise CsvFormatError(f"line {lineno}: unterminated quoted field")
            out.append(m.group(1).replace('""', '"'))
        else:
            m = _PLAIN.match(text, pos)
            out.append(m.group(0))
        pos = m.end()
        if pos == n:
            return out
        if text[pos] != ",":
            raise CsvFormatError(f"line {lineno}: unexpected {text[pos]!r} after a field")
        pos += 1


def records(path):
    """Yield the CSV's records. Strict: UTF-8 with BOM, CRLF line ends, RFC 4180 quoting; anything else raises."""
    with open(path, "rb") as f:
        data = f.read(3)
        if data != b"\xef\xbb\xbf":
            raise CsvFormatError("file does not start with the UTF-8 BOM")
        buf, lineno, quotes = [], 0, 0
        for raw in f:                        # binary lines split on b"\n" only; a CR inside a value stays inside it
            lineno += 1
            line = raw.decode("utf-8")       # strict: invalid UTF-8 raises
            buf.append(line)
            quotes += line.count('"')
            if quotes % 2:                   # inside a quoted field: the line break belongs to the value
                continue
            rec = "".join(buf)
            buf, quotes = [], 0
            if not rec.endswith("\r\n"):
                raise CsvFormatError(f"line {lineno}: record does not end with CRLF")
            yield _record(rec[:-2], lineno)
        if buf:
            raise CsvFormatError("file ends inside a quoted field")


def check(path, header, sink, columns, pages, keep=25):
    """-> (problems, rows_read). sink: the StreamingCsv that wrote the file (fingerprints + where each row came from)."""
    bad = []
    safe = getattr(sink, "csv_safe", False)
    undo = unprotect if safe else (lambda c: c)

    def add(s):
        bad.append(s)
        return len(bad) >= keep

    n = -1
    try:
        for n, rec in enumerate(records(path)):
            if safe and any(runnable(c) for c in rec):          # protection missing or stripped from the written file
                if add(f"csv row {n}: a cell could run as a spreadsheet formula: {next(c for c in rec if runnable(c))[:40]!r}"):
                    break
            if n == 0:
                rec = [undo(c) for c in rec]
                if rec != header:
                    if add(f"header read back as {rec[:5]}…, written {header[:5]}…"):
                        break
                continue
            if n > len(sink.fps):
                add(f"csv row {n}: extra row in the file")
                break
            vals = [undo(c) for c in rec]
            if len(vals) == len(columns) and fingerprint(vals) == sink.fps[n - 1]:
                continue
            page, i = sink.where[n - 1]
            r = pages[page].rows[i]
            want = [r.cells.get(c.key, "") for c in columns]
            if len(vals) != len(columns):
                stop = add(f"csv row {n} item {r.id}: {len(vals)} fields read back, {len(columns)} columns written")
            else:
                stop = False
                for c, a, b in zip(columns, want, vals):
                    if a != b:
                        stop = add(f"csv row {n} item {r.id} [{c.label}]: parsed {a[:60]!r}, read back {b[:60]!r}")
                        if stop:
                            break
                if not stop and want == vals:
                    stop = add(f"csv row {n} item {r.id}: row differs from its fingerprint")
            if stop:
                break
    except (CsvFormatError, UnicodeDecodeError) as e:
        add(f"the CSV could not be read back: {e}")
    rows = max(n, 0)
    if not bad and rows != len(sink.fps):
        bad.append(f"{rows} rows read back, {len(sink.fps)} written")
    return bad, rows
