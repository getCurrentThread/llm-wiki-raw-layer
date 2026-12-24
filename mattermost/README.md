# mattermost: the Mattermost raw layer

Captures private Mattermost conversations into an append-only raw ledger and an FTS5 index. Origin, records and the
fetch step are in the code: `mattermost/origins.py`, the docstring of `mattermost/fetch.py`,
`mattermost/config.example.json`.

## Collection and authentication

- Capture reads the archive directory read-only. `mm_sync: true` is the only opt-in that makes capture fetch.
- The token and spec files live under `<DATA_PARENT>`; `MM_TOKEN` takes precedence over `mm_token_file`. Never print
  them.
- `--login` keeps only the session token; a 401 later means the session expired: sign in again. A program pipes the
  answers in: `answers` in `mattermost/fetch.py`.
- Never put the server host name or `mm_exclude_patterns` values in the repository (config.json only).
- Edits and deletions of posts already archived are not fetched again.
- mattertok 0.1.0, the archiver `fetch.py` was ported from, is in git history only: `git checkout bee1809 -- mattermost/contrib`.

## Pictures

`manage.py images mattermost` sends the pictures posted in the channels named in `mm_images_include` (empty by
default) to Claude and keeps the text in them for the next capture, so that a search finds their post. It sends
private data out: run it only on the owner's explicit yes. What it takes and prints: `manage.py images mattermost --help`.

## Administration (admin.py)

Commands, spec format and exit codes: the docstring of `mattermost/admin.py`.

- It writes outward: run it only when the owner asks, after `plan` or `--dry-run`.
- `apply` and `post` are at most once and never retried; after a partial failure a rerun adopts what the server
  made.
- The spec names people and `--out` holds webhook secrets: both stay under `<DATA_PARENT>`.
