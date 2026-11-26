"""Anthropic Pro/Max sign-in (authorization code + PKCE) and token rotation.

A Claude subscription is used instead of an API key: the browser login returns an
access/refresh pair that is sent to /v1/messages as a bearer token. The protocol
constants and callback shapes are the ones Claude Code itself uses.

Anthropic rotates the refresh token on every use, so a replayed refresh can
invalidate the pair. One refresh therefore makes exactly one network attempt, an
ambiguous outcome is reported instead of retried, and concurrent callers (Co-STORM
runs several turns in parallel) are serialised by a thread lock plus a file lock,
so a burst of calls cannot each rotate the same token.

By default the credential is OpenCode's: the Claude login in its database is read
on every call and the rotated pair is written back, so one sign-in serves both and
neither invalidates the other's refresh token. ``--login`` here writes a private
credential instead, which then takes precedence. See ``current_store()``.
"""

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
import time
import webbrowser
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlencode, urlsplit

import requests

CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
AUTHORIZATION_ENDPOINT = "https://claude.ai/oauth/authorize"
REDIRECT_URI = "https://platform.claude.com/oauth/code/callback"
TOKEN_ENDPOINT = "https://platform.claude.com/v1/oauth/token"
OAUTH_SCOPES = (
    "org:create_api_key",
    "user:profile",
    "user:inference",
    "user:sessions:claude_code",
    "user:mcp_servers",
    "user:file_upload",
)

TOKEN_FILENAME = "anthropic_oauth.json"
DEFAULT_TOKEN_DIR = Path.home() / ".costorm"
TOKEN_DIR_ENV = "COSTORM_OAUTH_DIR"

# Refresh this long before the access token expires: long enough that a call
# prepared now cannot expire in flight, short enough not to spend refreshes.
REFRESH_WINDOW_S = 5 * 60
REQUEST_TIMEOUT_S = 30.0
LOCK_TIMEOUT_S = 30.0
USER_AGENT = "claude-cli/2.1.284 (external, cli)"


class OAuthError(Exception):
    """Base class for login and token failures. Never carries token material."""


class OAuthLoginError(OAuthError):
    pass


class OAuthRefreshError(OAuthError):
    """A refresh failed.

    ``ambiguous`` means Anthropic may already have consumed the old refresh
    token, so replaying it is unsafe; ``relogin`` means signing in again is the
    fix.
    """

    def __init__(self, message: str, *, ambiguous: bool = False, relogin: bool = False):
        super().__init__(message)
        self.ambiguous = ambiguous
        self.relogin = relogin


@dataclass(frozen=True)
class Token:
    """A stored credential. ``expires`` is absolute Unix seconds."""

    access: str
    refresh: str
    expires: float

    def needs_refresh(self, now: Optional[float] = None) -> bool:
        return self.expires - (time.time() if now is None else now) <= REFRESH_WINDOW_S


# --------------------------------------------------------------------------- login


def _b64url(data: bytes) -> str:
    import base64

    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def start_login():
    """Return ``(url, verifier, state)`` for a fresh authorization-code login."""
    verifier = _b64url(os.urandom(64))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    state = _b64url(os.urandom(32))
    query = urlencode(
        {
            "code": "true",
            "client_id": CLIENT_ID,
            "response_type": "code",
            "redirect_uri": REDIRECT_URI,
            "scope": " ".join(OAUTH_SCOPES),
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": state,
        }
    )
    return f"{AUTHORIZATION_ENDPOINT}?{query}", verifier, state


def parse_callback(raw: str):
    """Parse a full callback URL, a bare query string, or ``code#state``."""
    text = (raw or "").strip()
    if not text:
        raise OAuthLoginError("nothing was pasted")
    code = state = None
    if "://" in text:
        values = parse_qs(urlsplit(text).query)
        code = (values.get("code") or [None])[0]
        state = (values.get("state") or [None])[0]
    elif text.count("#") == 1:
        code, state = text.split("#", 1)
    else:
        values = parse_qs(text.lstrip("?"))
        code = (values.get("code") or [None])[0]
        state = (values.get("state") or [None])[0]
    if not code or not state:
        raise OAuthLoginError("the pasted value has no code and state")
    return code, state


def _token_headers() -> dict:
    return {
        "content-type": "application/json",
        "accept": "application/json, text/plain, */*",
        "user-agent": USER_AGENT,
    }


def _token_from_payload(payload, *, ambiguous: bool) -> Token:
    access = payload.get("access_token") if isinstance(payload, dict) else None
    refresh = payload.get("refresh_token") if isinstance(payload, dict) else None
    expires_in = payload.get("expires_in") if isinstance(payload, dict) else None
    if not isinstance(access, str) or not access.strip():
        raise _bad_response(ambiguous)
    if not isinstance(refresh, str) or not refresh.strip():
        raise _bad_response(ambiguous)
    if isinstance(expires_in, bool) or not isinstance(expires_in, int) or expires_in <= 0:
        raise _bad_response(ambiguous)
    return Token(access.strip(), refresh.strip(), time.time() + expires_in)


def _bad_response(ambiguous: bool) -> OAuthError:
    if ambiguous:
        return OAuthRefreshError(
            "the token endpoint answered with something unusable after the refresh token "
            "may already have been used; retry, or sign in again with --login",
            ambiguous=True,
        )
    return OAuthError("the token endpoint answered with something unusable")


def exchange_code(code: str, state: str, verifier: str) -> Token:
    """Exchange an authorization code once. No client secret is involved."""
    body = {
        "code": code,
        "state": state,
        "grant_type": "authorization_code",
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "code_verifier": verifier,
    }
    try:
        response = requests.post(
            TOKEN_ENDPOINT, json=body, headers=_token_headers(), timeout=REQUEST_TIMEOUT_S
        )
    except requests.RequestException as exc:
        raise OAuthLoginError(f"could not reach Anthropic's token endpoint: {exc}") from exc
    if response.status_code != 200:
        raise OAuthLoginError(
            f"Anthropic rejected the authorization code (HTTP {response.status_code})"
        )
    try:
        payload = response.json()
    except ValueError as exc:
        raise _bad_response(ambiguous=False) from exc
    return _token_from_payload(payload, ambiguous=False)


def login(open_browser: bool = True) -> Token:
    """Run the interactive login and store the credential."""
    url, verifier, state = start_login()
    print("\nSign in to Claude to let Co-STORM use your subscription.\n")
    print(url + "\n")
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    print("Approve the request, then paste the URL you land on (or the code#state it shows).")
    code, returned_state = parse_callback(input("callback> "))
    if not hmac.compare_digest(returned_state, state):
        raise OAuthLoginError("that callback belongs to a different login; start again")
    token = exchange_code(code, returned_state, verifier)
    save_token(token)
    print(f"Signed in. Credential stored in {token_path()} (mode 600).")
    return token


# --------------------------------------------------------------------------- storage


def token_directory() -> Path:
    """Where a private credential lives: ``$COSTORM_OAUTH_DIR`` or ``~/.costorm``."""
    override = os.environ.get(TOKEN_DIR_ENV)
    return Path(override).expanduser() if override else DEFAULT_TOKEN_DIR


def token_path() -> Path:
    return token_directory() / TOKEN_FILENAME


def _parse_stored(payload) -> Optional[Token]:
    """Validate a stored ``{access, refresh, expires}`` record strictly."""
    if not isinstance(payload, dict):
        return None
    access, refresh, expires = (
        payload.get("access"),
        payload.get("refresh"),
        payload.get("expires"),
    )
    if not isinstance(access, str) or not access.strip():
        return None
    if not isinstance(refresh, str) or not refresh.strip():
        return None
    if isinstance(expires, bool) or not isinstance(expires, (int, float)) or expires <= 0:
        return None
    # OpenCode and Claude Code store the expiry in milliseconds; seconds here.
    seconds = float(expires) / 1000 if float(expires) > 1e11 else float(expires)
    return Token(access.strip(), refresh.strip(), seconds)


@contextmanager
def _file_lock(name: str = "anthropic_oauth.lock"):
    """Serialise refresh between Co-STORM processes."""
    import portalocker

    directory = token_directory()
    directory.mkdir(parents=True, exist_ok=True)
    try:
        directory.chmod(0o700)
    except OSError:
        pass
    lock_file = directory / name
    with portalocker.Lock(str(lock_file), mode="a+", timeout=LOCK_TIMEOUT_S):
        try:
            lock_file.chmod(0o600)
        except OSError:
            pass
        yield


class FileStore:
    """A credential of our own, in ``token_path()``."""

    writable = True

    def describe(self) -> str:
        return f"own login ({token_path()})"

    def read(self) -> Optional[Token]:
        try:
            return _parse_stored(json.loads(token_path().read_text()))
        except (OSError, ValueError):
            return None

    def write(self, token: Token) -> None:
        """Write atomically: same-directory temp file, fsync, 0600, replace."""
        path = token_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {"access": token.access, "refresh": token.refresh, "expires": token.expires}
        )
        temp = path.parent / f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, path)
        except BaseException:
            temp.unlink(missing_ok=True)
            raise

    def delete(self) -> None:
        token_path().unlink(missing_ok=True)


class OpencodeStore:
    """OpenCode's Claude login, read from and written back to its database.

    Sharing the credential rather than copying it is what keeps both tools
    working: Anthropic invalidates the old refresh token on every rotation, so
    whichever side refreshes has to leave the new pair where the other looks.
    """

    writable = True

    def __init__(self, path: Path):
        self.path = path

    def describe(self) -> str:
        return f"OpenCode's Claude login ({self.path})"

    def _connect(self, read_only: bool) -> sqlite3.Connection:
        uri = f"file:{self.path}?mode={'ro' if read_only else 'rw'}"
        connection = sqlite3.connect(uri, uri=True, timeout=LOCK_TIMEOUT_S)
        connection.execute("PRAGMA busy_timeout = 30000")
        return connection

    def _row(self, connection: sqlite3.Connection):
        return connection.execute(
            """
            SELECT id, value FROM credential
             WHERE integration_id = 'anthropic'
               AND json_extract(value, '$.type') = 'oauth'
               AND json_extract(value, '$.refresh') IS NOT NULL
             ORDER BY active DESC, time_updated DESC
             LIMIT 1
            """
        ).fetchone()

    def read(self) -> Optional[Token]:
        try:
            with self._connect(read_only=True) as connection:
                row = self._row(connection)
        except sqlite3.Error:
            return None
        if row is None:
            return None
        try:
            return _parse_stored(json.loads(row[1]))
        except ValueError:
            return None

    def write(self, token: Token) -> None:
        """Replace the stored pair, keeping OpenCode's other fields intact."""
        with self._connect(read_only=False) as connection:
            row = self._row(connection)
            if row is None:
                raise OAuthError("OpenCode's Claude credential disappeared while refreshing")
            payload = json.loads(row[1])
            payload["access"] = token.access
            payload["refresh"] = token.refresh
            payload["expires"] = int(token.expires * 1000)
            connection.execute(
                "UPDATE credential SET value = ?, time_updated = ? WHERE id = ?",
                (json.dumps(payload), int(time.time() * 1000), row[0]),
            )
            connection.commit()

    def delete(self) -> None:
        raise OAuthError(
            "this credential belongs to OpenCode; sign out there instead. "
            "A private Co-STORM login is created by `./costorm --login`."
        )


def opencode_db_path() -> Optional[Path]:
    override = os.environ.get("COSTORM_OPENCODE_DB")
    candidates = (
        [Path(override).expanduser()]
        if override
        else [
            Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
            / "opencode/opencode.db"
        ]
    )
    return next((path for path in candidates if path.exists()), None)


def current_store():
    """Pick the credential to use.

    A private login wins when one exists, so ``--login`` is always decisive;
    otherwise OpenCode's Claude login is shared.
    """
    own = FileStore()
    if os.environ.get(TOKEN_DIR_ENV) or token_path().exists():
        return own
    database = opencode_db_path()
    if database is not None:
        store = OpencodeStore(database)
        if store.read() is not None:
            return store
    return own


def read_token() -> Optional[Token]:
    """Read the credential. Never logs in or refreshes."""
    return current_store().read()


def save_token(token: Token) -> None:
    """Store a freshly issued pair as a private credential."""
    with _file_lock():
        FileStore().write(token)


def delete_token() -> None:
    store = current_store()
    with _file_lock():
        store.delete()
    with _CACHE_LOCK:
        _REFRESHED.clear()


def credentials_present() -> bool:
    return read_token() is not None


# --------------------------------------------------------------------------- refresh

_CACHE_LOCK = threading.Lock()
_REFRESH_LOCK = threading.Lock()
#: Answers for recently rotated refresh tokens, so a thread that arrives late
#: reuses the completed rotation instead of replaying a consumed token.
_REFRESHED = {}


def _post_refresh(refresh_token: str) -> Token:
    body = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": CLIENT_ID,
    }
    try:
        response = requests.post(
            TOKEN_ENDPOINT, json=body, headers=_token_headers(), timeout=REQUEST_TIMEOUT_S
        )
    except requests.RequestException as exc:
        raise OAuthRefreshError(
            "could not reach Anthropic to refresh the token; it was not replayed because it "
            "may already have been used. Retry, or sign in again with --login.",
            ambiguous=True,
        ) from exc

    status = response.status_code
    if status >= 500 or status in (408, 429):
        raise OAuthRefreshError(
            f"token refresh failed with HTTP {status}; it was not replayed because the old "
            "refresh token may already have been used. Retry, or sign in again with --login.",
            ambiguous=True,
        )
    if 400 <= status < 500:
        raise OAuthRefreshError(
            "Anthropic rejected the stored credential. Sign in again with `./costorm --login`.",
            relogin=True,
        )
    if status != 200:
        raise OAuthRefreshError(f"token refresh failed with HTTP {status}", ambiguous=True)
    try:
        payload = response.json()
    except ValueError as exc:
        raise _bad_response(ambiguous=True) from exc
    return _token_from_payload(payload, ambiguous=True)


def usable_token() -> Token:
    """A token safe to send now, refreshed if it is inside the refresh window."""
    store = current_store()
    current = store.read()
    if current is not None and not current.needs_refresh():
        return current

    with _REFRESH_LOCK:
        with _file_lock():
            # Re-read inside the lock: another process, or OpenCode itself, may
            # have rotated the pair while this call waited.
            current = store.read()
            if current is None:
                raise OAuthRefreshError("not signed in. Run `./costorm --login`.", relogin=True)
            if not current.needs_refresh():
                return current
            with _CACHE_LOCK:
                cached = _REFRESHED.get(current.refresh)
            if cached is not None:
                return cached
            token = _post_refresh(current.refresh)
            store.write(token)
            with _CACHE_LOCK:
                _REFRESHED[current.refresh] = token
                while len(_REFRESHED) > 8:
                    _REFRESHED.pop(next(iter(_REFRESHED)))
            return token
