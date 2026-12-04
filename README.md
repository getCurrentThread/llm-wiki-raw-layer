# llm-wiki-raw-layer

The raw layer of an LLM wiki: each app (a folder beside `manage.py`; `manage.py help` lists them) reads its sources
read-only into its own append-only ledger and SQLite FTS5 index, with its own data root, config and scheduled task.

[AGENTS.md](AGENTS.md) holds the rules for coding agents, [llm.md](llm.md) is the gated runbook (setup, health,
recovery), [CORE.md](CORE.md) the framework contract, each `<app>/README.md` what the app's code
cannot say. The record format, keys, hashes and commit protocol are `SPEC.md` and `SPEC-CLARIFICATIONS.md` in the
`llm-wiki` checkout.

## Start

- Clone under the user profile (`%USERPROFILE%\...`): SYSTEM tasks find the data parent through the profile that
  holds the checkout.
- Run `python -s -B tools/bootstrap.py doctor` first: it names each app's next llm.md step. `python -s -B manage.py
  check` must end `check: ok errors=0 refused=0`.
- Always `python -s -B manage.py <command> [<app>] ...`; `help <command>` and `<command> --help` document each.

## Data and writes

- Message data, indexes, configs and tokens stay outside the repository, under `DATA_PARENT`
  (`config/settings.py`): one data root per app, `<DATA_PARENT>/raw/<app>`. Machine values go in its
  `config.json`, never in versioned settings.
- A data root holds `config.json`, `raw/ledger`, `raw/manifests`, `raw/.state/state.sqlite`, `index/<app>.sqlite` and
  `reports/task.log`.
- `capture` is the only writer of the ledger and the body of each scheduled task.
- `collect` (private data leaves the raw layer), `collect --prune`, `embed` and `admin.py` writes: only when the owner
  asks.
- Never add an app to `EXCLUDE_APPS` while its scheduled task is registered.

## Search

`manage.py search <app> --help` documents the query language, modes, filters and the JSON envelope; AGENTS.md says
how to search. Output is not masked. The index follows the committed ledger as `rawlayer/search/index.py`'s header
says; text matching is `rawlayer/search/fts.py`'s, checked against an independent model by the property test in
`tests/core/test_fts.py`.

## Scheduled tasks

`\llm-wiki\<app>-capture` runs `capture <app> --config <cfg>` as SYSTEM. Start, interval and run limit are
`AppConfig.schedule` in `<app>/apps.py`; start minutes are staggered across the apps. `rawlayer/schedule.py`'s header
says what `schedule` checks; llm.md 5.8 is the runbook.
