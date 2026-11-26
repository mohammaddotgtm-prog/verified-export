"""Run orchestration: fetch every page at a polite pace, archive the exact bytes, verify, publish or refuse.

Outcomes
  PASS    every check passed: the CSV is moved into the output folder (exit code 0)
  FAIL    a check failed: no CSV, a FAIL_ report says why (exit code 1)
  FAILED  the run could not complete (setup problem, the dataset moved, retries exhausted, an unexpected error): no CSV
          (exit code 2)
  PAUSED  the source asked us to stop (rate limit, verification page, signed out): progress kept, resume later (exit code 3)

Pages are requested one at a time with a random wait in [min_delay_s, max_delay_s] before every request after the first.
Server errors and network failures are retried with exponential backoff; blocks are never retried or worked around."""
import errno
import hashlib
import math
import os
import random
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

from . import __version__, rawbytes, roundtrip, writer
from .config import MIN_REMOTE_DELAY_S
from .http import Forbidden, ResponseTooLarge, TransientError
from .model import PageError
from .store import RUN_ID, RunStore, StoreError, new_run_id
from .verify import Scan, compare_pages, locate_byte_issues, time_keys

EXIT = {"PASS": 0, "FAIL": 1, "FAILED": 2, "PAUSED": 3}


class Blocked(Exception):
    """The source signalled a rate limit, a verification page or a signed-out session."""


class RunFailed(Exception):
    pass


class DataMoved(RunFailed):
    pass


def _sha256_file(path):
    """SHA-256 of a file, read in 1 MiB pieces (the CSV can be large)."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _print(*args):
    """print() that cannot fail on a console that cannot show a character (a dataset name with an accent on an ASCII terminal)."""
    text = " ".join(str(a) for a in args)
    try:
        print(text)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "ascii"
        print(text.encode(enc, "replace").decode(enc))


class _Pages:
    """page number -> parsed Page, re-read from the stored bytes on demand (a tiny cache keeps memory flat)."""

    def __init__(self, store, provider, keep=4):
        self.store, self.p, self.keep, self.cache = store, provider, keep, {}

    def __getitem__(self, n):
        if n not in self.cache:
            if len(self.cache) >= self.keep:
                self.cache.pop(next(iter(self.cache)))
            self.cache[n] = self.p.parse_page(rawbytes.decode(self.store.page_bytes(n))[0])
        return self.cache[n]


class Exporter:
    def __init__(self, provider, client, cfg, root=".", log=_print, sleep=time.sleep):
        if not client.loopback and min(cfg["min_delay_s"], cfg["detail_delay_s"], cfg["backoff_base_s"]) < MIN_REMOTE_DELAY_S:
            raise ValueError(f"waits shorter than {MIN_REMOTE_DELAY_S} s are only allowed against a local server (127.0.0.1)")
        self.p, self.client, self.cfg, self.log, self.sleep = provider, client, cfg, log, sleep
        self.root = Path(root)
        self.out_dir, self.raw_dir = self.root / cfg["output_dir"], self.root / cfg["raw_dir"]
        self.rng = random.Random(cfg["seed"])
        self.waits, self.requests, self.blocks = [], 0, []

    # ── requests ────────────────────────────────────────────────────────────────────────────────────
    def _wait(self, lo, hi):
        w = self.rng.uniform(lo, hi)
        self.waits.append(w)
        self.sleep(w)

    def _get(self, req, lo, hi):
        """-> (response, decoded text). Paced; retries 5xx/network errors; raises Blocked without retrying."""
        last = None
        for attempt in range(self.cfg["max_retries"] + 1):
            if self.requests:
                self._wait(lo, hi)
            if attempt:
                self.sleep(self.cfg["backoff_base_s"] * 2 ** (attempt - 1) * (1 + 0.25 * self.rng.random()))
            self.requests += 1
            try:
                resp = self.client.send(req)
            except TransientError as e:
                last = str(e)
                self.log(f"  network problem ({e}); retrying")
                continue
            text, _ = rawbytes.decode(resp.body)
            reason = self.p.blocked(resp, text)
            if reason:
                raise Blocked(reason)
            if resp.status >= 500:
                last = f"HTTP {resp.status} for {req.path}"
                self.log(f"  server error {resp.status}; retrying")
                continue
            if resp.status != 200:
                raise RunFailed(f"unexpected HTTP {resp.status} for {req.path}")
            return resp, text
        raise RunFailed(f"gave up after {self.cfg['max_retries'] + 1} attempts: {last}")

    def _page(self, n, second=False):
        resp, text = self._get(self.p.page_request(n), self.cfg["min_delay_s"], self.cfg["max_delay_s"])
        pg = self.p.parse_page(text)
        self.store.put_page(n, resp, second=second)
        return pg

    def _settings(self):
        req = self.p.settings_request()
        if req is None:
            return None
        _, text = self._get(req, self.cfg["min_delay_s"], self.cfg["max_delay_s"])
        return self.p.parse_settings(text)

    # ── the run ─────────────────────────────────────────────────────────────────────────────────────
    def run(self, resume=None):
        t0 = time.time()
        if resume is not None and not RUN_ID.fullmatch(str(resume)):
            self.run_id = new_run_id()            # never let an untrusted value shape a file name
            return self._finish("FAILED", reason=f"--resume needs a run id like 20260101-120000-abcd, got {str(resume)[:40]!r}", t0=t0)
        self.run_id = resume or new_run_id()
        try:                                       # fail before any request if the results cannot be written
            self.out_dir.mkdir(parents=True, exist_ok=True)
            if not os.access(self.out_dir, os.W_OK | os.X_OK):
                raise PermissionError(f"not writable: {self.out_dir}")
        except OSError as e:
            return self._finish("FAILED", reason=f"the output folder cannot be used: {e}", t0=t0)
        try:
            self.store = RunStore(self.raw_dir, self.run_id, create=not resume)
        except (StoreError, OSError) as e:
            return self._finish("FAILED", reason=str(e), t0=t0)
        st = self.store.state
        if resume:
            was, base = st.get("provider"), st.get("base_url")
            if was != self.p.name or (base and base != self.client.base) or (not base and not self.client.loopback):
                return self._finish("FAILED", reason="this run was started with a different provider or base URL and cannot be "
                                                     "resumed with this one", t0=t0)
        st.update(provider=self.p.name, tool_version=__version__)
        if not self.client.loopback:
            st["base_url"] = self.client.base
        self.log(f"run {self.run_id} ({'resuming' if resume else 'new'}), provider {self.p.name}")
        try:
            return self._run(t0, st)
        except Blocked as e:
            self.blocks.append(str(e))
            st.setdefault("blocks", []).append({"at": datetime.now().isoformat(timespec="seconds"), "reason": str(e)})
            try:
                self.store.save()
            except OSError as err:
                return self._finish("FAILED", reason=f"{e}; progress could not be saved either ({err})", t0=t0)
            return self._finish("PAUSED", reason=str(e), t0=t0)
        except DataMoved as e:
            return self._finish("FAILED", reason=f"the dataset changed while it was being exported ({e}); run again when it is stable", t0=t0)
        except (RunFailed, PageError, StoreError, Forbidden, ResponseTooLarge) as e:
            return self._finish("FAILED", reason=f"{type(e).__name__}: {e}", t0=t0)
        except Exception as e:                  # a provider bug, a full disk, hostile markup: report it, never publish
            return self._finish("FAILED", reason=f"unexpected {type(e).__name__}: {str(e)[:200]}", t0=t0)

    def _run(self, t0, st):
        cfg = self.cfg
        if "before" not in st:
            st["before"] = self._settings()
            self.store.save()
        first = _Pages(self.store, self.p)[1] if self.store.has_page(1) else self._page(1)
        if first.total <= 0 or not first.rows:
            raise RunFailed("the dataset is empty")
        if first.total_capped:
            raise RunFailed(f"the source shows a capped total ({first.total:,}+), so the full dataset cannot be reached this "
                            "way: split it into smaller datasets (e.g. with a filter at the source) and export each")
        if first.pages != max(1, math.ceil(first.total / first.per_page)):
            raise RunFailed(f"page count {first.pages} does not fit {first.total} rows at {first.per_page} per page")
        if first.pages > cfg["max_pages"]:
            raise RunFailed(f"{first.pages} pages is over max_pages ({cfg['max_pages']})")
        self.first = first
        self.log(f"dataset '{first.dataset_name}' ({first.dataset_id}): {first.total} rows, {first.pages} pages")

        for n in range(2, first.pages + 1):
            if self.store.has_page(n):
                continue
            pg = self._page(n)
            if pg.total != first.total:
                raise DataMoved(f"total was {first.total} on page 1 and {pg.total} on page {n}")
            if n % 10 == 0 or n == first.pages:
                self.log(f"  {n}/{first.pages} pages")

        x = {"missing_pages": [n for n in range(1, first.pages + 1) if not self.store.has_page(n)]}
        ignore = time_keys(self.p, first)
        pages = _Pages(self.store, self.p)

        do_dp = cfg["double_pass"] if cfg["double_pass"] != "auto" else first.total > cfg["double_pass_auto_rows"]
        if do_dp:
            diffs = []
            for n in range(1, first.pages + 1):
                diffs += [f"page {n}: {d}" for d in compare_pages(pages[n], self._page(n, second=True), ignore)]
            x["double_pass_diffs"] = diffs
        else:
            x["double_pass_note"] = f"not run ({first.total} rows; on automatically above {cfg['double_pass_auto_rows']})"

        end = self._get(self.p.page_request(1), cfg["min_delay_s"], cfg["max_delay_s"])
        self.store.put_aux("end_page1.html", end[0].body)
        x["end_changes"] = compare_pages(first, self.p.parse_page(end[1]), ignore)
        if (after := self._settings()) is not None or st["before"] is not None:
            x["settings_changes"] = [] if after == st["before"] else [f"before {st['before']!r}, after {after!r}"]
        else:
            x["settings_note"] = "the provider has no settings to snapshot"

        x.update(self._details(pages, first))
        return self._verify(first, pages, x, t0)

    def _details(self, pages, first):
        if self.p.detail_request(first.rows[0].id) is None:
            return {"details": [], "details_note": "not supported by this provider"}
        ids = [r.id for n in range(1, first.pages + 1) for r in pages[n].rows]
        want = self.cfg["detail_sample"]
        if want == "auto":
            want = min(self.cfg["detail_sample_max"], max(10, len(ids) // 50))
        sample = ids if len(ids) <= want else sorted(
            {ids[0], ids[-1]} | set(self.rng.sample(ids[1:-1], max(0, want - 2))), key=ids.index)
        chosen = set(sample)
        rows = {r.id: r for n in range(1, first.pages + 1) for r in pages[n].rows if r.id in chosen}
        out = []
        for rid in sample:
            resp, text = self._get(self.p.detail_request(rid), self.cfg["detail_delay_s"], self.cfg["detail_delay_s"])
            self.store.put_detail(rid, resp)
            out += [(rid, k, v, d) for k, v, d in self.p.compare_detail(rows[rid], text)]
        self.log(f"  detail cross-check: {len(sample)} rows")
        return {"details": out}

    def _verify(self, first, pages, x, t0):
        tmp = self.store.dir / "export.csv.partial"
        sink = writer.StreamingCsv(tmp, self.store.dir / "rows_index.csv", first.columns, csv_safe=self.cfg["csv_safe"])
        scan = Scan(self.p, first, sink)
        try:
            for n in range(1, first.pages + 1):
                if n in x["missing_pages"]:
                    continue
                raw = self.store.page_bytes(n)
                pg = self.p.parse_page(rawbytes.decode(raw)[0])
                located, _, unlocated = locate_byte_issues(self.p, raw, pg)
                scan.page(n, pg, located, unlocated)
        finally:
            sink.close()
        x["roundtrip"], _ = roundtrip.check(tmp, writer.headers(first.columns), sink, first.columns, pages)
        checks = scan.finish(x)
        status = "FAIL" if any(c.status == "FAIL" for c in checks) else "PASS"
        csv_path = None
        if status == "PASS":
            stem = f"{writer.slug(first.dataset_name)}_{writer.slug(first.dataset_id)}" + (f"_{self.cfg['label']}" if self.cfg["label"] else "")
            csv_path = writer.reserve(self.out_dir, f"{stem}_{self.run_id}", ".csv")
            try:
                self._publish(tmp, csv_path)
            except BaseException:
                csv_path.unlink(missing_ok=True)          # never leave the empty reserved name behind
                raise
        else:
            tmp.unlink(missing_ok=True)
        return self._finish(status, t0=t0, checks=checks, csv=csv_path, collected=scan.collected)

    @staticmethod
    def _publish(tmp, csv_path):
        """Move the verified CSV into place in one step: the file appears complete or not at all. When the raw folder and
        the output folder are on different file systems a rename is impossible, so the copy is made next to the target
        first and only that copy is renamed."""
        try:
            os.replace(tmp, csv_path)
        except OSError as e:
            if e.errno != errno.EXDEV:
                raise
            part = csv_path.with_name(f".{csv_path.name}.partial")
            try:
                shutil.copyfile(tmp, part)
                os.replace(part, csv_path)
            finally:
                part.unlink(missing_ok=True)
            tmp.unlink(missing_ok=True)

    # ── reporting ───────────────────────────────────────────────────────────────────────────────────
    def _finish(self, status, t0, reason="", checks=(), csv=None, collected=None):
        f = getattr(self, "first", None)
        rep = {"status": status, "reason": reason, "run_id": self.run_id, "provider": self.p.name, "tool_version": __version__,
               "started_at": datetime.fromtimestamp(t0).isoformat(timespec="seconds"), "runtime_s": round(time.time() - t0, 1),
               "dataset": {"id": f.dataset_id, "name": f.dataset_name} if f else {},
               "expected_total": f.total if f else None, "collected": collected, "pages": f.pages if f else None,
               "per_page": f.per_page if f else None, "columns": [{"key": c.key, "label": c.label} for c in f.columns] if f else [],
               "requests": self.requests, "blocks": self.blocks, "checks": [c.as_dict() for c in checks],
               "csv": str(csv) if csv else None,
               "csv_sha256": _sha256_file(csv) if csv else None,
               "raw_dir": str(self.store.dir) if hasattr(self, "store") else None}
        rep["summary"] = summary(rep)
        rj = rm = None
        try:
            self.out_dir.mkdir(parents=True, exist_ok=True)
            stem = Path(csv).stem if csv else f"{status}_{self.run_id}"
            rj = writer.reserve(self.out_dir, stem, ".report.json")
            rm = writer.reserve(self.out_dir, stem, ".report.md")
            writer.write_json(rj, rep)
            writer.write_text(rm, writer.render_md(rep))
            writer.append_index(self.out_dir, {"finished_at": datetime.now().isoformat(timespec="seconds"), "run_id": self.run_id,
                                               "provider": self.p.name, "label": self.cfg["label"], "dataset": rep["dataset"].get("name", ""),
                                               "dataset_id": rep["dataset"].get("id", ""), "rows_expected": rep["expected_total"],
                                               "rows_collected": collected, "status": status,
                                               "warnings": sum(1 for c in checks if c.status == "WARN"), "csv": rep["csv"] or "",
                                               "report": str(rj)}, csv_safe=self.cfg["csv_safe"])
        except Exception as e:                # the result is already decided; say that it could not be recorded, never raise
            for half in (rj, rm):
                try:
                    if half:
                        half.unlink(missing_ok=True)      # no half-written report is left behind
                except OSError:
                    pass
            rj = rm = None
            rep["summary"] += f"\nWARNING: the report files could not be written ({e})."
        self.log(rep["summary"])
        return {**rep, "report_json": str(rj) if rj else None, "report_md": str(rm) if rm else None, "checks_obj": list(checks), "exit_code": EXIT[status]}


def summary(rep):
    st, checks = rep["status"], rep["checks"]
    fails = [c for c in checks if c["status"] == "FAIL"]
    warns = [c for c in checks if c["status"] == "WARN"]
    if st == "PASS":
        head = f"RESULT: PASS - VERIFIED, {rep['collected']} rows, {rep['csv']}"
        todo = "The CSV is ready. Read any warnings below."
    elif st == "FAIL":
        head = f"RESULT: FAIL - NOT WRITTEN ({len(fails)} check{'s' if len(fails) != 1 else ''} failed)"
        todo = "No CSV was published. Look at the failed checks in the report, fix the cause at the source, run again."
    elif st == "PAUSED":
        head = f"RESULT: PAUSED - NOT WRITTEN: {rep['reason']}"
        todo = (f"Nothing more was sent. Deal with it at the source yourself (after a rate limit, wait well beyond any "
                f"Retry-After). Then: python -m verified_export export ... --resume {rep['run_id']}")
    else:
        head = f"RESULT: FAILED - NOT WRITTEN: {rep['reason']}"
        todo = "No CSV was published. Fix the problem described above and run again."
    lines = [head, f"What to do: {todo}",
             f"Rows: expected {rep['expected_total']}, collected {rep['collected']}; requests {rep['requests']}; "
             f"checks: {sum(1 for c in checks if c['status'] == 'PASS')} passed, {len(warns)} warnings, {len(fails)} failed"]
    lines += [f"{c['status']} {c['name']}: {c['count']} problem{'s' if c['count'] != 1 else ''}"
              + (f", e.g. {c['examples'][0]}" if c["examples"] else "") for c in fails + warns]
    w = max(len(l) for l in lines)
    return "\n".join(["=" * min(w, 100)] + lines + ["=" * min(w, 100)])
