"""Whole runs against the synthetic server: the happy path, every injected fault, pausing, resuming and determinism."""
import csv
import json
import unittest
from pathlib import Path

from verified_export import diffcsv
from verified_export.demo.provider import DemoProvider
from verified_export.model import Request

from .helpers import Case


def read_csv(path, reader=csv.DictReader, encoding="utf-8-sig"):
    with Path(path).open(encoding=encoding, newline="") as f:
        return list(reader(f))


class TestHappyPath(Case):
    def test_clean_run_publishes_a_verified_csv(self):
        _, url = self.server()
        out, ex = self.export(url)
        self.assertEqual(out["status"], "PASS", out["summary"])
        self.assertEqual(out["exit_code"], 0)
        rows = read_csv(out["csv"], csv.reader)
        self.assertEqual(len(rows) - 1, 230)
        self.assertEqual(rows[0][:3], ["Company number", "Company name", "Status"])
        self.assertEqual(len(out["checks"]), 20)
        self.assertNotIn("FAIL", {c["status"] for c in out["checks"]})
        self.assertTrue(Path(out["report_json"]).exists() and Path(out["report_md"]).exists())
        self.assertEqual(list((self.root / "raw").glob("*/export.csv.partial")), [], "temporary CSV left behind")
        index = read_csv(self.root / "output" / "exports_index.csv")
        self.assertEqual((index[0]["status"], index[0]["rows_collected"]), ("PASS", "230"))
        self.assertTrue(all(m == "GET" for m, _ in ex.client.sent), "only reads are ever sent")

    def test_every_stored_page_is_hashed_and_the_trace_maps_rows_to_pages(self):
        _, url = self.server()
        out, ex = self.export(url)
        st = json.loads((ex.store.dir / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(st["pages"], key=int), ["1", "2", "3", "4", "5"])
        self.assertTrue(all(len(m["sha256"]) == 64 for m in st["pages"].values()))
        trace = read_csv(ex.store.dir / "rows_index.csv", encoding="utf-8")
        self.assertEqual((trace[0]["page"], trace[-1]["page"], len(trace)), ("1", "5", 230))

    def test_two_runs_are_identical_and_outputs_are_never_overwritten(self):
        _, url = self.server()
        a, _ = self.export(url)
        b, _ = self.export(url)
        self.assertNotEqual(a["csv"], b["csv"])
        self.assertEqual(len(self.outputs()), 2)
        same, ignored, probs = diffcsv.diff(a["csv"], b["csv"])
        self.assertTrue(same, probs)
        self.assertEqual(ignored, ["Latest activity"])
        self.assertEqual(Path(a["csv"]).read_bytes(), Path(b["csv"]).read_bytes())

    def test_double_pass_reads_every_page_twice(self):
        reg, url = self.server()
        out, _ = self.export(url, double_pass=True)
        self.assertEqual(out["status"], "PASS", out["summary"])
        self.assertEqual(reg.page_requests, 5 + 5 + 1)          # first pass, second pass, end re-read of page 1

    def test_waits_are_random_within_the_configured_range_before_every_request_but_the_first(self):
        _, url = self.server()
        sleeps = []
        out, ex = self.export(url, sleeps=sleeps, min_delay_s=0.5, max_delay_s=0.9, detail_delay_s=0.7, detail_sample=3)
        self.assertEqual(out["status"], "PASS", out["summary"])
        self.assertEqual(len(ex.waits), ex.requests - 1)
        self.assertTrue(all(0.5 <= w <= 0.9 or w == 0.7 for w in ex.waits), ex.waits)


class TestBlocksPauseAndResume(Case):
    def test_rate_limit_pauses_without_retrying_and_resume_gives_the_identical_csv(self):
        _, clean_url = self.server()
        clean, _ = self.export(clean_url)
        reg, url = self.server({"rate_limit_page": 3})
        paused, ex = self.export(url)
        self.assertEqual((paused["status"], paused["exit_code"]), ("PAUSED", 3))
        self.assertIn("429", paused["reason"])
        self.assertIsNone(paused["csv"])
        self.assertEqual([p for _, p in ex.client.sent].count("/records?page=3"), 1, "a 429 must never be retried")
        self.assertEqual(ex.client.sent[-1], ("GET", "/records?page=3"), "nothing is sent after a block")
        before = reg.page_requests
        done, ex2 = self.export(url, resume=paused["run_id"])
        self.assertEqual(done["status"], "PASS", done["summary"])
        self.assertNotIn("/records?page=2", [p for _, p in ex2.client.sent], "stored pages are not fetched again")
        self.assertEqual(reg.page_requests - before, 3 + 1)     # pages 3-5, then the end re-read of page 1
        self.assertEqual(Path(done["csv"]).read_bytes(), Path(clean["csv"]).read_bytes())

    def test_verification_page_pauses(self):
        _, url = self.server({"captcha_page": 2})
        out, _ = self.export(url)
        self.assertEqual(out["status"], "PAUSED")
        self.assertIn("CAPTCHA", out["reason"])

    def test_server_errors_are_retried_with_backoff(self):
        _, url = self.server({"server_error_page": 2})
        sleeps = []
        out, ex = self.export(url, sleeps=sleeps, backoff_base_s=1.0)
        self.assertEqual(out["status"], "PASS", out["summary"])
        self.assertEqual([p for _, p in ex.client.sent].count("/records?page=2"), 2)
        self.assertTrue(any(1.0 <= s <= 1.25 for s in sleeps), sleeps)

    def test_a_tampered_stored_page_is_fetched_again_on_resume(self):
        _, url = self.server({"rate_limit_page": 4})
        paused, ex = self.export(url)
        page2 = ex.store.dir / "pages" / "page_0002.html"
        page2.write_bytes(page2.read_bytes().replace(b"Active", b"Activ3", 1))
        done, ex2 = self.export(url, resume=paused["run_id"])
        self.assertEqual(done["status"], "PASS", done["summary"])
        self.assertIn("/records?page=2", [p for _, p in ex2.client.sent])

    def test_resume_needs_a_real_run_id(self):
        _, url = self.server()
        for bad in ("../outside", "20260101-120000-abc", "nope"):
            out, _ = self.export(url, resume=bad)
            self.assertEqual(out["status"], "FAILED", bad)
            self.assertIn("needs a run id", out["reason"])
        made = [p for p in self.root.rglob("*")]
        self.assertTrue(all(p.resolve().is_relative_to(self.root.resolve()) for p in made))
        self.assertTrue(all(".." not in p.name for p in made), "an untrusted resume value shaped a file name")


class TestFaultsAreRefused(Case):
    """Each injected fault must be caught by the right check, and no CSV may be published."""

    def run_fault(self, **faults):
        _, url = self.server(faults)
        return self.export(url)[0]

    def test_shifted_row(self):
        self.assertRefused(self.run_fault(shift_row="2:7"), "row_id_consistency", "column_formats")

    def test_swapped_columns_on_one_page(self):
        self.assertRefused(self.run_fault(swap_page=3), "column_formats")

    def test_page_one_edited_during_the_run(self):
        self.assertRefused(self.run_fault(edit_after=3), "total_and_page1_unchanged_at_end")

    def test_double_pass_catches_data_that_changed_between_reads(self):
        _, url = self.server({"edit_after": 5})
        self.assertRefused(self.export(url, double_pass=True)[0], "double_pass_agreement", "total_and_page1_unchanged_at_end")

    def test_inconsistent_pager(self):
        self.assertRefused(self.run_fault(pager_page=2), "pager_and_totals_consistent")

    def test_html_junk_in_a_cell(self):
        self.assertRefused(self.run_fault(junk_cell="2:5:address"), "no_junk_in_cells")

    def test_duplicated_row(self):
        self.assertRefused(self.run_fault(duplicate_row="3:10"), "unique_row_ids", "unique_values")

    def test_missing_row(self):
        self.assertRefused(self.run_fault(drop_row="4:0"), "rows_per_page_counts", "rows_equal_displayed_total")

    def test_detail_record_disagrees(self):
        self.assertRefused(self.run_fault(detail_mismatch="99000001"), "detail_crosscheck")

    def test_settings_changed_during_the_run(self):
        self.assertRefused(self.run_fault(settings_change_after=3), "settings_unchanged")

    def test_dataset_growing_mid_run_stops_the_fetch(self):
        out = self.run_fault(grow_after=2)
        self.assertEqual((out["status"], out["csv"]), ("FAILED", None))
        self.assertIn("changed while it was being exported", out["reason"])

    def test_capped_total_stops_before_scraping(self):
        reg, url = self.server({"capped_total": 1})
        out, _ = self.export(url)
        self.assertEqual(out["status"], "FAILED")
        self.assertIn("capped total", out["reason"])
        self.assertEqual(reg.page_requests, 1)

    def test_a_request_off_the_allowlist_is_never_sent(self):
        class Sneaky(DemoProvider):
            def page_request(self, page):
                return Request("GET", f"/admin/export?page={page}")
        _, url = self.server()
        out, ex = self.export(url, provider=Sneaky())
        self.assertEqual(out["status"], "FAILED")
        self.assertIn("Forbidden", out["reason"])
        self.assertEqual(ex.client.sent, [("GET", "/settings")], "only the allowed settings read went out; the page request never did")


class TestInvalidBytes(Case):
    def test_lone_invalid_byte_in_free_text_warns_and_is_exported_as_the_browser_shows_it(self):
        _, url = self.server({"invalid_byte": "2:4:address"})
        out, _ = self.export(url)
        self.assertEqual(out["status"], "PASS", out["summary"])
        self.assertEqual(self.status_of(out, "invalid_bytes"), "WARN")
        rows = read_csv(out["csv"])
        self.assertTrue(rows[54]["Registered address"].endswith("�x"), rows[54]["Registered address"])
        ex = next(c for c in out["checks"] if c["name"] == "invalid_bytes")["examples"][0]
        self.assertIn("page 2 row 5", ex)
        self.assertIn("AE", ex)

    def test_invalid_byte_in_an_identifying_column_fails(self):
        _, url = self.server({"invalid_byte": "2:4:name"})
        self.assertRefused(self.export(url)[0], "invalid_bytes")


if __name__ == "__main__":
    unittest.main()
