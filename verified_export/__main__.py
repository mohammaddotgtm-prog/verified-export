"""Command line.

  python -m verified_export demo [--records N] [--fault NAME=VALUE ...]      start the synthetic server and export from it
  python -m verified_export demo-server [--port 8765] [--records N] [--fault ...]   run the synthetic server only
  python -m verified_export export --base-url URL [--provider demo | package.module:Class] [--resume RUN_ID] [...]
  python -m verified_export diff A.csv B.csv                                  compare two exports (ignores time columns)

Exit codes: 0 exported, 1 verification failed (no CSV), 2 could not complete (also: bad settings, `diff` could not read a file),
3 paused by the source (resumable). `diff` exits 0 when the exports are identical and 1 when they differ."""
import argparse
import csv
import importlib
import sys
import time

from . import config, diffcsv
from .engine import Exporter
from .http import HttpClient
from .provider import Provider

MAX_DEMO_RECORDS = 100_000
PROVIDERS = {"demo": "verified_export.demo.provider:DemoProvider"}


def load_provider(spec):
    path = PROVIDERS.get(spec, spec)
    if ":" not in path:
        print(f"configuration problem: --provider must be one of {', '.join(PROVIDERS)} or package.module:ClassName, got {spec!r}",
              file=sys.stderr)
        raise SystemExit(2)
    mod, cls = path.split(":", 1)
    return getattr(importlib.import_module(mod), cls)()


def faults(items):
    out = {}
    for it in items or []:
        k, _, v = it.partition("=")
        out[k.strip()] = v.strip() or "1"
    return out


def _setup_problem(e):
    print(f"configuration problem: {e}", file=sys.stderr)
    return {"exit_code": 2}


def export(provider, base_url, a, quiet_wait=False):
    try:
        client = HttpClient(base_url, provider.allowlist)
    except ValueError as e:
        return _setup_problem(e)
    over = {"label": a.label, "seed": a.seed, "output_dir": a.output_dir, "raw_dir": a.raw_dir}
    if quiet_wait:   # the local demo: short waits are allowed against 127.0.0.1 only (config enforces it)
        over.update(min_delay_s=0.05, max_delay_s=0.15, detail_delay_s=0.05, backoff_base_s=0.2)
    try:
        cfg = config.load(a.config, over, loopback=client.loopback)
    except ValueError as e:
        return _setup_problem(e)
    try:
        exporter = Exporter(provider, client, cfg, root=".")
    except ValueError as e:
        return _setup_problem(e)
    return exporter.run(resume=a.resume)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m verified_export", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", help="JSON config file (see README: Configuration)")
    common.add_argument("--label")
    common.add_argument("--seed")
    common.add_argument("--resume", metavar="RUN_ID")
    common.add_argument("--output-dir")
    common.add_argument("--raw-dir")
    demo_args = argparse.ArgumentParser(add_help=False)
    demo_args.add_argument("--records", type=int, default=1000)
    demo_args.add_argument("--fault", action="append", metavar="NAME=VALUE", help="inject a fault (see verified_export/demo/server.py)")

    d = sub.add_parser("demo", parents=[common, demo_args], help="start the synthetic server and export from it")
    s = sub.add_parser("demo-server", parents=[demo_args], help="run the synthetic server")
    s.add_argument("--port", type=int, default=8765)
    e = sub.add_parser("export", parents=[common], help="export from a provider")
    e.add_argument("--base-url", required=True)
    e.add_argument("--provider", default="demo")
    df = sub.add_parser("diff", help="compare two exports")
    df.add_argument("a")
    df.add_argument("b")
    a = ap.parse_args(argv)
    if a.cmd in ("demo", "demo-server") and not 1 <= a.records <= MAX_DEMO_RECORDS:
        return _setup_problem(f"--records must be between 1 and {MAX_DEMO_RECORDS:,}")["exit_code"]
    if a.cmd == "demo-server" and not 0 <= a.port <= 65535:
        return _setup_problem("--port must be between 0 and 65535")["exit_code"]

    if a.cmd == "diff":
        try:
            same, skipped, probs = diffcsv.diff(a.a, a.b)
        except (OSError, UnicodeDecodeError, csv.Error) as e:
            print(f"cannot compare: {e}", file=sys.stderr)
            return 2
        print("IDENTICAL" if same else "DIFFERENT", f"(ignored time columns: {', '.join(skipped) or 'none'})")
        print("\n".join(probs[:50]))
        return 0 if same else 1
    if a.cmd == "demo-server":
        from .demo.server import serve
        srv, _, url = serve(a.port, a.records, faults=faults(a.fault))
        print(f"synthetic register on {url}/records?page=1 (Ctrl+C to stop)")
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass
        finally:
            srv.shutdown()
            srv.server_close()
        return 0
    if a.cmd == "demo":
        from .demo.server import serve
        srv, _, url = serve(0, a.records, faults=faults(a.fault))
        try:
            return export(load_provider("demo"), url, a, quiet_wait=True)["exit_code"]
        finally:
            srv.shutdown()
            srv.server_close()
    try:
        provider = load_provider(a.provider)
        if not isinstance(provider, Provider):
            raise TypeError("it is not a verified_export.provider.Provider")
    except Exception as e:                  # a provider is user code: any way it can fail to load is a setup problem
        return _setup_problem(f"cannot load provider {a.provider!r}: {type(e).__name__}: {e}")["exit_code"]
    return export(provider, a.base_url, a)["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
