from contextlib import nullcontext

import pytest


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.delenv("CODEX_SQLITE_HOME", raising=False)

from slop import sessions


def test_lists_all_pages_and_accounts_in_exact_folder(tmp_path, monkeypatch):
    folder = tmp_path / "project"
    calls = []

    def thread(id, title, updated, **fields):
        return dict(id=id, name=title, updatedAt=updated, **{"cwd": str(folder), **fields})

    pages = {
        (False, None): ([thread("a", "one", 1), thread("child-folder", "other", 10, cwd=str(folder / "nested"))], "p2"),
        (False, "p2"): ([thread("b", None, 3, preview="second\naccount"),
                         thread("child", "subagent", 4, parentThreadId="a")], None),
        (True, None): ([thread("c", "archived", 2), thread("a", "duplicate", 1)], None),
    }

    class RPC:
        def call(self, method, params):
            assert method == "thread/list"
            assert params["currentAccountOnly"] is False
            assert params["cwd"] == str(folder)
            assert params["modelProviders"] == []
            assert params["useStateDbOnly"] is False
            assert not any(k.startswith("subAgent") for k in params["sourceKinds"])
            key = (params["archived"], params.get("cursor"))
            calls.append(key)
            rows, cursor = pages[key]
            return {"data": rows, "nextCursor": cursor}

    monkeypatch.setattr(sessions, "CodexRPC", lambda _: nullcontext(RPC()))
    assert sessions.list_sessions(folder, all_dates=True) == [
        sessions.Session("b", "second account", 3, False),
        sessions.Session("c", "archived", 2, True),
        sessions.Session("a", "one", 1, False),
    ]
    assert calls == list(pages)


def test_recent_sessions_stop_at_seven_days_in_each_list(tmp_path, monkeypatch):
    cutoff = 1_800_000_000
    monkeypatch.setattr(sessions.time, "time", lambda: cutoff + 7 * 86400)
    checked = []
    monkeypatch.setattr(sessions, "session_in_use", lambda id: checked.append(id) or False)
    pages = {
        (False, None): ([("today", cutoff + 100)], "next"),
        (False, "next"): ([("boundary", cutoff), ("old", cutoff - 1)], "too-old"),
        (True, None): ([("archived", cutoff + 50), ("older", cutoff - 2)], "too-old"),
    }

    class RPC:
        def call(self, method, params):
            assert params["useStateDbOnly"] is True
            assert (params["sortKey"], params["sortDirection"]) == ("updated_at", "desc")
            rows, cursor = pages[params["archived"], params.get("cursor")]
            return {"data": [{"id": id, "cwd": str(tmp_path), "updatedAt": stamp}
                             for id, stamp in rows], "nextCursor": cursor}

    monkeypatch.setattr(sessions, "CodexRPC", lambda _: nullcontext(RPC()))
    assert [s.id for s in sessions.list_sessions(tmp_path)] == ["today", "archived", "boundary"]
    assert set(checked) == {"today", "boundary", "archived"}


def test_service_populates_every_folder_and_picker_never_starts_codex(tmp_path, monkeypatch):
    now = int(sessions.time.time())
    calls = []
    folder = tmp_path / 'project'
    nested = folder / 'nested'

    class RPC:
        def call(self, method, params):
            assert 'cwd' not in params
            calls.append(params['archived'])
            if params['archived']:
                return {'data': [dict(id='archived', cwd=str(folder), updatedAt=now-2, name='archive')], 'nextCursor': None}
            return {'data': [
                dict(id='a', cwd=str(folder), updatedAt=now, name='first'),
                dict(id='b', cwd=str(nested), updatedAt=now-1, preview='nested'),
                dict(id='child', cwd=str(folder), updatedAt=now, parentThreadId='a'),
                dict(id='agent', cwd=str(folder), updatedAt=now, threadSource='subagent'),
            ], 'nextCursor': None}

    monkeypatch.setattr(sessions, 'CodexRPC', lambda _: nullcontext(RPC()))
    assert sessions.refresh_session_cache() == 3
    assert calls == [False, True]
    def unexpected_rpc(*args):
        pytest.fail('A populated cache must not start Codex')
    monkeypatch.setattr(sessions, 'CodexRPC', unexpected_rpc)
    assert [s.id for s in sessions.list_sessions(folder)] == ['a', 'archived']
    assert [s.id for s in sessions.list_sessions(nested)] == ['b']
    assert sessions.list_sessions(tmp_path / 'empty') == []
    monkeypatch.setattr(sessions, 'session_in_use', lambda id: id == 'a')
    assert sessions.list_sessions(folder)[0].in_use
    assert sessions._cache_path().stat().st_mode & 0o777 == 0o600
    assert sessions._cache_path().parent.stat().st_mode & 0o777 == 0o700


def test_failed_or_cancelled_refresh_keeps_complete_snapshot(tmp_path, monkeypatch):
    import threading
    now = int(sessions.time.time())
    sessions._save_cache(sessions._cache_path(), {str(tmp_path): [sessions.Session('a', 'saved', now, False)]})
    original = sessions._cache_path().read_bytes()
    class RPC:
        def call(self, method, params):
            return {'data': [], 'nextCursor': 'repeat'}
    monkeypatch.setattr(sessions, 'CodexRPC', lambda _: nullcontext(RPC()))
    with pytest.raises(sessions.RpcError, match='repeated'):
        sessions.refresh_session_cache()
    stop = threading.Event()
    stop.set()
    with pytest.raises(sessions.RpcError, match='interrupted'):
        sessions.refresh_session_cache(stop=stop)
    assert sessions._cache_path().read_bytes() == original


def test_cache_ages_out_old_sessions_but_preserves_stale_snapshot(tmp_path, monkeypatch):
    now = int(sessions.time.time())
    clock = [now]
    monkeypatch.setattr(sessions.time, 'time', lambda: clock[0])
    sessions._save_cache(sessions._cache_path(), {str(tmp_path): [
        sessions.Session('a', 'saved', now, False),
        sessions.Session('old', 'expires', now-7*86400, False),
    ]})
    clock[0] += sessions.CACHE_MAX_AGE + 1
    assert [s.id for s in sessions.cached_sessions(tmp_path)[0]] == ['a']
    assert sessions.cached_sessions(tmp_path, all_dates=True) is None
    calls = []
    monkeypatch.setattr(sessions, '_fetch_sessions', lambda *args, **kw: calls.append(None) or {})
    assert sessions.list_sessions(tmp_path) == []
    assert calls == [None]
    assert sessions.cached_sessions(tmp_path)[0] == []


@pytest.mark.parametrize('payload', ['{', '[]', '{}', '{"version":1,"updated_at":"bad"}',
    '{"version":1,"updated_at":NaN,"folders":{}}'])
def test_bad_cache_is_ignored(tmp_path, payload):
    path = sessions._cache_path()
    path.parent.mkdir(parents=True)
    path.write_text(payload)
    assert sessions.cached_sessions(tmp_path) is None


def test_cache_respects_custom_index_and_newer_folder_snapshot(tmp_path, monkeypatch):
    now = int(sessions.time.time())
    clock = [now]
    monkeypatch.setattr(sessions.time, 'time', lambda: clock[0])
    sessions._save_cache(sessions._cache_path(), {str(tmp_path): [sessions.Session('a', 'global', now, False)]})
    clock[0] += 1
    sessions._save_cache(sessions._cache_path(tmp_path), {str(tmp_path): [sessions.Session('b', 'local', now, False)]})
    assert [s.id for s in sessions.list_sessions(tmp_path)] == ['b']
    monkeypatch.setenv('CODEX_SQLITE_HOME', str(tmp_path / 'other-index'))
    assert sessions.cached_sessions(tmp_path) is None


def test_restore_invalidates_cached_archive_flags(tmp_path, monkeypatch):
    now = int(sessions.time.time())
    sessions._save_cache(sessions._cache_path(), {str(tmp_path): [sessions.Session('a', 'old', now, True)]})
    calls = []
    class RPC:
        def call(self, method, params):
            calls.append((method, params))
    monkeypatch.setattr(sessions, 'CodexRPC', lambda _: nullcontext(RPC()))
    sessions.restore_session('a')
    assert calls == [('thread/unarchive', {'threadId': 'a'})]
    assert sessions.cached_sessions(tmp_path) is None
