"""The provider interface: everything that is specific to one data source lives behind it.

A provider says which requests it may send (an allowlist), how to ask for page N, how to read a page, and, optionally,
how to snapshot settings that must not change during a run and how to cross-check a row against its detail record.
The engine does the rest: pacing, retries, stopping on blocks, archiving exact bytes, verification and publishing.

Write a provider only for a source whose terms permit automated access and the use you intend. See docs/providers.md."""
import re
from abc import ABC, abstractmethod

from .model import Page, Request, Response, Row
from .schema import ColumnSpec


class Provider(ABC):
    #: short name used in reports and file names
    name = "provider"
    #: (HTTP method, regex matched against the full path+query) pairs. The HTTP client refuses every other request.
    allowlist: tuple = ()
    #: column key -> ColumnSpec. Columns without a spec still get the generic checks.
    schema: dict = {}
    #: column key holding the row id, if the id is also shown as a column (checked against Row.id)
    id_column: str = None

    @abstractmethod
    def page_request(self, page: int) -> Request:
        """The request for data page `page` (1-based)."""

    @abstractmethod
    def parse_page(self, text: str) -> Page:
        """Read one data page. Raise model.PageError if `text` is not a data page."""

    def settings_request(self) -> Request:
        """A read-only request whose answer describes settings that must not change during a run (filters, sort,
        columns...), or None if the source has none."""
        return None

    def parse_settings(self, text: str) -> dict:
        return {}

    def detail_request(self, row_id: str) -> Request:
        """A read-only request for one row's detail record (an independent server code path), or None."""
        return None

    def compare_detail(self, row: Row, text: str) -> list:
        """Compare a list row with its detail record -> [(column_key, verdict, detail)], verdict in ok|mismatch|inconclusive."""
        return []

    def blocked(self, response: Response, text: str) -> str:
        """A reason string if the response means "stop and let a human look" (rate limit, verification page, signed out),
        else None. The engine never retries or works around a block."""
        if response.status == 429:
            return "rate limited (HTTP 429)"
        if response.status in (401, 403):
            return f"not authorised (HTTP {response.status})"
        if response.status == 503 and response.retry_after:      # the source says when to come back: that is a pause, not a retry
            return f"service unavailable, asked us to wait (HTTP 503, Retry-After {response.retry_after[:40]})"
        return None


def compile_allowlist(pairs):
    """[(method, pattern)] -> tuple of (method, compiled regex). Each pattern must match the WHOLE path and query
    (the client uses fullmatch), so a trailing "$" or leading "^" is optional."""
    return tuple((m.upper(), re.compile(p)) for m, p in pairs)


__all__ = ["Provider", "ColumnSpec", "compile_allowlist"]
