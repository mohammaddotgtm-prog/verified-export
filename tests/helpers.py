import tempfile
import unittest
from pathlib import Path

from verified_export import config
from verified_export.demo.provider import DemoProvider
from verified_export.demo.server import serve
from verified_export.engine import Exporter
from verified_export.http import HttpClient

FAST = {"min_delay_s": 0.0, "max_delay_s": 0.0, "detail_delay_s": 0.0, "backoff_base_s": 0.0, "seed": "test"}


class Case(unittest.TestCase):
    """A temp project folder and a synthetic server per test."""
    records = 230          # 5 pages of 50 by default: quick, and the last page is a remainder (30)

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.servers = []

    def tearDown(self):
        for s in self.servers:
            s.shutdown()
            s.server_close()
        self._tmp.cleanup()

    def server(self, faults=None, records=None):
        srv, reg, url = serve(0, records or self.records, faults=faults)
        self.servers.append(srv)
        return reg, url

    def export(self, url, resume=None, provider=None, sleeps=None, **over):
        p = provider or DemoProvider()
        client = HttpClient(url, p.allowlist)
        cfg = config.load(None, {**FAST, **over}, loopback=True)
        ex = Exporter(p, client, cfg, root=self.root, log=lambda *a: None, sleep=(sleeps.append if sleeps is not None else lambda s: None))
        out = ex.run(resume=resume)
        return out, ex

    def outputs(self):
        d = self.root / "output"
        return sorted(p.name for p in d.glob("*.csv") if p.name != "exports_index.csv") if d.exists() else []

    def status_of(self, out, name):
        return next(c.status for c in out["checks_obj"] if c.name == name)

    def failed(self, out):
        return {c.name for c in out["checks_obj"] if c.status == "FAIL"}

    def assertRefused(self, out, *checks):
        self.assertEqual(out["status"], "FAIL", out["summary"])
        self.assertIsNone(out["csv"])
        self.assertEqual(self.outputs(), [], "a CSV was published although verification failed")
        self.assertEqual(list((self.root / "raw").glob("*/export.csv.partial")), [], "the temporary CSV was not deleted")
        for c in checks:
            self.assertIn(c, self.failed(out), f"{c} did not catch it; failed: {self.failed(out)}")
