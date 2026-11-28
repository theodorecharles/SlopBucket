from contextlib import nullcontext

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
    assert checked == ["today", "boundary", "archived"]
