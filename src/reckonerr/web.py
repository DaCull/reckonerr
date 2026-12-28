"""The web page's files, and its session cookie."""

import re
from http.cookies import CookieError, SimpleCookie
from importlib import resources

from .signin import COOKIE, SESSION_S

FILES = {
    "index.html": "text/html; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "app.css": "text/css; charset=utf-8",
    "logo.svg": "image/svg+xml",
}
CLIPS = re.compile(r"https://[a-z0-9.-]+\.dzcdn\.net/[^\s]*")
# the page loads only its own files and Deezer's clips, and nothing may frame it
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
    "media-src 'self' https://*.dzcdn.net; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)
CSRF_HEADER = "X-Reckonerr-Request"  # the page sends it with every change; another site's form can't


def session_token(headers):
    try:
        found = SimpleCookie(headers.get("Cookie") or "").get(COOKIE)
    except CookieError:
        return None
    return found.value if found else None


def cookie(handler, token, max_age=int(SESSION_S)):
    # behind a reverse proxy with TLS the browser must never send it in the clear
    secure = "; Secure" if (handler.headers.get("X-Forwarded-Proto") or "").strip().lower() == "https" else ""
    return f"{COOKIE}={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age={max_age}{secure}"


def serve(handler, path):
    name = "index.html" if path in ("", "/index.html") else path.removeprefix("/web/")
    if name not in FILES:
        handler._send(404, {"error": "not found"})
        return
    body = (resources.files("reckonerr") / "web" / name).read_bytes()
    handler.send_response(200)
    for k, v in (
        ("Content-Type", FILES[name]),
        ("Content-Length", str(len(body))),
        ("Cache-Control", "no-cache"),
        ("X-Content-Type-Options", "nosniff"),
        ("Referrer-Policy", "no-referrer"),
        ("Content-Security-Policy", CSP),
    ):
        handler.send_header(k, v)
    handler.end_headers()
    handler.wfile.write(body)
