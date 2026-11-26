"""Run settings: defaults, a JSON config file, overrides. Unknown keys are rejected.

Pacing has a floor for real hosts: a run against anything other than this machine (127.0.0.1 / localhost) cannot wait
less than MIN_REMOTE_DELAY_S between requests, whatever the config says. The local demo server may run faster."""
import json
import math
from pathlib import Path

MIN_REMOTE_DELAY_S = 1.0

DEFAULTS = {
    "min_delay_s": 2.0,            # random wait between requests: never shorter than this...
    "max_delay_s": 4.0,            # ...nor longer than this
    "max_retries": 3,              # retries for server errors (5xx) and network failures only; never for blocks
    "backoff_base_s": 5.0,         # exponential backoff base for those retries
    "timeout_s": 20.0,
    "detail_sample": "auto",       # rows cross-checked against their detail record: a number, or "auto" (rows // 50, 10..max)
    "detail_sample_max": 100,
    "detail_delay_s": 2.0,         # wait between detail requests
    "double_pass": "auto",         # read every page a second time and compare: true / false / "auto" (above double_pass_auto_rows)
    "double_pass_auto_rows": 2000,
    "max_pages": 5000,             # refuse datasets larger than this many pages
    "output_dir": "output",
    "raw_dir": "raw",
    "label": "",                   # optional tag in output file names (ASCII letters, digits, - and _)
    "csv_safe": True,              # prefix cells that a spreadsheet could run as a formula (see README: CSV safety)
    "seed": None,                  # seed for the random waits and the detail sample (None: random per run)
}


def _number(cfg, key, lo, hi, above=False):
    v = cfg[key]
    if isinstance(v, bool) or not isinstance(v, (int, float)) or (isinstance(v, float) and not math.isfinite(v)):
        raise ValueError(f"{key} must be a number")
    if v > hi or v < lo or (above and v == lo):
        raise ValueError(f"{key} must be {'more than' if above else 'at least'} {lo} and at most {hi}")


def _whole(cfg, key, lo, hi):
    v = cfg[key]
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise ValueError(f"{key} must be a whole number between {lo} and {hi}")


def load(path=None, overrides=None, loopback=False):
    cfg = dict(DEFAULTS)
    if path:
        if not Path(path).is_file():
            raise ValueError(f"config file not found (or not a regular file): {path}")
        try:
            loaded = json.loads(Path(path).read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            raise ValueError(f"config file {path} is not valid JSON: {e}") from e
        if not isinstance(loaded, dict):
            raise ValueError(f"config file {path} must hold a JSON object")
        cfg.update(loaded)
    cfg.update({k: v for k, v in (overrides or {}).items() if v is not None})
    unknown = set(cfg) - set(DEFAULTS)
    if unknown:
        raise ValueError(f"unknown config keys: {', '.join(sorted(unknown))}")
    for k in ("min_delay_s", "max_delay_s", "backoff_base_s", "detail_delay_s"):
        _number(cfg, k, 0, 3600)
    _number(cfg, "timeout_s", 0, 600, above=True)
    _whole(cfg, "max_retries", 0, 10)
    _whole(cfg, "max_pages", 1, 100_000)
    _whole(cfg, "detail_sample_max", 0, 100_000)
    _whole(cfg, "double_pass_auto_rows", 0, 10**9)
    if not 0 <= cfg["min_delay_s"] <= cfg["max_delay_s"]:
        raise ValueError("need 0 <= min_delay_s <= max_delay_s")
    if not loopback and min(cfg["min_delay_s"], cfg["detail_delay_s"], cfg["backoff_base_s"]) < MIN_REMOTE_DELAY_S:
        raise ValueError(f"waits shorter than {MIN_REMOTE_DELAY_S} s are only allowed against a local server (127.0.0.1)")
    if not (isinstance(cfg["double_pass"], bool) or cfg["double_pass"] == "auto"):
        raise ValueError("double_pass must be true, false or \"auto\"")
    ds = cfg["detail_sample"]
    if ds != "auto" and not (isinstance(ds, int) and not isinstance(ds, bool) and ds >= 0):
        raise ValueError("detail_sample must be a whole number or \"auto\"")
    if not isinstance(cfg["csv_safe"], bool):
        raise ValueError("csv_safe must be true or false")
    for k in ("output_dir", "raw_dir"):
        if not isinstance(cfg[k], str) or not cfg[k].strip() or "\0" in cfg[k]:
            raise ValueError(f"{k} must be a folder name")
    if cfg["seed"] is not None and (isinstance(cfg["seed"], bool) or not isinstance(cfg["seed"], (int, str))):
        raise ValueError("seed must be a whole number, a string or null")
    label = cfg["label"]
    if not isinstance(label, str) or len(label) > 40 or not all(c.isascii() and (c.isalnum() or c in "-_") for c in label):
        raise ValueError("label may only contain ASCII letters, digits, - and _ (max 40 characters)")
    return cfg
