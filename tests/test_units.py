"""Unit tests: validators, decoding, CSV round trip, HTTP client, config, diff, demo data and provider."""
import io
import os
import re
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from verified_export import config, diffcsv, rawbytes, roundtrip, writer
from verified_export.__main__ import main
from verified_export.demo.data import records
from verified_export.demo.provider import DemoProvider
from verified_export.demo.server import Register
from verified_export.http import Forbidden, HttpClient, TransientError, check_allowed
from verified_export.model import Column, PageError, Request, Row
from verified_export.provider import compile_allowlist
from verified_export.schema import UNSURE, ColumnSpec, generic_problems, signature, validator
from verified_export.verify import compare_pages


class TestValidators(unittest.TestCase):
    def check(self, spec, good, bad, unsure=()):
        fn = validator(spec)
        for v in good:
            self.assertIsNone(fn(v), f"{spec.type} {v!r} should pass")
        for v in bad:
            m = fn(v)
            self.assertTrue(m and not m.startswith(UNSURE), f"{spec.type} {v!r} should fail, got {m!r}")
        for v in unsure:
            self.assertTrue(fn(v).startswith(UNSURE), f"{spec.type} {v!r} should only warn")

    def test_types(self):
        self.check(ColumnSpec("uk_company_number"), ["99000001", "SC990001", "OC990001"], ["9900001", "990000011", "sc990001", "Active"])
        self.check(ColumnSpec("uk_postcode"), ["KX1A 1BB", "MX1 1AA", "KX1A1BB"], ["KX1", "12345", "Active"])
        self.check(ColumnSpec("date"), ["15 March 2019", "15/03/2019", "2019-03-15"], ["yesterday", "32 March 2019", "15 March 1700"], ["March 2019"])
        self.check(ColumnSpec("money_gbp"), ["£123,456", "£1.5M", "-£3,000", "£0"], ["123456", "£", "£1,2345"], ["Not available"])
        self.check(ColumnSpec("integer"), ["8", "1,234", "-3"], ["eight", "1.5"])
        self.check(ColumnSpec("email"), ["a@example.com", "a@example.com; b@example.org"], ["a@b", "not an email"])
        self.check(ColumnSpec("url"), ["www.example.com", "https://example.com/a", "Example.org"], ["hello world", "Active"])
        self.check(ColumnSpec("phone"), ["01632 960001", "+44 20 7946 0958", "020 7946 0958 ext. 42", "01632 960001 / 01632 960002"], ["Unreported", "12"])
        self.check(ColumnSpec("sic_codes"), ["Development of building projects (41100)", "A (41100), B (62012)"],
                   ["Development of building projects", "x (00000)", "(41100)"], ["Not given"])
        self.check(ColumnSpec("enum", values=("Active", "Dissolved")), ["Active", "active"], ["KX1A 1BB", "£1,000", "Active\nLondon"], ["Struck Off"])
        self.check(ColumnSpec("relative_time"), ["3 days ago", "today", "15 March 2019"], [], ["soon"])
        self.assertIsNone(validator(ColumnSpec("text")))

    def test_bad_specs_are_rejected(self):
        with self.assertRaises(ValueError):
            ColumnSpec("colour")
        with self.assertRaises(ValueError):
            ColumnSpec("enum")

    def test_generic_junk(self):
        for bad in ("<b>x</b>", "a &amp; b", '{"a": 1}', "caf�", "CafÃ©", "text\u200b", "Property develo…", "{{x}}", "undefined"):
            self.assertTrue(generic_problems(bad), bad)
        for good in ("Property development.", "£123,456", "a, b (c) - d", "Sébastien", "3 dots... in the middle"):
            self.assertFalse(generic_problems(good), good)
        self.assertEqual(generic_problems("a\nb"), ["unexpected line break"])
        self.assertEqual(generic_problems("a\nb", multiline=True), [])

    def test_signature(self):
        self.assertEqual([signature(v) for v in ("", "1,234", "£5", "KX1A 1BB", "a@example.com", "99000001", "1 May 2020", "www.example.com", "hi")],
                         ["empty", "integer", "money", "postcode", "email", "integer", "date", "url", "text"])


class TestRawBytes(unittest.TestCase):
    def test_same_text_as_a_browser_plus_a_byte_record(self):
        cases = {b"WidgetPro\xae which": [("invalid", 9, "ae")], b"x\xe2\x82y": [("invalid", 1, "e2 82")],
                 "a valid £ page – ok".encode(): [], "lit�".encode(): [("literal_fffd", 3, "ef bf bd")],
                 b"\xef\xbb\xbfbom": [], b"a\r\nb\rc": []}
        for raw, want in cases.items():
            text, iss = rawbytes.decode(raw)
            self.assertEqual(text, raw.decode("utf-8", "replace").removeprefix("\ufeff"))
            self.assertEqual([(i["kind"], i["offset"], i["hex"]) for i in iss], want)

    def test_markers_locate_each_replacement(self):
        m = rawbytes.marked_text(b"a\xaeb\xaec")
        self.assertEqual([rawbytes.issue_index(ch) for ch in m if rawbytes.issue_index(ch) is not None], [0, 1])


class TestRoundTrip(unittest.TestCase):
    TRICKY = ["a, b", 'say "hi", ok', "line one\nline two", "a\r\nb", "lone\rcr", "£1,000", "Acme® Ltd", "Société, Zürich",
              "000123", "", " ", '"', '""', ",", "=1+1", "x" * 40_000, "tab\tinside", 'trailing quote"']

    def write(self, folder, values):
        cols = [Column("v", "Value"), Column("n", "N")]
        rows = [Row(str(i), {"v": v, "n": str(i)}) for i, v in enumerate(values)]
        sink = writer.StreamingCsv(folder / "x.csv", folder / "trace.csv", cols)
        for i, r in enumerate(rows):
            sink.write(1, i, r)
        sink.close()
        page = type("P", (), {"rows": rows})
        return sink, cols, {1: page}

    def test_every_tricky_value_reads_back_exactly(self):
        with tempfile.TemporaryDirectory() as d:
            sink, cols, pages = self.write(Path(d), self.TRICKY)
            probs, n = roundtrip.check(Path(d) / "x.csv", writer.headers(cols), sink, cols, pages)
            self.assertEqual((probs, n), ([], len(self.TRICKY)))

    def test_a_changed_cell_is_caught_and_named(self):
        with tempfile.TemporaryDirectory() as d:
            sink, cols, pages = self.write(Path(d), self.TRICKY)
            p = Path(d) / "x.csv"
            p.write_bytes(p.read_bytes().replace("£1,000".encode(), "£1,001".encode()))
            probs, _ = roundtrip.check(p, writer.headers(cols), sink, cols, pages)
            self.assertEqual(len(probs), 1)
            self.assertIn("[Value]: parsed '£1,000', read back '£1,001'", probs[0])

    def test_missing_bom_or_bare_lf_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            sink, cols, pages = self.write(Path(d), ["a", "b"])
            p = Path(d) / "x.csv"
            p.write_bytes(p.read_bytes()[3:])
            self.assertIn("BOM", roundtrip.check(p, writer.headers(cols), sink, cols, pages)[0][0])
            p.write_bytes(b"\xef\xbb\xbf" + b"Value,N\na,0\nb,1\n")
            self.assertIn("CRLF", roundtrip.check(p, writer.headers(cols), sink, cols, pages)[0][0])


class _Redirector(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/ok":
            body = b"exact \xae bytes"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(302)
        self.send_header("Location", "https://sign-in.example.com/")
        self.end_headers()


class TestHttpClient(unittest.TestCase):
    AL = compile_allowlist([("GET", r"/ok$"), ("GET", r"/moved$")])

    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), _Redirector)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def test_exact_bytes_and_no_redirects(self):
        c = HttpClient(self.url, self.AL)
        self.assertEqual(c.send(Request("GET", "/ok")).body, b"exact \xae bytes")
        r = c.send(Request("GET", "/moved"))
        self.assertEqual(r.status, 302, "a redirect is returned, never followed")
        self.assertTrue(c.loopback)
        self.assertIn("verified-export/", c.headers["User-Agent"])

    def test_allowlist(self):
        c = HttpClient(self.url, self.AL)
        for m, p in (("POST", "/ok"), ("GET", "/admin"), ("GET", "https://example.com/ok"), ("GET", "ok"), ("GET", "/ok?x=1")):
            with self.assertRaises(Forbidden, msg=(m, p)):
                c.send(Request(m, p))
        self.assertEqual(c.sent, [])

    def test_the_user_agent_cannot_be_replaced(self):
        with self.assertRaises(Forbidden):
            HttpClient(self.url, self.AL, headers={"User-Agent": "Mozilla/5.0"})
        c = HttpClient(self.url, self.AL, headers={"Accept": "text/html"})
        with self.assertRaises(Forbidden):
            c.send(Request("GET", "/ok", headers={"user-agent": "Mozilla/5.0"}))
        for name in ("User-Agent ", " user-agent", "X Bad", "X:Y", ""):     # not a valid header name: refused outright
            with self.assertRaises(Forbidden, msg=repr(name)):
                c.send(Request("GET", "/ok", headers={name: "x"}))
        self.assertEqual(c.sent, [])

    def test_allowlist_must_match_the_whole_path(self):
        c = HttpClient(self.url, self.AL)
        for p in ("/ok\n", "/ok/", "/okay", "/ok#x"):
            with self.assertRaises(Forbidden, msg=repr(p)):
                c.send(Request("GET", p))
        self.assertEqual(c.sent, [])

    def test_network_failure_is_transient(self):
        with socket_free_port() as port:
            c = HttpClient(f"http://127.0.0.1:{port}", self.AL, timeout_s=2)
            with self.assertRaises(TransientError):
                c.send(Request("GET", "/ok"))

    def test_bad_base_url(self):
        for bad in ("ftp://example.com", "example.com", ""):
            with self.assertRaises(ValueError):
                HttpClient(bad, self.AL)


class socket_free_port:
    def __enter__(self):
        import socket
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        self.port = s.getsockname()[1]
        s.close()
        return self.port

    def __exit__(self, *a):
        return False


class TestConfig(unittest.TestCase):
    def test_remote_hosts_cannot_be_hammered(self):
        with self.assertRaises(ValueError):
            config.load(None, {"min_delay_s": 0.2, "max_delay_s": 0.5})
        with self.assertRaises(ValueError):
            config.load(None, {"detail_delay_s": 0.1})
        self.assertEqual(config.load(None, {"min_delay_s": 0.0, "max_delay_s": 0.0, "detail_delay_s": 0}, loopback=True)["min_delay_s"], 0.0)

    def test_a_named_config_file_must_exist_and_be_a_json_object(self):
        with tempfile.TemporaryDirectory() as d:
            for name, body in (("missing.json", None), ("bad.json", "{not json"), ("list.json", "[1, 2]")):
                p = Path(d) / name
                if body is not None:
                    p.write_text(body, encoding="utf-8")
                with self.assertRaises(ValueError, msg=name):
                    config.load(p)
            (Path(d) / "ok.json").write_text('{"label": "batch-a"}', encoding="utf-8")
            self.assertEqual(config.load(Path(d) / "ok.json")["label"], "batch-a")

    def test_config_problems_are_reported_in_plain_english(self):
        for args, msg in ((["--base-url", "http://127.0.0.1:1", "--config", "/nonexistent/config.json"], "config file not found"),
                          (["--base-url", "ftp://example.com"], "base URL")):
            err = io.StringIO()
            with redirect_stderr(err):
                code = main(["export", *args])
            self.assertEqual(code, 2, "a setup problem is exit code 2, not 1 (verification failed)")
            self.assertIn(f"configuration problem: {msg}", err.getvalue())

    def test_validation(self):
        for bad in ({"nope": 1}, {"min_delay_s": 5, "max_delay_s": 2}, {"double_pass": "yes"}, {"detail_sample": -1},
                    {"label": "../x"}, {"label": "x" * 41}):
            with self.assertRaises(ValueError, msg=bad):
                config.load(None, bad)
        self.assertEqual(config.load(None, {"label": "batch-a"})["label"], "batch-a")


class TestDiff(unittest.TestCase):
    def test_time_columns_ignored_everything_else_exact(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = Path(d) / "a.csv", Path(d) / "b.csv"
            a.write_text("Name,Note,Latest activity\r\nx,today,2 days ago\r\ny,fine,3 days ago\r\n", encoding="utf-8-sig")
            b.write_text("Name,Note,Latest activity\r\nx,today,1 week ago\r\ny,fine,4 days ago\r\n", encoding="utf-8-sig")
            self.assertEqual(diffcsv.diff(a, b), (True, ["Latest activity"], []))
            b.write_text("Name,Note,Latest activity\r\nx,today,1 week ago\r\ny,changed,4 days ago\r\n", encoding="utf-8-sig")
            same, _, probs = diffcsv.diff(a, b)
            self.assertFalse(same)
            self.assertEqual(probs, ["row 2 [Note]: 'fine' vs 'changed'"])


class TestDemoData(unittest.TestCase):
    def test_deterministic(self):
        self.assertEqual(records(300), records(300))
        self.assertNotEqual(records(300, seed=1), records(300, seed=2))

    def test_only_reserved_identifiers(self):
        """Company numbers invented (99xxxxxx), domains reserved (RFC 2606), phone numbers in Ofcom's drama ranges."""
        for r in records(2000):
            self.assertRegex(r["company_number"], r"^99\d{6}$")
            for v in (r["website"], r["email"]):
                if v:
                    self.assertRegex(v.split("@")[-1], r"\.example\.(com|org|net)$")
            if r["phone"]:
                self.assertRegex(r["phone"], r"^(01632 960\d{3}|020 7946 0\d{3})$")

    def test_no_real_domains_anywhere_in_the_project(self):
        """Every domain-like string in the source and docs is reserved (example.*, .test, .invalid, .example) or names a
        standards body/registry the docs cite."""
        root = Path(__file__).resolve().parent.parent
        allowed = re.compile(r"(^|\.)(example\.(com|org|net)|example|test|invalid|localhost)$|^127\.0\.0\.1$|^(apache\.org|www\.apache\.org|"
                             r"github\.com|docs\.python\.org|www\.rfc-editor\.org|datatracker\.ietf\.org)$")
        host = re.compile(r"(?:https?://|www\.|@)([a-z0-9-]+(?:\.[a-z0-9-]+)+)", re.I)
        for p in [*root.rglob("*.py"), *root.rglob("*.md"), *root.rglob("*.json"), *root.rglob("*.toml")]:
            if any(part in (".git", "output", "raw") for part in p.parts):
                continue
            for h in host.findall(p.read_text(encoding="utf-8")):
                h = h.lower().rstrip(".")
                if h.startswith("www."):
                    h2 = h[4:]
                else:
                    h2 = h
                self.assertTrue(allowed.search(h) or allowed.search(h2), f"{p.relative_to(root)}: {h}")


class TestDemoProvider(unittest.TestCase):
    def test_reads_a_page_and_refuses_other_pages(self):
        p, reg = DemoProvider(), Register(120)
        pg = p.parse_page(reg.page_html(3).decode("utf-8"))
        self.assertEqual((pg.total, pg.page, pg.pages, pg.per_page, len(pg.rows)), (120, 3, 3, 50, 20))
        self.assertEqual(pg.rows[0].id_evidence, {pg.rows[0].id})
        for bad in ("<html>Please confirm you are human</html>", "", "<table class=records></table>"):
            with self.assertRaises(PageError):
                p.parse_page(bad)

    def test_allowlist_covers_exactly_the_reads_it_needs(self):
        p = DemoProvider()
        for r in (p.page_request(1), p.settings_request(), p.detail_request("99000001")):
            check_allowed(p.allowlist, r.method, r.path)
        for path in ("/records?page=1&x=1", "/records/../admin", "/export", "/records"):
            with self.assertRaises(Forbidden):
                check_allowed(p.allowlist, "GET", path)

    def test_compare_pages_ignores_only_the_given_columns(self):
        p, reg = DemoProvider(), Register(60)
        a = p.parse_page(reg.page_html(1).decode())
        b = p.parse_page(reg.page_html(1).decode())
        b.rows[0].cells["last_activity"] = "9 years ago"
        self.assertEqual(compare_pages(a, b, {"last_activity"}), [])
        b.rows[1].cells["name"] = "Changed Ltd"
        self.assertEqual(len(compare_pages(a, b, {"last_activity"})), 1)


class TestTypeConsistency(unittest.TestCase):
    """Columns with no declared type: one column changing kind on a page warns (a sort can cluster values); two at once
    (what a shifted or swapped pair of columns looks like) fails."""

    def scan(self, page3):
        """4 pages of 20 rows; on page 3 every row gets the values in `page3` (column key -> value)."""
        from verified_export.model import Page
        from verified_export.verify import Scan

        class P(DemoProvider):
            schema, id_column = {}, None
        cols = [Column("n", "Count"), Column("pc", "Postcode"), Column("t", "Note")]

        def page(k):
            rows = [Row(f"{k}-{i}", {"n": str(i + k), "pc": "KX1A 1BB", "t": "plain words", **(page3 if k == 3 else {})})
                    for i in range(20)]
            return Page("d", "D", 80, k, 4, 20, cols, rows)
        sc = Scan(P(), page(1), type("S", (), {"write": lambda *a: None})())
        for k in range(1, 5):
            sc.page(k, page(k))
        return next(c for c in sc.finish({}) if c.name == "column_type_consistency")

    def test_one_column_warns_two_fail(self):
        self.assertEqual(self.scan({}).status, "PASS")
        one = self.scan({"t": "42"})                           # only Note changes kind on page 3
        self.assertEqual((one.status, one.count), ("WARN", 1), one)
        self.assertIn("Note: mostly integer here, text elsewhere", one.examples[0])
        two = self.scan({"n": "KX1A 1BB", "pc": "7"})           # Count and Postcode swapped on page 3
        self.assertEqual(two.status, "FAIL", two)
        self.assertIn("page 3", two.examples[0])


class TestCli(unittest.TestCase):
    def test_demo_command_end_to_end(self):
        with tempfile.TemporaryDirectory() as d:
            cwd = os.getcwd()
            os.chdir(d)
            try:
                with redirect_stdout(io.StringIO()) as out:
                    code = main(["demo", "--records", "120", "--seed", "x"])
                self.assertEqual(code, 0, out.getvalue())
                self.assertIn("RESULT: PASS - VERIFIED, 120 rows", out.getvalue())
                csvs = [p for p in Path("output").glob("*.csv") if p.name != "exports_index.csv"]
                self.assertEqual(len(csvs), 1)
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(main(["diff", str(csvs[0]), str(csvs[0])]), 0)
                with redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(main(["demo", "--records", "120", "--fault", "swap_page=2"]), 1)
                self.assertIn("NOT WRITTEN", out.getvalue())
            finally:
                os.chdir(cwd)

    def test_unknown_provider_is_refused(self):
        with self.assertRaises(SystemExit):
            main(["export", "--base-url", "http://127.0.0.1:1", "--provider", "nope"])


if __name__ == "__main__":
    unittest.main()
