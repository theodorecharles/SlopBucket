"""Local Codex conversations available to resume from a working directory."""
from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from slop.rpc import CodexRPC, RpcError
from slop.store import codex_home
from slop.transfer import session_in_use
from slop.refresh import atomic_write

SESSION_REFRESH_INTERVAL = 30
CACHE_MAX_AGE = 60
CACHE_VERSION = 1


@dataclass(frozen=True)
class Session:
    id: str
    title: str
    updated: int
    archived: bool
    in_use: bool = False


def _cache_path(cwd: Path | None = None, *, all_dates: bool = False) -> Path:
    # A custom Codex index must never share a snapshot with the default index.
    index = os.environ.get("CODEX_SQLITE_HOME", "")
    namespace = hashlib.sha256(index.encode()).hexdigest()[:16]
    key = "recent" if cwd is None else hashlib.sha256(
        f"{cwd.resolve()}:{all_dates}".encode()
    ).hexdigest()
    return codex_home() / ".slop-sessions" / namespace / f"{key}.json"


def _save_cache(path: Path, folders: dict[str, list[Session]]) -> None:
    path.parent.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    atomic_write(path, json.dumps({
        "version": CACHE_VERSION, "updated_at": time.time(),
        "folders": {cwd: [asdict(s) for s in rows] for cwd, rows in folders.items()},
    }).encode())


def cached_sessions(cwd: Path, *, all_dates: bool = False) -> tuple[list[Session], float] | None:
    """Read the newest snapshot without starting Codex or waiting for a writer."""
    folder = str(cwd.resolve())
    paths = [_cache_path(cwd, all_dates=all_dates)]
    if not all_dates:
        paths.append(_cache_path())
    best = None
    for path in paths:
        try:
            data = json.loads(path.read_text())
            stamp = data["updated_at"]
            if (data["version"] != CACHE_VERSION or not isinstance(stamp, (int, float))
                    or not 0 < stamp <= time.time() + 5):
                continue
            rows = [Session(**row) for row in data["folders"].get(folder, [])]
            if any(not isinstance(s.id, str) or not isinstance(s.title, str)
                   or type(s.updated) is not int or type(s.archived) is not bool for s in rows):
                continue
            if best is None or stamp > best[1]:
                best = (rows, stamp)
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            continue
    if best is None:
        return None
    cutoff = 0 if all_dates else int(time.time()) - 7 * 86400
    rows = [replace(s, in_use=session_in_use(s.id)) for s in best[0] if s.updated >= cutoff]
    return sorted(rows, key=lambda s: (s.updated, s.id), reverse=True), best[1]


def list_sessions(cwd: Path, *, all_dates: bool = False) -> list[Session]:
    cached = cached_sessions(cwd, all_dates=all_dates)
    if cached is not None and time.time() - cached[1] < CACHE_MAX_AGE:
        return cached[0]
    folders = _fetch_sessions(cwd, all_dates=all_dates)
    try:
        _save_cache(_cache_path(cwd, all_dates=all_dates), folders)
    except OSError:
        pass  # Read-only homes can still display live sessions.
    return [replace(s, in_use=session_in_use(s.id)) for s in folders.get(str(cwd.resolve()), [])]


def refresh_session_cache(*, stop=None) -> int:
    """Refresh recent sessions for every folder, independently of OAuth renewal."""
    folders = _fetch_sessions(None, stop=stop)
    _save_cache(_cache_path(), folders)
    return sum(len(rows) for rows in folders.values())


def _fetch_sessions(cwd: Path | None, *, all_dates: bool = False, stop=None) -> dict[str, list[Session]]:
    folder = cwd.resolve() if cwd is not None else None
    cutoff = None if all_dates else int(time.time()) - 7 * 24 * 60 * 60
    sessions: dict[str, Session] = {}
    locations: dict[str, str] = {}
    deadline = time.monotonic() + 90
    with CodexRPC(codex_home()) as rpc:
        for archived in (False, True):
            params = {
                "currentAccountOnly": False,
                "modelProviders": [],
                "sourceKinds": ["cli", "vscode", "exec", "appServer", "unknown"],
                "sortKey": "updated_at",
                "sortDirection": "desc",
                "useStateDbOnly": not all_dates,
                "archived": archived,
                "limit": 50,
            }
            if folder is not None:
                params["cwd"] = str(folder)
            cursors = set()
            while True:
                if (stop is not None and stop.is_set()) or time.monotonic() >= deadline:
                    raise RpcError("Session list refresh interrupted; will retry")
                rpc.timeout = min(45, max(0.1, deadline - time.monotonic()))
                page = rpc.call("thread/list", params)
                reached_cutoff = False
                for thread in page["data"]:
                    if cutoff is not None and thread["updatedAt"] < cutoff:
                        reached_cutoff = True
                        break
                    # Some older servers ignore newer list filters.
                    location = str(Path(thread["cwd"]).resolve())
                    if folder is not None and location != str(folder):
                        continue
                    if thread.get("parentThreadId") or thread.get("threadSource") == "subagent":
                        continue
                    session_id = thread["id"]
                    title = thread.get("name") or thread.get("preview") or "Untitled session"
                    locations.setdefault(session_id, location)
                    sessions.setdefault(session_id, Session(
                        session_id, " ".join(title.split()), thread["updatedAt"], archived,
                    ))
                cursor = page.get("nextCursor")
                if reached_cutoff or not cursor:
                    break
                if cursor in cursors:
                    raise RpcError("Codex repeated a session list page")
                cursors.add(cursor)
                params["cursor"] = cursor
    folders: dict[str, list[Session]] = {}
    for session in sorted(sessions.values(), key=lambda s: (s.updated, s.id), reverse=True):
        folders.setdefault(locations[session.id], []).append(session)
    return folders


def restore_session(session_id: str) -> None:
    with CodexRPC(codex_home()) as rpc:
        rpc.call("thread/unarchive", {"threadId": session_id})
    # Discard snapshots whose archive flag can now be wrong. The next read
    # rebuilds them; an already running service will also publish fresh state.
    for path in _cache_path().parent.glob("*.json"):
        try:
            path.unlink()
        except OSError:
            pass
