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
    from slop.store import StoreError, is_newer_auth, matching_profile, relink_unmanaged_to, same_account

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

    with pytest.raises(StoreError, match="matching bucket 'me'"):
        switch_to("other")

    # Stale duplicate backs up auth.json and relinks without overwriting the newer bucket.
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

    # Newer unmanaged file gives save --force guidance in switch_to.
    even_newer = _auth("me@example.com", user_id="user-1", account_id="acct-1")
    even_newer["last_refresh"] = "2026-12-21T00:00:00Z"
    active.unlink()
    active.write_text(json.dumps(even_newer))
    assert is_newer_auth(active, auth_d / "me.json")
    with pytest.raises(StoreError, match="slop save me --force"):
        switch_to("other")

    # Ambiguous duplicate buckets return None.
    (auth_d / "me-dup.json").write_text(json.dumps(newer))
    assert matching_profile(active) is None
