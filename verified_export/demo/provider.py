"""The reference provider for the synthetic register (verified_export.demo.server). Copy it as the starting point for a
provider of your own: see docs/providers.md."""
import json
import re

from ..htmlparse import cls, first, parse, text, walk
from ..model import Column, Page, PageError, Request, Row
from ..provider import Provider, compile_allowlist
from ..schema import ColumnSpec

ID = re.compile(r"^/records/([A-Za-z0-9]+)$")


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


class DemoProvider(Provider):
    name = "demo"
    allowlist = compile_allowlist([("GET", r"/records\?page=[0-9]+$"), ("GET", r"/records/[A-Za-z0-9]+$"), ("GET", r"/settings$")])
    id_column = "company_number"
    schema = {
        "company_number": ColumnSpec("uk_company_number", required=True, unique=True, identifying=True),
        "name": ColumnSpec("identifier", required=True, identifying=True),
        "status": ColumnSpec("enum", required=True, values=("Active", "Dissolved", "Liquidation", "In Administration")),
        "incorporated": ColumnSpec("date", required=True),
        "address": ColumnSpec("text", required=True),
        "postcode": ColumnSpec("uk_postcode", required=True),
        "sic": ColumnSpec("sic_codes"),
        "website": ColumnSpec("url"),
        "email": ColumnSpec("email"),
        "phone": ColumnSpec("phone"),
        "turnover": ColumnSpec("money_gbp"),
        "employees": ColumnSpec("integer"),
        "last_activity": ColumnSpec("relative_time", time_relative=True),
    }

    def page_request(self, page):
        return Request("GET", f"/records?page={int(page)}")

    def parse_page(self, html):
        root = parse(html)
        main = first(root, lambda n: n.attrs.get("id") == "dataset")
        table = first(root, lambda n: n.tag == "table" and "records" in cls(n))
        pager = first(root, lambda n: n.tag == "nav" and "pager" in cls(n))
        total = first(root, lambda n: n.tag == "span" and "total" in cls(n))
        if not (main and table and pager and total):
            raise PageError("not a records page (no dataset, table, pager or total)")
        columns = [Column(th.attrs.get("data-col", ""), text(th)) for th in walk(table) if th.tag == "th"]
        if not columns or any(not c.key for c in columns):
            raise PageError("header has no columns or a column without data-col")
        rows = []
        for tr in (n for n in walk(table) if n.tag == "tr" and "data-id" in n.attrs):
            cells = {td.attrs.get("data-col", "?"): text(td) for td in tr.kids if getattr(td, "tag", None) == "td"}
            ev = {m.group(1) for a in walk(tr) if a.tag == "a" and (m := ID.match(a.attrs.get("href", "")))}
            rows.append(Row(tr.attrs["data-id"], cells, ev))
        t = text(total)
        try:
            return Page(main.attrs.get("data-id", ""), main.attrs.get("data-name", ""), int(re.sub(r"[^\d]", "", t)),
                        int(pager.attrs["data-page"]), int(pager.attrs["data-pages"]), int(pager.attrs["data-per-page"]),
                        columns, rows, total_capped=t.endswith("+"))
        except (KeyError, ValueError) as e:
            raise PageError(f"pager or total unreadable: {e}") from e

    def settings_request(self):
        return Request("GET", "/settings")

    def parse_settings(self, s):
        return json.loads(s)

    def detail_request(self, row_id):
        return Request("GET", f"/records/{row_id}")

    def compare_detail(self, row, html):
        root = parse(html)
        terms = [text(n) for n in walk(root) if n.tag == "dt"]
        values = [text(n) for n in walk(root) if n.tag == "dd"]
        d = dict(zip(terms, values))
        out = []
        for key, label in (("name", "Company name"), ("company_number", "Company number"), ("status", "Status"),
                           ("postcode", "Postcode"), ("website", "Website")):
            if label not in d:
                out.append((key, "inconclusive", f"'{label}' not on the detail page"))
                continue
            want = "" if key == "website" and d[label] == "Not reported" else d[label]
            got = row.cells.get(key, "")
            out.append((key, "ok", "") if _norm(got) == _norm(want) else (key, "mismatch", f"list {got!r} vs detail {want!r}"))
        return out

    def blocked(self, response, text_):
        if "confirm you are human" in text_.lower():
            return "verification (CAPTCHA) page"
        return super().blocked(response, text_)
