"""Small HTTP and text helpers (standard library only)."""

import json
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request


class HttpError(Exception):
    def __init__(self, status, url, body=""):
        url = url.split("?")[0]  # the query can hold a Navidrome key
        super().__init__(f"HTTP {status} for {url}: {body[:200]}")
        self.status, self.url, self.body = status, url, body


USER_AGENT = "reckonerr (+https://github.com/DaCull/reckonerr)"


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: the API key header would go along to wherever it points."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: PLR0917 - urllib's signature
        raise urllib.error.HTTPError(req.full_url, code, f"redirect to {newurl.split('?')[0]} refused", headers, fp)


_opener = urllib.request.build_opener(_NoRedirects)


def open_url(request, timeout=60):
    """An answer to read from bit by bit; HttpError if it's refused."""
    try:
        return _opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as e:
        with e:
            raise HttpError(e.code, request.full_url, str(e.reason)) from None


def http_json(method, url, *, params=None, headers=None, body=None, timeout=60, retries=2):
    """Send a request, decode a JSON answer. Retries connection errors and 429; 5xx
    only for GET (a POST that failed with 500 may still have been carried out)."""
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params, doseq=True)
    data = None if body is None else json.dumps(body).encode()
    hdrs = {"Accept": "application/json", "User-Agent": user_agent(), **(headers or {})}
    if data is not None:
        hdrs["Content-Type"] = "application/json"
    again = (429, 500, 502, 503, 504) if method in ("GET", "HEAD") else (429,)
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
        try:
            with _opener.open(req, timeout=timeout) as r:
                raw = r.read()
                return json.loads(raw) if raw.strip() else None
        except urllib.error.HTTPError as e:
            text = e.read().decode("utf-8", "replace") if e.fp else str(e.reason)
            if e.code in again and attempt < retries:
                time.sleep(2 * (attempt + 1))
                continue
            raise HttpError(e.code, url, text) from None
        except urllib.error.URLError:
            if attempt < retries:
                time.sleep(2 * (attempt + 1))
                continue
            raise
    return None


def user_agent():
    from . import __version__

    return USER_AGENT.replace("reckonerr", f"reckonerr/{__version__}", 1)


def norm(text):
    """Lower case, no accents or punctuation, single spaces."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c)).lower().replace("&", " and ")
    return " ".join(re.sub(r"[^\w\s]", " ", text).split())
