# Notion raw-layer app

`nt_archive` holds atomic snapshots that `notion/fetch.py` takes from Notion Desktop's SQLite database, read-only
(archive layout, projection and search: `fetch.py`, `origins.py`, `tests/`, `search notion --help`).

- A read-only copy of the desktop cache: no token, and the authentication tables are never queried.
- A missing cache row is not a deletion and not a loss of access: removed content is preserved; only explicit
  trash/deleted or resolved flags retire records.
- Coverage is partial: CRDT-only bodies are counted, not decoded, and exact database-property typing is not implemented.
- Never delete known page files or ids, or shrink `users.json`.
