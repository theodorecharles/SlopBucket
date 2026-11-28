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
            assert not any(k.startswith("subAgent") for k in params["sourceKinds"])
            key = (params["archived"], params.get("cursor"))
            calls.append(key)
            rows, cursor = pages[key]
            return {"data": rows, "nextCursor": cursor}

    monkeypatch.setattr(sessions, "CodexRPC", lambda _: nullcontext(RPC()))
    assert sessions.list_sessions(folder) == [
        sessions.Session("b", "second account", 3, False),
        sessions.Session("c", "archived", 2, True),
        sessions.Session("a", "one", 1, False),
    ]
    assert calls == list(pages)
