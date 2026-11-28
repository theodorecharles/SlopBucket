"""Move a local conversation between Codex processes."""
from __future__ import annotations

import fcntl
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from uuid import UUID

import psutil

from slop.store import codex_home


class TransferError(Exception):
    pass


class TransferCancelled(Exception):
    pass


def _lock_path(session_id: str) -> Path:
    return codex_home() / "thread-writer-locks" / f"{UUID(session_id)}.lock"


def session_in_use(session_id: str) -> bool:
    # Codex may leave an empty file after exit. Only a held flock matters.
    try:
        with _lock_path(session_id).open("rb") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
    except (FileNotFoundError, ValueError):
        pass
    return False


def _writer_pid(path: Path) -> int | None:
    if sys.platform.startswith("linux"):
        stat = path.stat()
        device = (os.major(stat.st_dev), os.minor(stat.st_dev), stat.st_ino)
        for line in Path("/proc/locks").read_text().splitlines():
            fields = line.split()
            if fields[1:4] == ["FLOCK", "ADVISORY", "WRITE"]:
                major, minor, inode = fields[5].split(":")
                if device == (int(major, 16), int(minor, 16), int(inode)):
                    return int(fields[4])
        return None

    # Darwin's lsof can expose FHASLOCK as the LCK descriptor flag instead
    # of a lock type. Use that hint only for the sole opener of a busy file.
    result = subprocess.run(
        ["lsof", "-nP", "+fg", "-FpfGl", "--", str(path)],
        capture_output=True, text=True, timeout=4,
    )
    if result.returncode:
        return None
    openers = set()
    flagged = set()
    pid = None
    for field in result.stdout.splitlines():
        if field.startswith("p"):
            pid = int(field[1:])
            openers.add(pid)
        elif field == "lW":
            return pid
        elif field.startswith("G") and "LCK" in field[1:].split(";")[0].split(","):
            flagged.add(pid)
    if len(openers) == 1 and openers == flagged:
        return openers.pop()
    return None


def _owner(session_id: str) -> psutil.Process | None:
    if not session_in_use(session_id):
        return None
    try:
        pid = _writer_pid(_lock_path(session_id))
        if pid is not None and pid > 1:
            process = psutil.Process(pid)
            exe = Path(process.exe().removesuffix(" (deleted)")).name
            codex_binary = re.fullmatch(
                r"codex(?:-(?:aarch64|x86_64)-(?:apple-darwin|unknown-linux-(?:gnu|musl)))?", exe
            )
            if process.uids().effective == os.geteuid() and codex_binary:
                args = process.cmdline()[1:]
                if "app-server" in args:
                    # A private stdio client can be moved when it owns only this
                    # conversation. A daemon can also serve unrelated clients.
                    path = _lock_path(session_id)
                    handles = {Path(f.path) for f in process.open_files()}
                    conversations = {p for p in handles if p.parent == path.parent
                                     and p.suffix == ".lock" and not p.name.startswith(".")}
                    stdio = "--stdio" in args or "stdio://" in args
                    if not stdio or conversations != {path}:
                        raise TransferError("Close this conversation in its shared Codex app server, then select it again.")
                return process
    except (FileNotFoundError, psutil.NoSuchProcess):
        pass
    except (psutil.Error, OSError, subprocess.TimeoutExpired) as exc:
        raise TransferError("Could not identify the Codex process for this conversation.") from exc
    if session_in_use(session_id):
        raise TransferError("Could not identify the Codex process for this conversation. Close its original window and retry.")
    return None


def _wait_for_release(session_id: str, process: psutil.Process, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while session_in_use(session_id) and process.is_running():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)
    return True


def move_session_here(session_id: str) -> None:
    while (owner := _owner(session_id)) is not None:
        try:
            terminal = owner.terminal() or "another window"
            label = f"Codex on {terminal} (PID {owner.pid})"
            print(f"This conversation is open in {label}. Moving it here will end that process and its running work.",
                  file=sys.stderr, flush=True)
            if input("Move this conversation here? [y/N] ").strip().lower() not in {"y", "yes"}:
                raise TransferCancelled
            # Re-check the kernel owner after the prompt. psutil's process identity
            # includes its creation time and its signal methods check for PID reuse.
            if _owner(session_id) != owner:
                continue
            owner.terminate()
            if not _wait_for_release(session_id, owner, 5):
                if input(f"{label} is still running. Force it to quit? [y/N] ").strip().lower() not in {"y", "yes"}:
                    raise TransferCancelled
                if _owner(session_id) != owner:
                    continue
                owner.kill()
                if not _wait_for_release(session_id, owner, 3):
                    raise TransferError(f"{label} has not exited yet.")
        except (KeyboardInterrupt, EOFError):
            raise TransferCancelled from None
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied as exc:
            raise TransferError("The operating system denied permission to end that Codex process.") from exc
