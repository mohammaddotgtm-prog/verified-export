"""raw/<run_id>/: every response exactly as received, with a SHA-256 manifest. Nothing is ever overwritten silently.

The store is the evidence behind the export: verification re-reads every page from these bytes, and a resumed run reuses
a stored page only if its hash still matches."""
import hashlib
import json
import os
import re
import secrets
from datetime import datetime
from pathlib import Path

FORMAT = 1
RUN_ID = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{4}")        # always used with fullmatch
STORED_FILE = re.compile(r"(?:pages|details)/[A-Za-z0-9_-]+\.html")


class StoreError(Exception):
    pass


def new_run_id():
    return f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"


def _stored(rel):
    """A manifest entry's file name, checked before it is joined to the run folder (a tampered state.json must not be able
    to point the store at another path)."""
    if not isinstance(rel, str) or not STORED_FILE.fullmatch(rel):
        raise StoreError(f"state.json names a file the store never writes: {str(rel)[:60]!r}")
    return rel


def _sha(b):
    return hashlib.sha256(b).hexdigest()


class RunStore:
    def __init__(self, raw_dir: Path, run_id: str, create: bool):
        if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
            raise StoreError(f"not a run id: {run_id!r} (expected e.g. 20260101-120000-abcd)")
        self.dir = Path(raw_dir) / run_id
        self.run_id = run_id
        self.state_path = self.dir / "state.json"
        if create:
            (self.dir / "pages").mkdir(parents=True, exist_ok=False)
            (self.dir / "details").mkdir()
            (self.dir / "aux").mkdir()
            self.state = {"format": FORMAT, "run_id": run_id, "created_at": datetime.now().isoformat(timespec="seconds"),
                          "pages": {}, "details": {}}
            self.save()
        else:
            if not self.state_path.exists():
                raise StoreError(f"no saved run {run_id} in {raw_dir}")
            try:
                self.state = json.loads(self.state_path.read_text(encoding="utf-8"))
            except (ValueError, OSError) as e:
                raise StoreError(f"run {run_id}: state.json cannot be read ({e})") from e
            if not isinstance(self.state, dict) or self.state.get("format") != FORMAT:
                raise StoreError(f"run {run_id} was saved in another store format and cannot be resumed")

    def save(self):
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=1, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self.state_path)

    def _put(self, kind, key, rel, resp):
        p = self.dir / rel
        p.write_bytes(resp.body)
        self.state[kind][str(key)] = {"file": rel, "sha256": _sha(resp.body), "bytes": len(resp.body),
                                      "status": resp.status, "content_type": resp.content_type}
        self.save()

    def put_page(self, n, resp, second=False):
        """second=True: the double pass's re-read of page n, kept beside the first read."""
        kind = "pages_second" if second else "pages"
        self.state.setdefault(kind, {})
        self._put(kind, n, f"pages/page_{n:04d}{'_b' if second else ''}.html", resp)

    def put_detail(self, row_id, resp):
        safe = re.sub(r"[^A-Za-z0-9_-]", "_", row_id)[:64]
        self._put("details", row_id, f"details/{safe}.html", resp)

    def put_aux(self, name, data: bytes):
        (self.dir / "aux" / name).write_bytes(data)

    def has_page(self, n):
        m = self.state["pages"].get(str(n))
        if not m or not isinstance(m.get("file"), str) or not STORED_FILE.fullmatch(m["file"]):
            return False                                  # unknown or implausible entry: fetch the page again
        p = self.dir / m["file"]
        return p.is_file() and _sha(p.read_bytes()) == m.get("sha256")

    def page_bytes(self, n, second=False) -> bytes:
        m = self.state["pages_second" if second else "pages"].get(str(n))
        if not m:
            raise StoreError(f"page {n} was never stored")
        b = (self.dir / _stored(m.get("file"))).read_bytes()          # bytes, never text mode: a CR inside a page must survive
        if _sha(b) != m["sha256"]:
            raise StoreError(f"page {n} no longer matches its SHA-256 (file changed on disk)")
        return b

    def detail_bytes(self, row_id):
        m = self.state["details"][row_id]
        return (self.dir / _stored(m.get("file"))).read_bytes()
