# The rawlayer core

**rawlayer** keeps an append-only raw ledger of what one family of sources says, and a full-text index over it. What a
project reads is its **app**: a folder beside `manage.py` with `__init__.py` and `apps.py` (`rawlayer/registry.py`).
After changing a core file (`manage.py`, `rawlayer/`, `tests/__init__.py`, `tests/core/`, this file) run every suite:
`python -s -B manage.py test`.

## What the core guarantees

- **The ledger is append-only**: a committed file is never rewritten. Nothing anchors the newest manifest: a lost
  last run shows only as `state.sqlite` ahead of the ledger.
- **Exit codes:** 0 ok, 3 suspect (something vanished, or a guard tripped: nothing of that origin is committed),
  75 busy or skipped (another run holds the lock, or an origin or container could not be read: what was read is
  committed), 2 refused (config or precondition), 1 error.

## The app contract

`manage.py check` and the registry verify the modules of an app folder:

- `apps.py`: one `AppConfig` (`rawlayer/registry.py`; `wiki` makes the app exportable by `collect`).
- `origins.py`: `ORIGINS`, the `Origin` subclasses in processing and commit order (`rawlayer/capture/origins.py`
  documents the hooks and the mixins).
- `search.py` (optional): `SPEC` and `DRIVER` (`rawlayer/search/index.py`, `rawlayer/search/driver.py`); a `DRIVER` with
  `key_col`, `container_col` and `chunk_units` can be embedded and exported.

Never remove an app from a project whose ledger already holds its origins: every manifest holding their segments or
containers would stop validating.

## Adding a source

A source that fits the same ledger rules becomes a new app with an empty ledger. A source that needs a rule no mixin
expresses is a core change: run every suite.
