import json

from slop.store import (
    current_name,
    ensure_file_store,
    identity_from_auth,
    list_names,
    save_current,
    suggest_name,
    switch_to,
    Identity,
)


def _auth(email: str, plan: str = "pro", *, user_id: str | None = None, account_id: str = "acct") -> dict:
    # Minimal unsigned JWT-shaped payload (header.payload.sig) for identity parsing.
    import base64

    def enc(obj: dict) -> str:
        raw = json.dumps(obj, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    header = enc({"alg": "none", "typ": "JWT"})
    payload = enc(
        {
            "email": email,
            "name": "Ted Roddy",
            "https://api.openai.com/auth": {
                "chatgpt_plan_type": plan,
                "chatgpt_account_id": account_id,
                "chatgpt_user_id": user_id,
            },
        }
    )
    token = f"{header}.{payload}.sig"
    return {
        "auth_mode": "chatgpt",
        "tokens": {
            "access_token": token,
            "id_token": token,
            "refresh_token": "refresh",
            "account_id": account_id,
        },
    }


def test_save_and_switch(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    (tmp_path / "auth.json").write_text(json.dumps(_auth("me@tedcharles.net")))
    ensure_file_store()
    save_current("ted")
    assert (tmp_path / "auth.d" / "ted.json").is_file()
    assert (tmp_path / "auth.json").is_symlink()
    assert current_name() == "ted"

    (tmp_path / "auth.d" / "allie.json").write_text(json.dumps(_auth("allie@example.com")))
    switch_to("allie")
    assert current_name() == "allie"
    assert list_names() == ["allie", "ted"]
    ident = identity_from_auth(tmp_path / "auth.d" / "ted.json")
    assert ident.email == "me@tedcharles.net"
    assert ident.plan == "pro"
    assert suggest_name(ident) == "ted"


def test_suggest_name_fallback():
    assert suggest_name(Identity(email="me@x.com")) == "account"
    assert suggest_name(Identity(email="allie@x.com")) == "allie"


def test_identity_includes_stable_user_and_workspace_ids(tmp_path):
    path = tmp_path / "auth.json"
    path.write_text(json.dumps(_auth("old@example.com", user_id="user-123", account_id="workspace-456")))
    ident = identity_from_auth(path)
    assert ident.user_id == "user-123"
    assert ident.account_id == "workspace-456"


def test_file_store_written(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    ensure_file_store()
    text = (tmp_path / "config.toml").read_text()
    assert 'cli_auth_credentials_store = "file"' in text


def test_matching_profile_and_relink_unmanaged(tmp_path, monkeypatch):
    import pytest
    from slop.store import (
        StoreError,
        is_newer_auth,
        matching_profile,
        reconcile_unmanaged,
        relink_unmanaged_to,
        same_account,
    )

    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    auth_d = tmp_path / "auth.d"
    auth_d.mkdir()
    newer = _auth("me@example.com", user_id="user-1", account_id="acct-1")
    newer["last_refresh"] = "2026-12-20T00:00:00Z"
    stale = _auth("me@example.com", user_id="user-1", account_id="acct-1")
    stale["last_refresh"] = "2026-12-16T00:00:00Z"
    other = _auth("other@example.com", user_id="user-2", account_id="acct-2")
    (auth_d / "me.json").write_text(json.dumps(newer))
    (auth_d / "other.json").write_text(json.dumps(other))

    active = tmp_path / "auth.json"
    active.write_text(json.dumps(stale))

    assert same_account(Identity(email="a@x.com", user_id="u1", account_id="w1"),
                        Identity(email="b@x.com", user_id="u1", account_id="w1"))
    assert not same_account(Identity(email="a@x.com", user_id="u1", account_id="w1"),
                            Identity(email="a@x.com", user_id="u2", account_id="w1"))
    assert not same_account(Identity(email="a@x.com", user_id="u1", account_id="w1"),
                            Identity(email="a@x.com", user_id="u1", account_id="w2"))
    assert not same_account(Identity(email="a@x.com", user_id="u1", account_id="w1"),
                            Identity(email="a@x.com", user_id="u1", account_id=None))
    assert not same_account(Identity(), Identity())

    match = matching_profile(active)
    assert match is not None and match.name == "me"
    assert not is_newer_auth(active, match.path)
    assert is_newer_auth(match.path, active)

    # Incomplete auth.json matching 'me' is refused instead of silently overwritten.
    incomplete = _auth("me@example.com", user_id="user-1", account_id="acct-1")
    incomplete["tokens"]["refresh_token"] = ""
    active.write_text(json.dumps(incomplete))
    assert reconcile_unmanaged() is None
    with pytest.raises(StoreError, match="matching bucket 'me'"):
        switch_to("other")
    assert not active.is_symlink()

    # Stale duplicate backs up auth.json and relinks without overwriting the newer bucket.
    active.write_text(json.dumps(stale))
    backup = relink_unmanaged_to("me")
    assert backup is not None and backup.is_file()
    assert (backup.stat().st_mode & 0o777) == 0o600
    assert json.loads(backup.read_text()) == stale
    assert active.is_symlink() and current_name() == "me"
    assert json.loads((auth_d / "me.json").read_text()) == newer

    # Byte-identical unmanaged file skips creating a redundant backup.
    active.unlink()
    active.write_text(json.dumps(newer))
    assert relink_unmanaged_to("me") is None
    assert active.is_symlink() and current_name() == "me"

    # Valid newer unmanaged file is synced into 'me' before switch_to switches away.
    even_newer = _auth("me@example.com", user_id="user-1", account_id="acct-1")
    even_newer["last_refresh"] = "2026-12-21T00:00:00Z"
    even_newer["tokens"]["refresh_token"] = "refresh-new"
    active.unlink()
    active.write_text(json.dumps(even_newer))
    assert is_newer_auth(active, auth_d / "me.json")
    switch_to("other")
    assert active.is_symlink() and current_name() == "other"
    assert json.loads((auth_d / "me.json").read_text()) == even_newer
    assert ((auth_d / "me.json").stat().st_mode & 0o777) == 0o600

    # Ambiguous duplicate buckets return None and refuse to reconcile.
    active.unlink()
    active.write_text(json.dumps(even_newer))
    (auth_d / "me-dup.json").write_text(json.dumps(newer))
    assert matching_profile(active) is None
    assert reconcile_unmanaged() is None
    assert not active.is_symlink()


def test_reconcile_unmanaged_edge_cases(tmp_path, monkeypatch):
    import pytest
    from slop.store import StoreError, reconcile_unmanaged

    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    auth_d = tmp_path / "auth.d"
    auth_d.mkdir()
    active = tmp_path / "auth.json"

    saved = _auth("me@example.com", user_id="u1", account_id="a1")
    saved["last_refresh"] = "2026-12-20T00:00:00Z"
    (auth_d / "me.json").write_text(json.dumps(saved))

    # Older unmanaged file preserves newer bucket contents and restores symlink.
    older = _auth("me@example.com", user_id="u1", account_id="a1")
    older["last_refresh"] = "2026-12-19T00:00:00Z"
    older["tokens"]["refresh_token"] = "refresh-old"
    active.write_text(json.dumps(older))
    assert reconcile_unmanaged() == ("me", False)
    assert active.is_symlink() and current_name() == "me"
    assert json.loads((auth_d / "me.json").read_text()) == saved

    # Already-managed symlink is a no-op.
    assert reconcile_unmanaged() is None

    # Unknown account and different workspace are never overwritten.
    for payload in [
        _auth("new@example.com", user_id="u2", account_id="a2"),
        _auth("me@example.com", user_id="u1", account_id="team-ws"),
        {**_auth("me@example.com", user_id="u1", account_id="a1"), "auth_mode": "api_key"},
    ]:
        active.unlink() if active.is_symlink() else None
        active.write_text(json.dumps(payload))
        assert reconcile_unmanaged() is None
        with pytest.raises(StoreError, match="unmanaged regular file"):
            switch_to("me")
        assert not active.is_symlink()

    # Invalid JSON is never overwritten.
    active.write_text("{not json")
    assert reconcile_unmanaged() is None
    assert not active.is_symlink()

    # Incomplete bucket with matching identity is repaired by valid auth.json.
    incomplete_bucket = _auth("me@example.com", user_id="u1", account_id="a1")
    incomplete_bucket["last_refresh"] = "2026-12-25T00:00:00Z"
    incomplete_bucket["tokens"]["refresh_token"] = ""
    (auth_d / "me.json").write_text(json.dumps(incomplete_bucket))
    active.write_text(json.dumps(saved))
    assert reconcile_unmanaged() == ("me", True)
    assert json.loads((auth_d / "me.json").read_text()) == saved
    assert active.is_symlink() and current_name() == "me"

    # Equal timestamp leaves bucket bytes untouched while restoring symlink.
    same_ts = _auth("me@example.com", user_id="u1", account_id="a1")
    same_ts["last_refresh"] = "2026-12-20T00:00:00Z"
    same_ts["tokens"]["refresh_token"] = "other-refresh"
    active.unlink()
    active.write_text(json.dumps(same_ts))
    assert reconcile_unmanaged() == ("me", False)
    assert json.loads((auth_d / "me.json").read_text()) == saved
    assert active.is_symlink() and current_name() == "me"


def test_reconcile_unmanaged_iat_and_email_fallbacks(tmp_path, monkeypatch):
    import base64
    from slop.store import reconcile_unmanaged

    def make_jwt_auth(email, iat, marker):
        def enc(obj):
            return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")

        tok = f"{enc({'alg': 'none'})}.{enc({'email': email, 'iat': iat, 'https://api.openai.com/auth': {'chatgpt_account_id': 'a1'}})}.sig"
        return {
            "auth_mode": "chatgpt",
            "tokens": {
                "access_token": tok,
                "id_token": tok,
                "refresh_token": marker,
                "account_id": "a1",
            },
        }

    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    auth_d = tmp_path / "auth.d"
    auth_d.mkdir()
    (auth_d / "me.json").write_text(json.dumps(make_jwt_auth("Me@Example.com", 100, "old")))
    newer = make_jwt_auth("me@example.com", 200, "new")
    (tmp_path / "auth.json").write_text(json.dumps(newer))
    assert reconcile_unmanaged() == ("me", True)
    assert json.loads((auth_d / "me.json").read_text()) == newer
    assert (tmp_path / "auth.json").is_symlink() and current_name() == "me"
