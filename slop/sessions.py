"""Local Codex conversations available to resume from a working directory."""
from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from slop.rpc import CodexRPC, RpcError
from slop.store import codex_home
from slop.transfer import session_in_use


@dataclass(frozen=True)
class Session:
    id: str
    title: str
    updated: int
    archived: bool
    in_use: bool = False


def list_sessions(cwd: Path, *, all_dates: bool = False) -> list[Session]:
    folder = cwd.resolve()
    cutoff = None if all_dates else int(time.time()) - 7 * 24 * 60 * 60
    sessions: dict[str, Session] = {}
    with CodexRPC(codex_home()) as rpc:
        for archived in (False, True):
            params = {
                "cwd": str(folder),
                "currentAccountOnly": False,
                "modelProviders": [],
                "sourceKinds": ["cli", "vscode", "exec", "appServer", "unknown"],
                "sortKey": "updated_at",
                "sortDirection": "desc",
                "useStateDbOnly": not all_dates,
                "archived": archived,
                "limit": 50,
            }
            cursors = set()
            while True:
                page = rpc.call("thread/list", params)
                reached_cutoff = False
                for thread in page["data"]:
                    if cutoff is not None and thread["updatedAt"] < cutoff:
                        reached_cutoff = True
                        break
                    # Some older servers ignore newer list filters.
                    if Path(thread["cwd"]).resolve() != folder:
                        continue
                    if thread.get("parentThreadId") or thread.get("threadSource") == "subagent":
                        continue
                    session_id = thread["id"]
                    title = thread.get("name") or thread.get("preview") or "Untitled session"
                    sessions.setdefault(session_id, Session(
                        session_id, " ".join(title.split()), thread["updatedAt"], archived,
                        session_in_use(session_id),
                    ))
                cursor = page.get("nextCursor")
                if reached_cutoff or not cursor:
                    break
                if cursor in cursors:
                    raise RpcError("Codex repeated a session list page")
                cursors.add(cursor)
                params["cursor"] = cursor
    return sorted(sessions.values(), key=lambda s: (s.updated, s.id), reverse=True)


def restore_session(session_id: str) -> None:
    with CodexRPC(codex_home()) as rpc:
        rpc.call("thread/unarchive", {"threadId": session_id})
