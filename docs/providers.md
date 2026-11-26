# Writing a provider

A provider tells the engine how to talk to one data source. Everything else (pacing, retries, stopping on blocks,
archiving, verification, publishing) is the engine's job, so a provider stays small. `verified_export/demo/provider.py`
is a complete working example (about 100 lines).

## Before you start: is this allowed?

Read the source's terms of use and any data licence. Write a provider only if automated access **and** your intended
use of the data are permitted. Prefer an official API or bulk download if one exists. The framework's pacing and
stop-on-block behaviour make it a polite client, but they do not make an access permitted.

## The interface

```python
class Provider(ABC):
    name: str                      # used in reports and file names
    allowlist: tuple               # compile_allowlist([(method, regex), ...]); everything else is refused
    schema: dict                   # column key -> ColumnSpec (optional per column)
    id_column: str | None          # the column that repeats the row id, if any

    def page_request(self, page: int) -> Request          # required
    def parse_page(self, text: str) -> Page               # required; raise PageError for a non-data page
    def settings_request(self) -> Request | None          # optional: settings that must not change during a run
    def parse_settings(self, text: str) -> dict
    def detail_request(self, row_id: str) -> Request | None   # optional: one row's detail record
    def compare_detail(self, row: Row, text: str) -> list     # [(column_key, "ok" | "mismatch" | "inconclusive", detail)]
    def blocked(self, response: Response, text: str) -> str | None   # default: 429, 401/403, 503 with Retry-After
```

### `allowlist`

List exactly the read requests the provider needs, anchored, with as little freedom as possible
(`r"/records\?page=[0-9]+$"`, not `r"/records.*"`). The HTTP client checks every request before sending it, and also
refuses absolute URLs, so a provider can never be steered to another host.

The client also enforces: https for any host other than this machine; no credentials, query or fragment in the base
URL; no replacement of the `User-Agent` or `Host` headers (other headers are allowed, with valid names and values);
no redirects; a size limit on each response (32 MiB). A request that breaks these rules fails the run before anything
is sent.

### `parse_page`

Return a `Page`:

- `dataset_id`, `dataset_name`: what the source calls the dataset.
- `total`: the total row count the source states. Set `total_capped=True` if it is shown as capped ("10,000+").
- `page`, `pages`, `per_page`: what the source says about pagination. Don't compute these yourself; the checks
  compare them across pages.
- `columns`: `[Column(key, label)]` in display order. Keys must be stable identifiers, never positions.
- `rows`: `[Row(id, cells, id_evidence)]`. `cells` maps column key to the text **as displayed** (use
  `htmlparse.text()` for HTML). Do not escape or clean values yourself: the writer neutralises spreadsheet formulas
  (`csv_safe`) and the round-trip check compares what you returned. `id_evidence` is every other place the row's id appears (link targets, data attributes):
  the checks require them all to agree.

Raise `model.PageError` whenever the text is not a data page (a sign-in page, an error page, a verification page). The
engine treats that as a failure, never as an empty page.

### `blocked`

Return a short reason when a response means "stop and let a human look": rate limits, CAPTCHA or verification pages,
sign-out redirects. Extend the default (429, 401, 403, and 503 with a `Retry-After` header) with whatever the source shows. The engine stops at once,
saves progress, and the run can be resumed later. Never try to get past a block in a provider.

### `schema`

Declare what you know about each column with `ColumnSpec(type, required=..., unique=..., identifying=..., values=...,
time_relative=..., multiline=...)`. Types: `text`, `identifier`, `uk_company_number`, `uk_postcode`, `date`,
`money_gbp`, `integer`, `email`, `url`, `phone`, `enum`, `sic_codes`, `relative_time`. Columns you don't declare still
get the generic junk checks and the type-consistency check. Mark columns that change with the calendar
(`"3 days ago"`) as `time_relative=True`, so re-reads and diffs ignore them.

### Detail cross-check

If the source has a per-row detail view served by a different code path, implement `detail_request` and
`compare_detail`. The engine reads a sample (first row, last row, and a seeded random spread) and fails the run if any
compared value disagrees. Return `inconclusive` when the detail page does not show a value, rather than guessing.

## Errors

Raise `model.PageError` for a page that is not data. Any other exception raised by a provider ends the run as `FAILED`
(exit code 2) with a report and no CSV, so a bug cannot publish partial data; fix the provider, then resume with
`--resume`.

## Testing a provider

Copy the approach in `tests/test_end_to_end.py`: run against a local fake of the source (never the real service in
automated tests), and prove that each kind of corruption you can imagine is refused with no CSV published.
