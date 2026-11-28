import fcntl
import os
from unittest.mock import Mock
from uuid import uuid4

import pytest

from slop import transfer


def test_lock_file_is_busy_only_while_held(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    session_id = str(uuid4())
    path = tmp_path / "thread-writer-locks" / f"{session_id}.lock"
    path.parent.mkdir()
    assert not transfer.session_in_use(session_id)
    with path.open("wb") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        assert transfer.session_in_use(session_id)
        if transfer.sys.platform.startswith("linux"):
            assert transfer._writer_pid(path) == os.getpid()
            # This test's Python process owns the lock, so Slop must leave it alone.
            with pytest.raises(transfer.TransferError, match="identify"):
                transfer.move_session_here(session_id)
    assert path.exists() and not transfer.session_in_use(session_id)


def test_cancel_does_not_stop_writer(monkeypatch):
    writer = Mock()
    monkeypatch.setattr(transfer, "_owner", lambda _: writer)
    monkeypatch.setattr("builtins.input", lambda _: "")
    with pytest.raises(transfer.TransferCancelled):
        transfer.move_session_here(str(uuid4()))
    writer.terminate.assert_not_called()
    writer.kill.assert_not_called()


def test_rechecks_owner_after_confirmation(monkeypatch):
    old, new = Mock(), Mock()
    owners = iter([old, new, new, new, None])
    prompts = []
    monkeypatch.setattr(transfer, "_owner", lambda _: next(owners))
    monkeypatch.setattr("builtins.input", lambda prompt: prompts.append(prompt) or "y")
    monkeypatch.setattr(transfer, "_wait_for_release", lambda _, owner, seconds: owner is new)
    transfer.move_session_here(str(uuid4()))
    assert len(prompts) == 2
    old.terminate.assert_not_called()
    new.terminate.assert_called_once_with()
    new.kill.assert_not_called()


def test_force_stop_requires_separate_confirmation(monkeypatch):
    writer = Mock()
    answers = iter(["y", "n"])
    monkeypatch.setattr(transfer, "_owner", lambda _: writer)
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr(transfer, "_wait_for_release", lambda *args: False)
    with pytest.raises(transfer.TransferCancelled):
        transfer.move_session_here(str(uuid4()))
    writer.terminate.assert_called_once_with()
    writer.kill.assert_not_called()


@pytest.mark.parametrize(("output", "expected"), [
    ("p100\nf3\nlW\np200\nf7\n", 100),
    ("p100\nf3\nGRW,LCK;0x0\n", 100),
    ("p100\nf3\nGRW,LCK\np200\nf7\n", None),
    ("p100\nf3\nGRW\n", None),
])
def test_lsof_owner_evidence(monkeypatch, tmp_path, output, expected):
    monkeypatch.setattr(transfer.sys, "platform", "darwin")
    monkeypatch.setattr(transfer.subprocess, "run", lambda *args, **kw: Mock(stdout=output, returncode=0))
    assert transfer._writer_pid(tmp_path / "session.lock") == expected


def test_shared_daemon_is_preserved(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    session_id = str(uuid4())
    process = Mock()
    process.exe.return_value = "/bin/codex"
    process.uids.return_value.effective = os.geteuid()
    process.cmdline.return_value = ["codex", "app-server", "--listen", "unix://"]
    process.open_files.return_value = []
    monkeypatch.setattr(transfer, "session_in_use", lambda _: True)
    monkeypatch.setattr(transfer, "_writer_pid", lambda _: 100)
    monkeypatch.setattr(transfer.psutil, "Process", lambda _: process)
    with pytest.raises(transfer.TransferError, match="shared Codex app server"):
        transfer.move_session_here(session_id)
    process.terminate.assert_not_called()
