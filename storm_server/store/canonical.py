"""Canonical forms, so that the same thing is stored once.

A page is identified by its canonical URL. Two URLs are the same page when they differ
only in ways that cannot change what a server returns, or that only track the visit:

* scheme and host case, a trailing dot on the host, the default port
* percent-encoding of characters that need none, and the case of `%xx` escapes
* `.` and `..` path segments; an empty path is `/`
* the order of query parameters, an empty query (`?`), and tracking parameters
  (`utm_*`, `gclid`, `fbclid`, …)
* the fragment (`#section`): it never reaches the server. Except hash routes
  (`#/path`, `#!/path`), where single-page applications put the page itself.

Path, query and fragment are otherwise kept as they are, case included: `/Page` and
`/page`, `/a` and `/a/`, `www.` and no `www.` can be different pages.
"""

import hashlib
import re
import unicodedata
from typing import Iterable
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

#: Query parameters that only say where a visitor came from.
TRACKING_PARAMS = frozenset(
    {
        "gclid", "gclsrc", "dclid", "gbraid", "wbraid", "fbclid", "msclkid", "yclid", "twclid",
        "igshid", "mc_cid", "mc_eid", "_ga", "_gl", "_hsenc", "_hsmi", "mkt_tok", "oly_anon_id",
        "oly_enc_id", "vero_id", "rb_clickid", "s_cid", "ref_src", "ref_url", "li_fat_id", "srsltid",
    }
)
TRACKING_PREFIXES = ("utm_", "pk_", "mtm_", "hsa_")
DEFAULT_PORTS = {"http": 80, "https": 443}
#: RFC 3986 unreserved characters never need percent-encoding.
_UNRESERVED = re.compile(r"%([0-9A-Fa-f]{2})")
_UNRESERVED_CHARS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")


def _normalize_escapes(part: str) -> str:
    """Decode escapes of unreserved characters; upper-case the rest."""

    def fix(match):
        char = chr(int(match.group(1), 16))
        return char if char in _UNRESERVED_CHARS else "%" + match.group(1).upper()

    return _UNRESERVED.sub(fix, part)


def _remove_dot_segments(path: str) -> str:
    out = []
    for segment in path.split("/"):
        if segment == "..":
            if len(out) > 1:
                out.pop()
        elif segment != ".":
            out.append(segment)
    result = "/".join(out)
    if path.endswith(("/.", "/..")):
        result += "/"
    return result if result.startswith("/") else "/" + result


def _is_tracking(name: str) -> bool:
    lowered = name.lower()
    return lowered in TRACKING_PARAMS or lowered.startswith(TRACKING_PREFIXES)


def canonical_url(url: str) -> str:
    url = (url or "").strip()
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        return url
    host = (parts.hostname or "").rstrip(".")
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        pass
    host = host.lower()
    if ":" in host:  # IPv6
        host = f"[{host}]"
    netloc = host
    if parts.port and parts.port != DEFAULT_PORTS.get(scheme):
        netloc += f":{parts.port}"
    if parts.username:
        userinfo = parts.username + (f":{parts.password}" if parts.password else "")
        netloc = f"{userinfo}@{netloc}"

    path = _remove_dot_segments(_normalize_escapes(parts.path or "/"))
    # Escape what a path cannot carry raw (spaces, non-ASCII). Existing escapes stay:
    # `%2F` is not `/`.
    path = quote(path, safe="/:@!$&'()*+,;=-._~%")

    params = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not _is_tracking(k)]
    params.sort()
    query = urlencode(params, quote_via=quote, safe="/:@!$'()*+,;-._~")

    fragment = parts.fragment
    keep_fragment = fragment.startswith(("/", "!"))
    return urlunsplit((scheme, netloc, path, query, fragment if keep_fragment else ""))


_SPACE = re.compile(r"\s+")


def normalize_text(text: str) -> str:
    """Unicode NFC, whitespace collapsed and trimmed: what makes two texts the same."""
    return _SPACE.sub(" ", unicodedata.normalize("NFC", text or "")).strip()


def text_hash(text: str) -> str:
    return hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest()


def identity_hash(parts: Iterable) -> str:
    return hashlib.sha256("\x1f".join(str(p) for p in parts).encode("utf-8")).hexdigest()
