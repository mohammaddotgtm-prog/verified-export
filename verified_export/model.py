"""Data shapes shared by providers, the engine and the checks."""
from dataclasses import dataclass, field


class PageError(Exception):
    """The response is not a valid data page (wrong shape, a sign-in or verification page, ...)."""


@dataclass(frozen=True)
class Column:
    key: str      # stable machine key (used to find cells; never position)
    label: str    # header text as the source shows it (used as the CSV header)


@dataclass
class Row:
    id: str                                        # the row's identifier as the source states it
    cells: dict                                    # column key -> text exactly as displayed
    id_evidence: set = field(default_factory=set)  # other places the row's id appears (links, data attributes): must all agree


@dataclass
class Page:
    dataset_id: str
    dataset_name: str
    total: int            # total rows the source says the dataset has
    page: int             # this page's number (1-based)
    pages: int            # page count the source says there is
    per_page: int
    columns: list         # [Column] in display order
    rows: list            # [Row]
    total_capped: bool = False   # the source printed a capped total such as "10,000+": the full dataset is not reachable


@dataclass
class Request:
    method: str
    path: str             # path and query, relative to the provider's base URL; always starts with "/"
    body: bytes = None
    headers: dict = field(default_factory=dict)


@dataclass
class Response:
    status: int
    url: str
    body: bytes           # exactly as received
    content_type: str = ""
    elapsed_ms: float = 0.0
    retry_after: str = ""     # the Retry-After header, if the source sent one
