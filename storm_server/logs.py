"""Plain-file logs under $XDG_STATE_HOME/storm/log/. Session data is in the database;
these are for looking at what happened, and may be deleted at any time."""

import json
import threading
from datetime import datetime, timezone

from .store.db import log_dir

_lock = threading.Lock()


def append(session_id: str, name: str, entry: dict):
    """One JSON line in log/<session-id>/<name>.jsonl."""
    path = log_dir() / session_id / f"{name}.jsonl"
    line = json.dumps({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **entry}, default=str)
    with _lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a") as f:
            f.write(line + "\n")
