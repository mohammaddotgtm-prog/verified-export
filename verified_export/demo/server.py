"""A local synthetic data source to export from: a paginated "company register" served on 127.0.0.1 only.

Routes
  GET /records?page=N         one HTML page of records
  GET /records/<number>       one record's detail page (an independent code path, for the cross-check)
  GET /settings               JSON: the dataset's current filters/sort/columns (must not change during a run)

Faults (for demos and tests; each fires once unless noted), passed as a dict:
  rate_limit_page=N      first request for page N gets HTTP 429 (Retry-After: 900)
  captcha_page=N         first request for page N gets a "confirm you are human" page
  server_error_page=N    first request for page N gets HTTP 503 (recovers on retry)
  grow_after=K           after K page requests, a new record is added at the top (the total changes)
  settings_change_after=K after K page requests, the sort order setting changes
  shift_row=P:R          row R of page P has every value moved one column right
  swap_page=P            postcode and phone are swapped in every row of page P
  junk_cell=P:R:COL      row R of page P shows a stray "<b>" tag in column COL
  invalid_byte=P:R:COL   row R of page P has a lone 0xAE byte (invalid UTF-8) in column COL
  duplicate_row=P:R      row R of page P repeats the row before it
  drop_row=P:R           row R of page P is missing
  edit_after=K           after K page requests, the first record's name changes (the total stays the same)
  pager_page=P           page P's pager claims one page too many
  detail_mismatch=NUMBER the detail page for NUMBER shows a different postcode
  capped_total=1         the total is printed as "10,000+"
  per_page=N             rows per page (default 50)"""
import html
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .data import records

COLUMNS = [("company_number", "Company number"), ("name", "Company name"), ("status", "Status"),
           ("incorporated", "Incorporated"), ("address", "Registered address"), ("postcode", "Postcode"),
           ("sic", "SIC codes"), ("website", "Website"), ("email", "Email"), ("phone", "Telephone"),
           ("turnover", "Turnover"), ("employees", "Employees"), ("last_activity", "Latest activity")]


def _pr(v):
    p, r = str(v).split(":")[:2]
    return int(p), int(r)


class Register:
    def __init__(self, n=1000, seed=7, faults=None):
        self.data = records(n, seed)
        self.faults = dict(faults or {})
        self.per_page = int(self.faults.get("per_page", 50))
        self.fired, self.page_requests, self.lock = set(), 0, threading.Lock()
        self.sort = "company_number ascending"

    def once(self, key):
        if key in self.fired:
            return False
        self.fired.add(key)
        return True

    def pages(self):
        return max(1, -(-len(self.data) // self.per_page))

    def page_html(self, n):
        f = self.faults
        with self.lock:
            self.page_requests += 1
            if "grow_after" in f and self.page_requests > int(f["grow_after"]) and self.once("grow"):
                self.data.insert(0, dict(self.data[0], company_number="99999999", name="Newly Added Example Ltd"))
            if "edit_after" in f and self.page_requests > int(f["edit_after"]) and self.once("edit"):
                self.data[0] = dict(self.data[0], name="Renamed Example Ltd")
            if "settings_change_after" in f and self.page_requests > int(f["settings_change_after"]):
                self.sort = "name ascending"
        rows = [dict(x) for x in self.data[(n - 1) * self.per_page: n * self.per_page]]
        if "duplicate_row" in f and _pr(f["duplicate_row"])[0] == n:
            i = _pr(f["duplicate_row"])[1]
            rows[i] = dict(rows[i - 1])
        if "drop_row" in f and _pr(f["drop_row"])[0] == n:
            del rows[_pr(f["drop_row"])[1]]
        if "swap_page" in f and int(f["swap_page"]) == n:
            for x in rows:
                x["postcode"], x["phone"] = x["phone"], x["postcode"]
        cells = [[html.escape(x[k]) for k, _ in COLUMNS] for x in rows]
        if "shift_row" in f and _pr(f["shift_row"])[0] == n:
            i = _pr(f["shift_row"])[1]
            cells[i] = [""] + cells[i][:-1]
        for key, inject in (("junk_cell", "&lt;b&gt;"), ("invalid_byte", "\x00AE\x00")):
            if key in f and _pr(f[key])[0] == n:
                _, i = _pr(f[key])
                col = [k for k, _ in COLUMNS].index(str(f[key]).split(":")[2])
                cells[i][col] = cells[i][col] + inject + "x"
        total = len(self.data)
        total_txt = "10,000+" if f.get("capped_total") else f"{total:,}"
        head = "".join(f'<th data-col="{k}">{html.escape(label)}</th>' for k, label in COLUMNS)
        body = "".join(
            f'<tr data-id="{html.escape(x["company_number"])}">' + "".join(
                f'<td data-col="{k}">' + (f'<a href="/records/{c}">{c}</a>' if k == "company_number" and c else c) + "</td>"
                for (k, _), c in zip(COLUMNS, cs)) + "</tr>"
            for x, cs in zip(rows, cells))
        page = (f'<!doctype html><html><head><meta charset="utf-8"><title>Synthetic Company Register</title></head><body>'
                f'<header><h1>Synthetic Company Register</h1><p>Invented data for testing. Not a real register.</p></header>'
                f'<main id="dataset" data-id="demo-register" data-name="Synthetic Company Register">'
                f'<p class="summary"><span class="total">{total_txt}</span> records</p>'
                f'<table class="records"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>'
                f'<nav class="pager" data-page="{n}" data-pages="{self.pages() + (str(f.get("pager_page")) == str(n))}" '
                f'data-per-page="{self.per_page}">'
                f'Page {n} of {self.pages()}</nav></main></body></html>')
        b = page.encode("utf-8")
        return b.replace(b"\x00AE\x00", b"\xae")

    def detail_html(self, number):
        x = next((d for d in self.data if d["company_number"] == number), None)
        if x is None:
            return None
        post = "ZZ9 9ZZ" if self.faults.get("detail_mismatch") == number else x["postcode"]
        items = [("Company name", x["name"]), ("Company number", number), ("Status", x["status"]), ("Postcode", post),
                 ("Website", x["website"] or "Not reported")]
        dl = "".join(f"<dt>{html.escape(k)}</dt><dd>{html.escape(v)}</dd>" for k, v in items)
        return (f'<!doctype html><html><head><meta charset="utf-8"><title>{html.escape(x["name"])}</title></head>'
                f'<body><article class="record"><dl>{dl}</dl></article></body></html>').encode("utf-8")


def handler_for(reg: Register):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, status, body, ctype="text/html; charset=utf-8", extra=()):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in extra:
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            u = urlsplit(self.path)
            f = reg.faults
            if u.path == "/records":
                try:
                    n = int(parse_qs(u.query).get("page", ["1"])[0])
                except ValueError:
                    return self._send(400, b"bad page")
                if not 1 <= n <= reg.pages():
                    return self._send(404, b"no such page")
                if str(f.get("rate_limit_page")) == str(n) and reg.once(f"429:{n}"):
                    return self._send(429, b"Too many requests", "text/plain", [("Retry-After", "900")])
                if str(f.get("captcha_page")) == str(n) and reg.once(f"captcha:{n}"):
                    return self._send(200, b"<html><body><h1>Please confirm you are human</h1></body></html>")
                if str(f.get("server_error_page")) == str(n) and reg.once(f"503:{n}"):
                    return self._send(503, b"Service unavailable", "text/plain")
                return self._send(200, reg.page_html(n))
            if u.path.startswith("/records/"):
                body = reg.detail_html(u.path.rsplit("/", 1)[1])
                return self._send(200, body) if body else self._send(404, b"no such record")
            if u.path == "/settings":
                s = {"filters": [], "sort": reg.sort, "columns": [k for k, _ in COLUMNS], "per_page": reg.per_page}
                return self._send(200, json.dumps(s).encode(), "application/json")
            return self._send(404, b"not found")

        def do_POST(self):
            self._send(405, b"read-only")
    return H


def serve(port=0, n=1000, seed=7, faults=None):
    """Start the demo server on 127.0.0.1 in a background thread -> (server, register, base_url)."""
    reg = Register(n, seed, faults)
    srv = ThreadingHTTPServer(("127.0.0.1", port), handler_for(reg))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, reg, f"http://127.0.0.1:{srv.server_address[1]}"
