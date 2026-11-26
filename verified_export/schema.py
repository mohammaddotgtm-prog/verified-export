"""Column specifications and cell validators.

A provider declares a ColumnSpec per column it knows. A validator returns None (fine), a string starting with UNSURE
(plausible but unrecognised format: a warning), or any other string (clearly wrong: a failure). Every column, declared
or not, also gets the generic junk checks."""
import datetime as dt
import re
from collections import Counter
from dataclasses import dataclass

UNSURE = "unsure: "

REL = re.compile(r"\b(?:\d+|an?)\s+(?:second|minute|hour|day|week|month|year)s?\s+ago\b|\b(?:yesterday|today|just now)\b", re.I)
DATE_FORMATS = ("%d %B %Y", "%d %b %Y", "%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%d.%m.%Y")

RE_UK_COMPANY = re.compile(r"(?:\d{8}|(?:SC|NI|OC|SO|NC|LP|SL|NL|FC|SF|NF|GE|IP|SP|RS|CE|CS|SE|ZC|SA|SI|NO|NP|NZ|AC|SR|R0|PC|IC|SG|GS)\d{6})")
RE_UK_POSTCODE = re.compile(r"[A-Z]{1,2}\d[A-Z\d]? ?\d[A-Z]{2}")
RE_EMAIL = re.compile(r"[^@\s,;]+@[^@\s,;]+\.[A-Za-z]{2,}")
RE_URL = re.compile(r"(?:https?://)?[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+(?:[/?#]\S*)?")
RE_PHONE = re.compile(r"\+?[\d ()\-]{7,22}")
RE_PHONE_EXT = re.compile(r"\s*(?:x|ext\.?)\s*\d{1,6}$", re.I)
RE_MONEY_GBP = re.compile(r"-?\(?£(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?[KMB]?\)?")
RE_INT = re.compile(r"-?\d{1,3}(?:,\d{3})*|-?\d+")
RE_SIC = re.compile(r"[^()\n]+\((\d{5})\)(?:, [^()\n]+\((\d{5})\))*")
RE_SIC_CODE = re.compile(r"\((\d{5})\)")
RE_MONTH_YEAR = re.compile(r"[A-Za-z]{3,9}\s+\d{4}|\d{4}")
RE_PLAIN_LABEL = re.compile(r"[A-Za-z][A-Za-z &/'().\-]{0,59}")
NOT_DISCLOSED = {"n/a", "na", "not available", "unreported", "not disclosed", "undisclosed", "confidential", "not given"}

# Junk that must never appear inside a displayed cell value
JUNK = [
    ("HTML fragment", re.compile(r"</?[A-Za-z][^<>]{0,500}>|&(?:[a-z]+|#[0-9]+);")),
    ("JSON fragment", re.compile(r'^\s*[\[{]\s*"|"\w+"\s*:\s*["{\[\d]')),
    ("encoding junk", re.compile("�|Ã[\u0080-¿]|â€|Â[\u00a0-¿]")),
    ("control/zero-width char", re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\u200b-\u200f\u2028\u2029\ufeff]")),
    ("truncated (ellipsis)", re.compile(r"(?:…|\.\.\.)\s*$")),
    ("template/placeholder leak", re.compile(r"\{\{|\}\}|\[object Object\]|^(?:undefined|null|NaN|None)$")),
]

TYPES = ("text", "identifier", "uk_company_number", "uk_postcode", "date", "money_gbp", "integer", "email", "url", "phone",
         "enum", "sic_codes", "relative_time")


@dataclass(frozen=True)
class ColumnSpec:
    type: str = "text"
    required: bool = False         # a blank cell is a failure
    unique: bool = False           # no two rows may share a non-blank value
    identifying: bool = False      # damage here is never tolerated (e.g. invalid bytes fail instead of warn)
    values: tuple = ()             # allowed values for type "enum" (case-insensitive)
    time_relative: bool = False    # changes with the calendar ("3 days ago"): ignored when comparing two reads
    multiline: bool = False        # line breaks are legitimate in this column

    def __post_init__(self):
        if self.type not in TYPES:
            raise ValueError(f"unknown column type {self.type!r}; expected one of {', '.join(TYPES)}")
        if self.type == "enum" and not self.values:
            raise ValueError("an enum column needs its allowed values")


def parse_date(s):
    s = s.strip()
    if not re.match(r"\d{1,4}[ /.\-]", s):
        return None
    for f in DATE_FORMATS:
        try:
            return dt.datetime.strptime(s, f).date()
        except ValueError:
            pass
    return None


def _date(v):
    d = parse_date(v)
    if d is not None:
        return None if dt.date(1800, 1, 1) <= d <= dt.date.today() + dt.timedelta(days=3660) else f"implausible date {d}"
    if RE_MONTH_YEAR.fullmatch(v.strip()):
        return UNSURE + f"date has no day: '{v.strip()}'"
    return "not a date"


def _money(v):
    if v.strip().lower() in NOT_DISCLOSED:
        return UNSURE + f"amount shown as '{v.strip()}'"
    return None if RE_MONEY_GBP.fullmatch(v) else "not a £ amount"


def _phone(v):
    parts = re.split(r"\s*[/;]\s*", RE_PHONE_EXT.sub("", v))
    return None if all(RE_PHONE.fullmatch(p) for p in parts) else "not a phone number"


def _email(v):
    return None if all(RE_EMAIL.fullmatch(p) for p in re.split(r"\s*[;,]\s*", v)) else "not an email address"


def _sic(v):
    if v.strip().lower() in NOT_DISCLOSED:
        return UNSURE + f"SIC shown as '{v.strip()}'"
    if not RE_SIC.fullmatch(v):
        return "not 'Description (nnnnn)[, ...]' SIC codes"
    if any(not 1 <= int(c[:2]) <= 99 for c in RE_SIC_CODE.findall(v)):
        return "SIC division out of range"
    return None


def _rx(rx, msg):
    return lambda v: None if rx.fullmatch(v) else msg


def _enum(spec):
    allowed = {x.lower() for x in spec.values}

    def check(v):
        if v.lower() in allowed:
            return None
        if "\n" in v:
            return f"multi-line value '{v}'"
        if RE_PLAIN_LABEL.fullmatch(v) and signature(v) == "text":
            return UNSURE + f"unrecognised value '{v}'"
        return f"'{v}' looks like {signature(v)} data, not one of the allowed values"
    return check


def _relative(v):
    return None if REL.search(v) or parse_date(v) else UNSURE + "no relative time or date found"


_BY_TYPE = {
    "uk_company_number": _rx(RE_UK_COMPANY, "not a UK company number"),
    "uk_postcode": _rx(RE_UK_POSTCODE, "not a UK postcode"),
    "date": _date, "money_gbp": _money, "integer": _rx(RE_INT, "not a whole number"), "email": _email,
    "url": lambda v: None if RE_URL.fullmatch(v) and " " not in v else "not a website address",
    "phone": _phone, "sic_codes": _sic, "relative_time": _relative,
}


def validator(spec: ColumnSpec):
    """-> function(value) -> None | message, for non-blank values. None for types with no format (text, identifier)."""
    if spec.type == "enum":
        return _enum(spec)
    return _BY_TYPE.get(spec.type)


def signature(v):
    """A coarse value type, used to spot shifted or swapped columns in columns without a declared type."""
    if v == "":
        return "empty"
    for name, rx in (("integer", RE_INT), ("money", RE_MONEY_GBP), ("postcode", RE_UK_POSTCODE), ("email", RE_EMAIL),
                     ("company number", RE_UK_COMPANY), ("phone", RE_PHONE)):
        if rx.fullmatch(v):
            return name
    if parse_date(v):
        return "date"
    if RE_URL.fullmatch(v) and "." in v and " " not in v:
        return "url"
    return "text"


def dominant(counter: Counter):
    """-> (signature, share) of the most common non-empty signature, or (None, 0.0)."""
    c = Counter({k: n for k, n in counter.items() if k != "empty"})
    if not c:
        return None, 0.0
    sig, n = c.most_common(1)[0]
    return sig, n / sum(c.values())


def generic_problems(v, multiline=False):
    out = [name for name, rx in JUNK if rx.search(v)]
    if "\n" in v and not multiline:
        out.append("unexpected line break")
    return out
