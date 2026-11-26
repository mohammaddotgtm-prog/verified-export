# Security policy

## Reporting a vulnerability

Please do not open a public issue for a security problem. Use GitHub's private vulnerability reporting (the
repository's **Security** tab, then **Report a vulnerability**), with the affected file or feature, steps to reproduce
and the impact you expect. Do not include real personal data or credentials in a report.

This is a small project maintained by one person, so there is no guaranteed response time. Reports are acknowledged
when read and fixed as soon as practical.

## Threat model

Verified Export runs locally, reads from a data source through a provider, and writes files to local folders.

| Concern | Design |
|---|---|
| Requests to unintended endpoints | Every request must match one of the provider's allowlist patterns in full (whole path and query) and be a relative path. It may not replace the tool's User-Agent or Host header, and header names and values are validated (no control characters other than a tab). This is checked before anything is sent, and absolute URLs are refused, so the base host cannot change. |
| Insecure or ambiguous transport | Remote hosts must be reached over https; plain http is accepted for 127.0.0.1, localhost and ::1 only. A base URL may not contain a user name, password, query or fragment. A response larger than 32 MiB is refused instead of being read into memory. |
| Being redirected (e.g. to a sign-in page) | Redirects are never followed. The 3xx response is returned and treated as an error or a block, never as data. |
| Untrusted input shaping file paths | Run ids must match `YYYYMMDD-HHMMSS-xxxx` completely. Dataset names and ids are reduced to `[a-z0-9-]` before they appear in file names. Labels are restricted to ASCII letters, digits, `-` and `_`. Output names are reserved with exclusive-create and never overwrite. File names in a run's `state.json` must be `pages/…` or `details/…` names the store itself writes, so a tampered manifest cannot point the store at another path. |
| Spreadsheet formula injection | Cells, headers and the run index are written with a leading apostrophe when they start with `=`, `+`, `-`, `@`, a tab or a carriage return (plain numbers excepted), unless `csv_safe` is set to false. The independent round-trip reader fails the run if a cell that could still run as a formula is in the written file. See the README, "CSV safety". |
| Resuming with the wrong source | A resumed run must use the same provider name as the run it continues, and the same base URL if that run used a remote host. Stored pages are reused only if their SHA-256 still matches. |
| Unexpected errors | A provider bug, a full disk or hostile markup ends the run as `FAILED` (exit code 2) with a report and no CSV, and an unusable output folder is detected before the first request. If even the report cannot be written, the result is still returned with a warning instead of an exception. |
| Publishing wrong or partial data | The CSV is written to the run folder and renamed over an empty placeholder in the output folder only after every check passed (across file systems: copied next to its final name, then renamed). It is re-read by an independent strict parser before that. Exceptions remove the placeholder; a process killed at that exact moment can leave an empty placeholder file with the final name, which holds no data. |
| Credentials | The framework never asks for, stores or logs credentials. If a provider needs authentication, it must take it from the environment or the user's tooling, and it must not be committed (see `.gitignore`). Credentials in a base URL are refused. |
| The demo server | Binds to `127.0.0.1` only, serves invented data, read-only (`POST` returns 405). |
| Overloading a source | Sequential requests with a randomised wait. There is a floor of 1 second for any non-local host, for the wait between requests, the detail wait and the retry backoff, that neither configuration nor `Exporter` lets you lower. It does not apply to `localhost`. Retries are bounded (at most 10). Blocks (429, 401/403, 503 with `Retry-After`, verification pages, signed out) stop the run and are never retried. |
| Hostile markup | HTML is parsed by the standard library and read iteratively, so deeply nested markup cannot exhaust the recursion limit, end-tag handling and the junk-detection patterns are linear, and a response over 32 MiB is refused. There is no overall time limit for one page. |

## Handling exported data

`output/` and `raw/` contain everything that was exported, including any personal data in the source. They are
git-ignored. Store them securely, keep them out of shared or synced folders where you can, and delete them when no
longer needed.

## Known limits of the threat model

- The framework does not sandbox a provider. A provider is code you chose to run; review it as you would any dependency.
- A provider may add its own request headers (for example an API token it reads from the environment), apart from the
  User-Agent and Host.
- The HTTP client honours the standard proxy environment variables (`HTTPS_PROXY`, `NO_PROXY`, ...).
- Local files are trusted: someone who can edit your `config` file or the `raw/` folder can change what the tool does.
  Manifest entries are validated and hashes are checked, but this is not a defence against a local attacker.

## Supported versions

Only the latest release on the default branch is supported.
