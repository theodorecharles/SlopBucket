# SlopBucket

TUI dashboard for multiple OpenAI Codex / ChatGPT accounts.

```bash
curl -fsSL https://raw.githubusercontent.com/theodorecharles/SlopBucket/main/install.sh | bash && slop
```

Choose an account with the arrow keys and press Enter. Slop lists sessions updated
in the last seven days across all accounts in the current folder, newest first.
The renewal service keeps a local snapshot of recent sessions for every folder,
updated every 30 seconds independently of token renewal. Opening the picker reads
that snapshot immediately, without starting Codex or making a network request.
The open picker picks up saved changes every two seconds and keeps your selection.
If the service is stopped, it shows the last saved list while refreshing in the
background; a failed refresh leaves the saved list available. A first run without
a snapshot fetches and saves the list. Snapshots are private files under
`$CODEX_HOME/.slop-sessions` (normally `~/.codex/.slop-sessions`).

Press `a` in the session picker to load all dates. This broader history is fetched
on demand and cached separately. Both views skip subagent sessions.
Move the `▶` with ↑ or ↓. Press Enter to resume the highlighted session, `n` to start a
new session, or Esc to return to the accounts. Selecting an archived session
restores it before resuming.

If the session is open in another local Codex terminal, select it and confirm
**Move this conversation here?** with `y` and Enter. Slop closes the owning Codex
process, waits for it to release the conversation, and resumes the same session
under the account you chose.

While the dashboard is open, usage, credits, and banked resets refresh automatically
every 30 seconds. A slow refresh finishes before another begins.
Your selection and open dialogs are preserved.
The dashboard opens immediately and loads accounts concurrently, displaying each
account's result as it arrives without waiting for slower accounts.

Each account shows usage left and its banked reset count. `slop list --quota` and
`slop quota` also show banked resets; `slop list --quota --json` includes
`quota.banked_resets`. If Codex does not return a count, it displays as
`unavailable` (`null` in JSON), rather than zero.

## Usage

| Key / command | What it does |
| --- | --- |
| `slop` | open the buckets TUI |
| Enter | choose the highlighted account, then choose a session |
| `s` | open the all-time token stats page |
| `a` | add another account (device code) |
| `d` | delete a saved account |
| `n` | rename |
| `c` | toggle the calendar: today, upcoming resets with times, and tokens used per day |
| `↑` / `↓` | in the calendar, go to the previous / next month |
| `l` | reauthorize the selected bucket with a device code |
| `slop list --quota` | print buckets and live usage |
| `slop launch ted` | switch to `ted` and exec Codex |
| `slop add allie` | log in a second account (device code) |
| `slop add allie --browser` | log in with a local browser |
| `slop use ted` | switch only |
| `slop reauth ted` | renew a login in place (device code and link) |
| `slop refresh-tokens --once` | check and renew all due accounts once |

Running Codex sessions keep their in-memory login. `/exit` and launch again after a switch.

Do **not** run `codex logout` to change accounts. Logout can revoke a saved refresh token.

## Automatic Codex updates

Slop checks for a newer stable Codex release in the background while the dashboard
is open. When you launch an account, it installs an available update with
`codex update`, then starts Codex with that same account and your launch arguments.
`slop launch NAME` does the same check before launching. You do not need to rerun Slop.

The updater supports npm, Homebrew, and standalone Codex installations and preserves
their installation method. Already current, newer, and prerelease builds are left
alone. Checks have time limits, and simultaneous launches share an update lock.
If a check or update fails, Slop reports it and continues with the installed version.
Slop disables Codex's separate startup update prompt for these launches only.

To manage Codex updates yourself, run `slop config --set launch.auto_update false`.

SlopBucket updates itself the same way. It checks GitHub for a newer SlopBucket
release in the background (at most every six hours) and installs it with
`uv tool install` when you launch an account. The update takes effect next time
you run `slop`. Failures are reported and never block a launch, development
checkouts are left alone, and `slop config --set launch.auto_update_slop false`
turns it off. To update a box by hand — including the one-time update that adds
self-updating — rerun the install one-liner at the top of this README
(add `--pm2` on boxes running the PM2 service, as below).

## Keep accounts renewed with PM2

Install or update SlopBucket **and** its PM2 service on Debian/Linux or macOS:

```bash
curl -fsSL https://raw.githubusercontent.com/theodorecharles/SlopBucket/main/install.sh | bash -s -- --pm2
```

Requires Codex, Node.js/npm, curl, and tar. The installer sets up uv, a compatible
Python, and PM2 if needed. It updates only `slop-token-refresh` and preserves
other PM2 apps. Re-running the command fetches current main, including when run
from an older checkout. The service configuration is saved to
`~/.config/slop/ecosystem.config.js` (honoring `XDG_CONFIG_HOME`).

To install a local checkout instead:

```bash
bash install-pm2.sh
pm2 logs slop-token-refresh
```

Configure `pm2 startup` once per server if PM2 does not already start at boot.
The service checks all saved buckets every five minutes and maintains the recent
session list every 30 seconds. `slop refresh-tokens --once` updates both once.
It asks Codex to renew tokens at least daily, or when an access token has less than an hour remaining.
It saves rotated credentials, retries temporary failures, and leaves the active
bucket selected. Usage checks also renew due accounts. No model requests are made.

The service uses Codex's supported
[`account/read` refresh operation](https://developers.openai.com/codex/app-server#auth-endpoints).
Per-bucket locks prevent overlapping SlopBucket refresh, quota, and credential
updates. Logs contain bucket names and status, never token values. Status is saved
under `~/.codex/auth.d/.slop-status/` (or the configured `CODEX_HOME`).

Open `slop` to check your accounts. If a token is expired, revoked, or already
used and cannot be renewed, a prompt offers reauthorization. Accept it to display
the device code and sign-in link. You can also press `l`, or run `slop reauth NAME`.
The bucket keeps its name and the active selection is preserved. Cancelling or
signing into the wrong account leaves the saved login unchanged.
Reauthorization matches the saved ChatGPT user and workspace IDs, allowing
email aliases or email changes on the same account. Older credentials without
a user ID fall back to matching the email address.
The dashboard closes while device login runs, then reopens after the new
credentials are saved. If login validation fails, the reason stays visible
until you press Enter; press `l` to retry. Ctrl-C cancels the login.

Renewal cannot undo provider revocation or guarantee an indefinite session.
Use independent logins on each server; copying rotating refresh tokens between
machines can invalidate an older copy. SlopBucket locks coordinate SlopBucket
processes on one host, not independent Codex processes or other machines.

Use `slop refresh-tokens --once --force` to explicitly check renewal now. It exits
nonzero if a bucket needs attention. Normal background checks stop retrying a
known invalid login until its credentials change. `--interval SECONDS` changes
the check interval (minimum 30 seconds). The PM2 process name is
`slop-token-refresh`; stop it with `pm2 stop slop-token-refresh`.

## Stats

Press `s` for all-time token usage. The headline, daily graph, busiest
days, and per-bucket breakdown come from the server's per-account usage
history, so they cover every machine, like the calendar. Below that, a
this-machine section breaks down the local Codex session logs
(`~/.codex/sessions`) into input/cached/output/reasoning, sessions,
model calls, and per-model totals. Deleted sessions are not included in
the local counts. The first visit scans every saved session once and
caches the counts under `~/.cache/slop/`; later visits only read new
activity. Server daily totals can lag a day. Esc returns.

## Full access launch

Slop always starts Codex yolo:

```
codex --dangerously-bypass-approvals-and-sandbox --dangerously-bypass-hook-trust
```

Config lives at `~/.config/slop/config.toml`:

```toml
[launch]
full_access = true
bypass_hook_trust = true
auto_update = true
bin = "codex"
extra_args = []
```

There is no toggle: launches are always yolo. The `full_access` and
`bypass_hook_trust` keys are legacy and no longer change the launch command.

## How credentials are stored

- Live login: `~/.codex/auth.json` (symlink)
- Saved accounts: `~/.codex/auth.d/<name>.json`
- Codex is pinned to `cli_auth_credentials_store = "file"`
