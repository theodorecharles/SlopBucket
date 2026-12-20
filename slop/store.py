from __future__ import annotations

import base64
from datetime import datetime
import json
import os
import re
import stat
import time
from dataclasses import dataclass
from pathlib import Path

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
STORE_LINE = 'cli_auth_credentials_store = "file"'


class StoreError(Exception):
    pass


def codex_home() -> Path:
    override = os.environ.get("CODEX_HOME")
    return Path(override).expanduser() if override else Path.home() / ".codex"


def auth_path() -> Path:
    return codex_home() / "auth.json"


def auth_dir() -> Path:
    return codex_home() / "auth.d"


def config_toml_path() -> Path:
    return codex_home() / "config.toml"


def validate_name(name: str) -> str:
    if not NAME_RE.match(name):
        raise StoreError(
            f"invalid bucket name {name!r} (use letters, numbers, '.', '_', or '-', starting with a letter or number)"
        )
    return name


def profile_path(name: str) -> Path:
    return auth_dir() / f"{validate_name(name)}.json"


def ensure_auth_dir() -> Path:
    path = auth_dir()
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def ensure_file_store() -> None:
    """Force Codex to keep credentials in auth.json so profiles can be swapped."""
    path = config_toml_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(STORE_LINE + "\n")
        return
    text = path.read_text()
    updated, n = re.subn(
        r"(?m)^\s*cli_auth_credentials_store\s*=\s*.*$",
        STORE_LINE,
        text,
    )
    if n == 0:
        updated = STORE_LINE + "\n" + text
    if updated != text:
        path.write_text(updated)


@dataclass(frozen=True)
class Identity:
    email: str | None = None
    plan: str | None = None
    name: str | None = None
    account_id: str | None = None
    user_id: str | None = None


@dataclass(frozen=True)
class Profile:
    name: str
    path: Path
    identity: Identity
    active: bool


def _b64url(data: str) -> dict:
    pad = "=" * ((4 - len(data) % 4) % 4)
    raw = base64.urlsafe_b64decode(data + pad)
    obj = json.loads(raw)
    return obj if isinstance(obj, dict) else {}


def jwt_payload(token: str) -> dict:
    parts = token.split(".")
    if len(parts) != 3:
        return {}
    try:
        return _b64url(parts[1])
    except Exception:
        return {}


def _identity_from_data(data: object) -> Identity:
    tokens = data.get("tokens") if isinstance(data, dict) else None
    if not isinstance(tokens, dict):
        return Identity()
    email = plan = display = account_id = user_id = None
    for key in ("id_token", "access_token"):
        payload = jwt_payload(str(tokens.get(key) or ""))
        if not payload:
            continue
        email = email or payload.get("email")
        display = display or payload.get("name")
        auth = payload.get("https://api.openai.com/auth")
        profile = payload.get("https://api.openai.com/profile")
        if isinstance(profile, dict):
            email = email or profile.get("email")
            display = display or profile.get("name")
        if isinstance(auth, dict):
            plan = plan or auth.get("chatgpt_plan_type")
            account_id = account_id or auth.get("chatgpt_account_id")
            user_id = user_id or auth.get("chatgpt_user_id")
    token_account = tokens.get("account_id")
    if isinstance(token_account, str) and not account_id:
        account_id = token_account
    return Identity(
        email=str(email) if email else None,
        plan=str(plan) if plan else None,
        name=str(display) if display else None,
        account_id=str(account_id) if account_id else None,
        user_id=str(user_id) if user_id else None,
    )


def identity_from_auth(path: Path) -> Identity:
    try:
        data = json.loads(path.read_text())
    except Exception:
        return Identity()
    return _identity_from_data(data)


def suggest_name(ident: Identity) -> str:
    if ident.name:
        slug = re.sub(r"[^a-z0-9]+", "", ident.name.split()[0].lower())
        if slug:
            return slug
    if ident.email:
        local = ident.email.split("@", 1)[0]
        slug = re.sub(r"[^a-z0-9]+", "", local.lower())
        if slug and slug not in {"me", "user", "admin", "mail"}:
            return slug
    return "account"


def _resolved(path: Path) -> Path | None:
    try:
        return path.resolve()
    except Exception:
        return None


def current_name() -> str | None:
    active = auth_path()
    if not active.exists() and not active.is_symlink():
        return None
    active_resolved = _resolved(active)
    if active_resolved is None:
        return None
    for profile in list_names():
        if _resolved(profile_path(profile)) == active_resolved:
            return profile
    return None


def list_names() -> list[str]:
    folder = auth_dir()
    if not folder.is_dir():
        return []
    names = []
    for path in sorted(folder.glob("*.json")):
        if path.name.startswith("."):
            continue
        names.append(path.stem)
    return names


def list_profiles() -> list[Profile]:
    active = current_name()
    profiles = []
    for name in list_names():
        path = profile_path(name)
        profiles.append(
            Profile(
                name=name,
                path=path,
                identity=identity_from_auth(path),
                active=name == active,
            )
        )
    return profiles


def auth_is_managed() -> bool:
    path = auth_path()
    return path.is_symlink()


def auth_exists() -> bool:
    path = auth_path()
    return path.exists() or path.is_symlink()


def unmanaged_auth_exists() -> bool:
    path = auth_path()
    return path.is_file() and not path.is_symlink()


def _valid_chatgpt_auth(data: object) -> dict | None:
    if not isinstance(data, dict) or data.get("auth_mode") not in (None, "chatgpt"):
        return None
    tokens = data.get("tokens")
    if not isinstance(tokens, dict):
        return None
    if not all(
        isinstance(tokens.get(key), str) and tokens[key]
        for key in ("access_token", "refresh_token", "id_token")
    ):
        return None
    return data


def _auth_timestamp_from_data(data: object) -> float | None:
    if not isinstance(data, dict):
        return None
    last = data.get("last_refresh")
    if isinstance(last, str):
        try:
            dt = datetime.fromisoformat(last.replace("Z", "+00:00"))
            if dt.tzinfo is not None:
                return dt.timestamp()
        except ValueError:
            pass
    tokens = data.get("tokens")
    if isinstance(tokens, dict):
        iats = []
        for key in ("id_token", "access_token"):
            iat = jwt_payload(str(tokens.get(key) or "")).get("iat")
            if isinstance(iat, (int, float)):
                iats.append(float(iat))
        if iats:
            return max(iats)
    return None


def _auth_timestamp(path: Path) -> float | None:
    try:
        data = json.loads(path.read_text())
    except Exception:
        return None
    return _auth_timestamp_from_data(data)


def _file_sig(path: Path) -> tuple[int, int, int, int] | None:
    try:
        st = path.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    return (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)


def same_account(a: Identity, b: Identity) -> bool:
    """Return True when two identities represent the same ChatGPT user/workspace."""
    if a.user_id and b.user_id:
        if a.user_id != b.user_id:
            return False
    elif a.email and b.email:
        if a.email.lower() != b.email.lower():
            return False
    else:
        return False
    if (a.account_id or b.account_id) and a.account_id != b.account_id:
        return False
    return True


def _matching_bucket(ident: Identity) -> str | None:
    matches = [
        name for name in list_names()
        if same_account(ident, identity_from_auth(profile_path(name)))
    ]
    return matches[0] if len(matches) == 1 else None


def matching_profile(path: Path) -> Profile | None:
    """Return the sole saved bucket matching the credentials at path, if unambiguous."""
    ident = identity_from_auth(path)
    matches = [p for p in list_profiles() if same_account(ident, p.identity)]
    return matches[0] if len(matches) == 1 else None


def is_newer_auth(candidate: Path, existing: Path) -> bool:
    """Return True only when candidate has a strictly newer parseable timestamp."""
    cand_ts = _auth_timestamp(candidate)
    exist_ts = _auth_timestamp(existing)
    if cand_ts is None or exist_ts is None:
        return False
    return cand_ts > exist_ts


def reconcile_unmanaged() -> tuple[str, bool] | None:
    """Sync a regular auth.json back into its unique matching bucket and relink it.

    Returns (bucket_name, updated_bucket) when reconciled, or None when auth.json
    is already managed, missing, unreadable, invalid, or does not uniquely match
    an existing bucket (so callers keep refusing to overwrite unknown logins).
    """
    from slop.refresh import atomic_write, profile_lock
    from slop.rpc import RpcError

    active = auth_path()
    if not unmanaged_auth_exists():
        return None
    try:
        src_data = _valid_chatgpt_auth(json.loads(active.read_bytes()))
    except (OSError, ValueError):
        return None
    if src_data is None:
        return None
    match = _matching_bucket(_identity_from_data(src_data))
    if match is None:
        return None
    try:
        with profile_lock(match) as dest:
            if not unmanaged_auth_exists():
                return None
            cur_sig = _file_sig(active)
            if cur_sig is None:
                return None
            try:
                raw = active.read_bytes()
                src_data = _valid_chatgpt_auth(json.loads(raw))
            except (OSError, ValueError):
                return None
            if src_data is None or _matching_bucket(_identity_from_data(src_data)) != match:
                return None
            if not dest.is_file():
                return None
            try:
                dest_data = _valid_chatgpt_auth(json.loads(dest.read_text()))
            except (OSError, ValueError):
                dest_data = None
            if dest_data is None:
                should_update = True
            else:
                src_ts = _auth_timestamp_from_data(src_data)
                dst_ts = _auth_timestamp_from_data(dest_data)
                should_update = src_ts is not None and (dst_ts is None or src_ts > dst_ts)
            if _file_sig(active) != cur_sig:
                raise StoreError(
                    f"{active} changed while syncing into bucket {match!r}; please retry"
                )
            if should_update:
                atomic_write(dest, raw)
            if _file_sig(active) != cur_sig:
                raise StoreError(
                    f"{active} changed while syncing into bucket {match!r}; please retry"
                )
            _atomic_symlink(f"auth.d/{match}.json", active)
            return (match, should_update)
    except RpcError as exc:
        raise StoreError(f"could not sync {active} into bucket {match!r}: {exc}") from exc


def _atomic_symlink(rel_target: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.{time.time_ns()}.tmp")
    tmp.symlink_to(rel_target)
    tmp.replace(dest)


def switch_to(name: str, *, replace_unmanaged: bool = False) -> None:
    dest = profile_path(name)
    if not dest.is_file():
        raise StoreError(f"no bucket named {name!r}")
    active = auth_path()
    if active.exists() and not active.is_symlink() and not replace_unmanaged:
        if reconcile_unmanaged() is None:
            match = matching_profile(active)
            if match:
                hint = (
                    f"run `slop save {match.name} --force` to keep it"
                    if is_newer_auth(active, match.path)
                    else f"move or back it up, then run `slop use {match.name}` (or reopen `slop` to relink)"
                )
                raise StoreError(
                    f"{active} is an unmanaged regular file matching bucket {match.name!r}; {hint}"
                )
            raise StoreError(
                f"{active} is an unmanaged regular file; save it as a bucket first so it is not overwritten"
            )
    _atomic_symlink(f"auth.d/{name}.json", active)


def relink_unmanaged_to(name: str) -> Path | None:
    """Back up an unmanaged auth.json (if bytes differ) and symlink it to bucket name."""
    from slop.refresh import atomic_write, profile_lock

    with profile_lock(name):
        dest = profile_path(name)
        if not dest.is_file():
            raise StoreError(f"no bucket named {name!r}")
        active = auth_path()
        if not unmanaged_auth_exists():
            raise StoreError("current auth.json is already managed or missing")
        raw = active.read_bytes()
        backup: Path | None = None
        if raw != dest.read_bytes():
            backup = active.with_name(f"{active.name}.unmanaged-{time.time_ns()}.bak")
            atomic_write(backup, raw)
            backup.chmod(0o600)
        switch_to(name, replace_unmanaged=True)
        return backup


def _write_profile_bytes(name: str, data: bytes) -> Path:
    from slop.refresh import atomic_write
    ensure_auth_dir()
    dest = profile_path(name)
    atomic_write(dest, data)
    return dest


def save_current(name: str, *, overwrite: bool = False) -> Profile:
    """Snapshot the live auth.json into a named bucket and point auth.json at it."""
    from slop.refresh import profile_lock
    with profile_lock(name):
        validate_name(name)
        active = auth_path()
        if not active.exists():
            raise StoreError("no current Codex login; run `codex login` first")
        dest = profile_path(name)
        if dest.exists() and not overwrite:
            raise StoreError(f"bucket {name!r} already exists")
        data = active.read_bytes()
        _write_profile_bytes(name, data)
        switch_to(name, replace_unmanaged=True)
        return next(p for p in list_profiles() if p.name == name)


def import_unmanaged(name: str) -> Profile:
    if not unmanaged_auth_exists():
        raise StoreError("current auth.json is already managed or missing")
    return save_current(name, overwrite=False)


def remove(name: str) -> None:
    from slop.refresh import profile_lock
    with profile_lock(name):
        dest = profile_path(name)
        if not dest.is_file():
            raise StoreError(f"no bucket named {name!r}")
        if current_name() == name:
            raise StoreError(f"refusing to remove the active bucket {name!r}; switch first")
        dest.unlink()


def rename(old: str, new: str) -> None:
    from slop.refresh import profile_lock
    first, second = sorted((old, new))
    if old == new:
        raise StoreError("new bucket name must be different")
    with profile_lock(first), profile_lock(second):
        validate_name(new)
        src = profile_path(old)
        dest = profile_path(new)
        if not src.is_file():
            raise StoreError(f"no bucket named {old!r}")
        if dest.exists():
            raise StoreError(f"bucket {new!r} already exists")
        was_current = current_name() == old
        src.rename(dest)
        dest.chmod(0o600)
        if was_current:
            switch_to(new)
