"""A small HTTP client for providers: one base URL, an allowlist, exact bytes, no redirects.

* Only requests matching the provider's allowlist are sent; anything else raises Forbidden before it leaves the process.
* Redirects are never followed (a redirect to a sign-in page must not be read as data); the 3xx comes back as a Response.
* HTTP error statuses come back as Responses too, so the engine can tell a rate limit (never retried) from a server
  error (retried with backoff). Network failures raise TransientError.
* Requests identify the tool honestly in the User-Agent. Nothing here hides, rotates or disguises the client.
* Remote hosts need https. Plain http is accepted only for this machine (127.0.0.1 / localhost / ::1), and a base URL may not
  carry a user name or password.
* A response larger than MAX_RESPONSE_BYTES is refused instead of being read into memory."""
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from . import __version__
from .model import Request, Response

USER_AGENT = f"verified-export/{__version__} (automated, paced export tool)"
MAX_RESPONSE_BYTES = 32 * 1024 * 1024


class Forbidden(Exception):
    """A request outside the provider's allowlist."""


class TransientError(Exception):
    """A network-level failure (connection refused/reset, timeout, DNS)."""


class ResponseTooLarge(Exception):
    """The response body is larger than the client's limit."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def check_allowed(allowlist, method, path):
    if not path.startswith("/") or "://" in path:
        raise Forbidden(f"request path must be relative to the base URL: {path[:80]!r}")
    if not any(m == method.upper() and rx.fullmatch(path) for m, rx in allowlist):
        raise Forbidden(f"request not on the provider's allowlist: {method} {path[:80]}")


_TOKEN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")      # RFC 9110 header field name
_BAD_VALUE = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")         # control characters (a tab is allowed)
_REFUSED_HEADERS = {"user-agent": "the User-Agent identifies this tool and cannot be replaced",
                    "host": "the Host header is fixed by the base URL and cannot be replaced"}


def _check_headers(headers):
    for k, v in (headers or {}).items():
        if not isinstance(k, str) or not _TOKEN.fullmatch(k):
            raise Forbidden(f"not a valid header name: {k!r}")
        if k.lower() in _REFUSED_HEADERS:
            raise Forbidden(_REFUSED_HEADERS[k.lower()])
        if not isinstance(v, str) or _BAD_VALUE.search(v):
            raise Forbidden(f"not a valid value for header {k!r}")


class HttpClient:
    def __init__(self, base_url, allowlist, timeout_s=20.0, headers=None, max_bytes=MAX_RESPONSE_BYTES):
        u = urllib.parse.urlsplit(base_url)
        if u.scheme not in ("http", "https") or not u.netloc or not u.hostname:
            raise ValueError(f"base URL must be http(s)://host[:port]: {base_url!r}")
        try:
            u.port
        except ValueError:
            raise ValueError(f"the base URL has an invalid port: {base_url!r}") from None
        if u.username is not None or u.password is not None:
            raise ValueError("the base URL must not contain a user name or password")
        if u.query or u.fragment:
            raise ValueError("the base URL must not contain a query or fragment")
        self.base = f"{u.scheme}://{u.netloc}{u.path.rstrip('/')}"
        self.host = u.hostname or ""
        if u.scheme != "https" and not self.loopback:
            raise ValueError("remote hosts must be reached over https (plain http is allowed for 127.0.0.1 only)")
        self.allowlist, self.timeout, self.max_bytes = allowlist, timeout_s, max_bytes
        _check_headers(headers)
        self.headers = {**(headers or {}), "User-Agent": USER_AGENT}
        self._open = urllib.request.build_opener(_NoRedirect).open
        self.sent = []                      # (method, path) of every request sent, in order

    @property
    def loopback(self):
        return self.host in ("127.0.0.1", "localhost", "::1")

    def send(self, req: Request) -> Response:
        check_allowed(self.allowlist, req.method, req.path)
        _check_headers(req.headers)
        self.sent.append((req.method.upper(), req.path))
        r = urllib.request.Request(self.base + req.path, data=req.body, method=req.method.upper(), headers={**self.headers, **req.headers})
        t = time.perf_counter()
        try:
            with self._open(r, timeout=self.timeout) as resp:
                body = self._read(resp)
                return Response(resp.status, resp.geturl(), body, resp.headers.get("Content-Type", ""), (time.perf_counter() - t) * 1000,
                                resp.headers.get("Retry-After", ""))
        except urllib.error.HTTPError as e:            # 3xx (not followed), 4xx, 5xx: returned to the engine to decide
            try:
                body = self._read(e) if e.fp else b""
                h = e.headers
                return Response(e.code, self.base + req.path, body, h.get("Content-Type", "") if h else "",
                                (time.perf_counter() - t) * 1000, h.get("Retry-After", "") if h else "")
            finally:
                e.close()
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            raise TransientError(f"{req.method} {req.path}: {getattr(e, 'reason', e)}") from e

    def _read(self, resp):
        body = resp.read(self.max_bytes + 1)
        if len(body) > self.max_bytes:
            raise ResponseTooLarge(f"the response is larger than {self.max_bytes:,} bytes")
        return body
