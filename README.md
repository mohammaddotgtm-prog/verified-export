# Verified Export

**All-or-nothing extraction of paginated tabular data, with layered verification.**

Verified Export reads a paginated dataset page by page, archives every response exactly as received, checks the
result in two layers, and publishes a CSV **only if every check passes**. Otherwise it publishes nothing and writes a
report explaining what went wrong. It is built for the situations where a partially wrong export is worse than none:
rows silently missing, a column shifted by one, a dataset that changed halfway through, an invalid byte inside a name.

Everything specific to a data source sits behind a small **provider** interface. The project ships with a **synthetic
demo source** (a local server serving an invented company register) and its reference provider, so the whole pipeline,
including every failure path, can be run and tested without touching any real service.

- Pure Python standard library: no runtime dependencies.
- Tested on Python 3.10, 3.11, 3.12 and 3.13.
- 99 automated tests, all offline.

## Contents

- [Installation](#installation)
- [Quick start](#quick-start)
- [What it checks](#what-it-checks)
- [How it works](#how-it-works)
- [Usage](#usage)
- [Writing a provider](#writing-a-provider)
- [Configuration](#configuration)
- [Output files](#output-files)
- [Testing](#testing)
- [CSV safety](#csv-safety)
- [Responsible use](#responsible-use)
- [Security](#security)
- [Known limitations](#known-limitations)
- [Project status](#project-status)
- [Contributing](#contributing)
- [Licence](#licence)

## Installation

Python 3.10 or newer. There are no runtime dependencies.

```bash
git clone https://github.com/mohammaddotgtm-prog/verified-export.git
cd verified-export
python -m venv .venv && . .venv/bin/activate     # optional
pip install .                                    # optional: adds the `verified-export` command
```

You can also run everything straight from the checkout with `python -m verified_export`.

## Quick start

```bash
python -m verified_export demo
```

This starts the synthetic register on `127.0.0.1`, exports its 1,000 invented records and prints a summary:

```
RESULT: PASS - VERIFIED, 1000 rows, output/synthetic-company-register_demo-register_<run>.csv
```

Now break something and watch it refuse to publish:

```bash
python -m verified_export demo --fault swap_page=3          # postcode and phone swapped on one page
python -m verified_export demo --fault duplicate_row=4:10   # a row served twice
python -m verified_export demo --fault edit_after=5         # the data changes during the run
python -m verified_export demo --fault rate_limit_page=7    # HTTP 429: pauses, never retries
```

Each of those ends with `NOT WRITTEN`, the failed check, and the rows it concerns. All the faults are listed in
`verified_export/demo/server.py`.

## What it checks

A single FAIL means no CSV. A WARN is reported but does not block publishing.

**Layer 1: completeness ("did we get everything, exactly once, from a dataset that held still?")**

| Check | Fails when |
|---|---|
| `no_result_cap` | the source shows a capped total such as "10,000+" (the run stops before scraping) |
| `all_pages_fetched` | any page 1..N is missing or no longer matches its SHA-256 |
| `pager_and_totals_consistent` | dataset id, total, page count or page size differ between pages |
| `rows_per_page_counts` | a page has the wrong number of rows (the last page must hold the remainder) |
| `rows_equal_displayed_total` | rows collected ≠ the total the source states |
| `unique_row_ids` | a row id appears twice |
| `columns_stable_and_every_cell_present` | columns differ between pages, or a row lacks a cell |
| `settings_unchanged` | the source's settings (filters, sort, columns) differ before and after the run |
| `total_and_page1_unchanged_at_end` | page 1, re-read at the end, differs (time-wording columns excepted) |
| `double_pass_agreement` | a second full read differs from the first (automatic above 2,000 rows) |
| `invalid_bytes` | bytes that are not valid UTF-8 in an identifying column or header, or widespread (a single one in free text only warns and is exported as a browser shows it, as U+FFFD) |
| `csv_roundtrip_matches_parsed` | the written CSV, read back by an independent strict RFC 4180 reader, differs from any parsed cell |

The dataset changing mid-run (a different total on a later page) stops fetching at once.

**Layer 2: integrity ("is every value plausibly the value for its row and column?")**

| Check | Fails when |
|---|---|
| `row_id_consistency` | a row's id disagrees with another reference to it in the same row (a link, the id column) |
| `required_values_present` | a required cell is blank |
| `column_formats` | a value does not have its declared type (UK company number, postcode, date, £ amount, integer, email, URL, phone, SIC codes, enum). Plausible but unrecognised formats (a day-less date, "Not available") only warn, under `column_formats_uncertain`. |
| `no_junk_in_cells` | HTML/JSON fragments, mojibake, control or zero-width characters, truncation ellipses, template leaks |
| `unique_values` | a column declared unique repeats a value |
| `column_type_consistency` | two or more columns change kind of value on the same page compared with the rest of the dataset (what a shifted row looks like). One column alone warns. |
| `detail_crosscheck` | a sampled row disagrees with its detail record, an independent server code path |

## How it works

```
 provider (one per data source)          engine                                   output
 ┌──────────────────────────────┐   ┌────────────────────────────────────────┐   ┌──────────────────┐
 │ allowlist of read requests   │──▶│ HttpClient: allowlist, exact bytes,    │   │ CSV, moved into  │
 │ page_request(n) / parse_page │   │   no redirects, fixed User-Agent       │   │ place only after │
 │ settings / detail (optional) │   │ paced fetch, retry 5xx, stop on blocks │   │ every check      │
 │ schema: ColumnSpec per column│   │ RunStore: raw bytes + SHA-256, resume  │──▶│ passed           │
 │ blocked(): 429, CAPTCHA, ... │   │ Scan: streaming Layer 1 + 2 checks     │   │ report .json/.md │
 └──────────────────────────────┘   │ StreamingCsv → independent re-read     │   │ exports_index    │
                                    └────────────────────────────────────────┘   └──────────────────┘
```

| Module | Responsibility |
|---|---|
| `provider.py` | The provider interface |
| `http.py` | Allowlisted HTTP client: exact bytes, no redirects followed, errors returned as responses |
| `engine.py` | Paced fetching, retries, blocks, resume, double pass, detail sample, publish or refuse, summary |
| `store.py` | `raw/<run_id>/`: responses as exact bytes with a SHA-256 manifest |
| `verify.py` | Streaming verification: every check above |
| `schema.py` | `ColumnSpec` and the type validators; generic junk detection |
| `rawbytes.py` | Browser-equivalent UTF-8 decoding with a byte-level record of every replacement character |
| `writer.py`, `roundtrip.py` | Streaming CSV writer (UTF-8 with BOM, CRLF, RFC 4180); independent strict reader |
| `htmlparse.py` | Small standard-library HTML tree with browser-like text extraction |
| `diffcsv.py` | Determinism diff of two exports, ignoring time-wording columns |
| `demo/` | Synthetic data generator, local server with fault injection, reference provider |

Design rules: memory stays flat in the number of cells (pages are re-read from disk; per row only its id, a 16-byte
fingerprint and its page position are kept, plus the values of columns declared unique). Output files are never
overwritten. The temporary CSV lives in the run folder, and the verified file replaces an empty placeholder in
`output/` with a single rename, so it appears complete or not at all. If the run folder and `output/` are on different
file systems, the file is copied next to its final name first and only that copy is renamed. If the process is killed
at exactly that moment (power loss, `SIGKILL`), an empty placeholder with the final name can remain: it holds no data
and can be deleted. A failed or interrupted run never leaves a partly written CSV.

## Usage

```bash
python -m verified_export demo [--records N] [--fault NAME=VALUE ...]        # synthetic server + export, one command
python -m verified_export demo-server [--port 8765] [--fault ...]             # the synthetic server on its own
python -m verified_export export --base-url http://127.0.0.1:8765 [--provider demo | package.module:Class]
python -m verified_export export ... --resume <run_id>                        # continue a paused run
python -m verified_export diff output/a.csv output/b.csv                      # are two exports identical?
```

Common options: `--config file.json`, `--label NAME` (added to file names), `--seed S` (reproducible waits and
sample), `--output-dir`, `--raw-dir`.

Exit codes: `0` exported · `1` verification failed (no CSV) · `2` could not complete (no CSV; also bad settings) · `3`
paused by the source (resumable). `diff` returns `0` for identical exports, `1` for different ones, `2` if it cannot
read a file.

When the source signals a block (HTTP 429, a verification page, a signed-out session), the run stops at once, sends
nothing more, and keeps every page fetched so far. Deal with it yourself, wait, then resume with `--resume <run_id>`.
Pages already stored are reused only if their hash still matches, and a resumed run produces a byte-identical CSV.

## Writing a provider

A provider is a small class. See [docs/providers.md](docs/providers.md) for the full guide, and
`verified_export/demo/provider.py` for a complete example.

```python
from verified_export.provider import Provider, compile_allowlist
from verified_export.model import Request, Page, Column, Row
from verified_export.schema import ColumnSpec

class MyProvider(Provider):
    name = "my-source"
    allowlist = compile_allowlist([("GET", r"/api/items\?page=[0-9]+$")])
    schema = {"id": ColumnSpec("identifier", required=True, unique=True, identifying=True),
              "created": ColumnSpec("date")}
    id_column = "id"

    def page_request(self, page):
        return Request("GET", f"/api/items?page={page}")

    def parse_page(self, text):
        ...  # return Page(...); raise model.PageError if `text` is not a data page
```

```bash
python -m verified_export export --base-url https://data.example.com --provider mypackage.providers:MyProvider
```

**Only write a provider for a source whose terms allow automated access and the use you intend.** The framework
paces requests and stops on blocks, but it cannot make an access permitted.

## Configuration

A JSON file passed with `--config`. Unknown keys, wrong types and out-of-range values are rejected with a plain message
and exit code 2.

| Key | Default | Meaning |
|---|---|---|
| `min_delay_s`, `max_delay_s` | 2.0, 4.0 | random wait before every request after the first. **At least 1.0 s against any host other than this machine.** |
| `max_retries`, `backoff_base_s` | 3, 5.0 | retries with exponential backoff, for server errors (5xx) and network failures only; never for blocks |
| `timeout_s` | 20 | per request, in seconds (above 0, at most 600) |
| `detail_sample`, `detail_sample_max`, `detail_delay_s` | `"auto"`, 100, 2.0 | rows cross-checked against their detail record (`auto` = rows ÷ 50, at least 10) |
| `double_pass`, `double_pass_auto_rows` | `"auto"`, 2000 | read every page twice and compare |
| `max_pages` | 5000 | refuse larger datasets |
| `output_dir`, `raw_dir` | `output`, `raw` | where files go |
| `label` | `""` | tag in output file names: ASCII letters, digits, `-` and `_`, at most 40 characters |
| `csv_safe` | `true` | neutralise cells a spreadsheet could run as a formula (see [CSV safety](#csv-safety)) |
| `seed` | random | seed for the waits and the sample |

`examples/config.example.json` is a starting point.

## Output files

| Path | Contents |
|---|---|
| `output/<dataset>_<id>[_<label>]_<run>.csv` | the export: UTF-8 with BOM, CRLF line ends, RFC 4180 quoting, cells as displayed (with `csv_safe`, formula-like cells carry a leading `'`) |
| `output/<same>.report.json` / `.md` | every check with its result, examples of problems, counts, timings, request numbers |
| `output/FAIL_<run>.report.*`, `FAILED_<run>.report.*`, `PAUSED_<run>.report.*` | written instead of a CSV |
| `output/exports_index.csv` | one line per run, appended, never rewritten |
| `raw/<run_id>/` | `pages/` (exact bytes), `details/`, `aux/` (the end-of-run re-read of page 1), `state.json` (SHA-256 manifest), `rows_index.csv` (CSV row → source page) |

`output/` and `raw/` hold the exported data. They are git-ignored, so keep them out of version control and shared
folders, and delete them when you no longer need them.

## Testing

```bash
python -m unittest discover -s tests -t .
```

The 99 tests run offline in about 30 seconds. They cover:

- **End to end** (`tests/test_end_to_end.py`): full runs against the synthetic server. These cover the happy path,
  determinism, output that is never overwritten, the double pass, pacing bounds, pause on HTTP 429 or a CAPTCHA page
  (never retried, nothing sent after), resume (stored pages reused, a tampered page re-fetched, byte-identical CSV),
  retry on 5xx, an allowlist violation (never sent), path-safe resume ids, and every injected fault refused by the
  right check with no CSV left behind.
- **Units** (`tests/test_units.py`): validators, junk detection, byte-level decoding, the CSV round trip (with
  deliberately tricky values), the HTTP client (exact bytes, redirects not followed, allowlist), the pacing floor,
  the diff, the type-consistency rule, the CLI, and a guard that every domain in the project is reserved or an
  official reference.
- **Hardening** (`tests/test_hardening.py`): formula neutralisation and its exact reversal, publishing across file
  systems, unexpected errors becoming a clean `FAILED` run, run-id and manifest validation, resume checks, configuration
  validation, response-size and plain-http limits, deeply nested markup.

## CSV safety

The cells come from a source you do not control. Spreadsheet programs may run a cell that starts with `=`, `+`, `-` or
`@` (or a tab or carriage return) as a formula, which can leak data or run commands. By default (`csv_safe: true`) such a
cell is written with a leading apostrophe: `=1+1` becomes `'=1+1`. Plain numbers (`-5`, `+1.5`) are left alone, and the
same protection applies to column headers and to `exports_index.csv`.

- The step is exactly reversible: the independent round-trip reader strips the apostrophe and compares the original
  value, and it fails the run if any cell that could still run as a formula is found in the written file.
- The apostrophe is visible if you read the file with a program other than a spreadsheet. Set `"csv_safe": false` if
  you need the values byte for byte and you handle the file only with tools that treat cells as plain text.
- This protects the CSV only. The raw pages in `raw/` are exact copies of what the source sent.

## Responsible use

Verified Export is a tool for reading data you are entitled to read, in a way the source permits.

- **Check the terms.** Before writing or running a provider for any real service, read its terms of use and any data
  licence. Many services prohibit automated access or reuse of their data, and such terms can be enforceable. If the
  terms do not allow your use, do not do it.
- **Be gentle.** Requests are sequential and paced. The floor of at least 1 second between requests to any
  non-local host cannot be lowered through the config file or the command line, and `Exporter` refuses to start below
  it. It does not apply to `localhost`, so do not tunnel a remote service to `localhost` to get around it. Prefer official APIs and bulk downloads where they exist.
- **Stop when asked.** Rate limits, verification pages and sign-out pages stop the run, and the engine never retries
  or works around them. Do not write providers that rotate identities, disguise the client, or solve CAPTCHAs.
  Contributions that do so will not be accepted.
- **Personal data.** Company datasets often contain personal data (directors' names, contact details). Under UK and
  EU GDPR you need a lawful basis to process it, and you must secure it, minimise it and keep it no longer than needed.

## Security

See [SECURITY.md](SECURITY.md) for reporting a vulnerability and for the threat model. In short: requests are limited
to the provider's allowlist and checked before they leave the process, redirects are never followed, the User-Agent
and Host headers cannot be replaced, remote hosts need https, response sizes are capped, no credentials are handled by
the framework, the demo server binds to `127.0.0.1` only, untrusted values never shape file paths, and cells are
neutralised against spreadsheet formulas.

## Known limitations

- **One provider interface, HTML or text pages.** The demo provider reads HTML tables. Sources that need a browser,
  scripts or authentication flows are out of scope for the framework itself.
- **Sequential and slow by design.** Requests are one at a time with a randomised wait (at least 1 s for remote hosts).
  Large datasets take a long time.
- **Verification is only as good as the schema.** The completeness checks work on any provider; the integrity checks
  (formats, types, uniqueness) need a `ColumnSpec` per column. Undeclared columns get only the generic checks.
- **A source can still be wrong consistently.** The checks detect inconsistency within a run and against the detail
  records the provider exposes. They cannot know that a source's data is true.
- **Rate-limit detection is the provider's job.** The defaults cover HTTP 429, 401/403 and 503 with `Retry-After`. A source that signals
  a block in another way needs a `blocked()` override.
- **No Windows or macOS CI.** Tests run on Linux in CI. The code uses only the standard library and portable paths, but
  other platforms are untested.
- **Pathological input.** Responses are capped at 32 MiB and parsing is linear, but there is no overall time limit for
  a single page; a hostile source can still make a run slow.
- **Junk detection is bounded.** An HTML tag longer than 500 characters inside a cell is not recognised as an HTML fragment
  (the bound keeps the check linear on hostile input).
- **Proxies.** Standard proxy environment variables (`HTTPS_PROXY` and friends) are honoured by the HTTP client.
- **Early software.** Interfaces may change before 1.0.

## Project status

Version 0.1.0. Early, small, maintained by its author. The interfaces may change before 1.0.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

## Licence

Licensed under the [Apache License, Version 2.0](LICENSE). See [NOTICE](NOTICE).
