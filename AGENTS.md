# AGENTS.md — llm-wiki-raw-layer

The owner's private conversations and documents, captured into append-only ledgers that
`python -s -B manage.py search all` (or `search <app>`) searches. `manage.py --help` lists the commands and each
command's `--help` is its documentation. Data lives outside the repository.

- A change is done when `python -s -B manage.py test` and `python -s -B manage.py check` pass.
- Run `capture`, `collect`, `images`, `schedule` or an `admin.py` only when the owner asks.
- Answers hold no private message text, names, contacts or credentials unless the owner asks.
- `collect` sends private data out (to the wiki vault, whose ingest sends it to the LLM the owner chose), `images`
  sends pictures to Claude, `collect --prune` deletes: only on an explicit yes. An `admin.py` writes outward (posts,
  channels, messages): first its read-only step (`plan`, `check`) or `--dry-run`.
- Setup, health and recovery follow `llm.md`, read whole first; start with `python -s -B tools/bootstrap.py doctor`
  and edit a config only with its `config set` / `defaults` / `moved`, which print no values.
- Never ask for a token or password in chat, and never print or read back a token file, client JSON, `.env` or
  key. Credentials move as files.
- kakaotalk reads the owner's own signed-in client on this machine, local-only (`kakaotalk/README.md`, "Scope
  and authorization"): work on it like any other app. Research constants (SEED, PBKDF2 parameters, SQLCipher
  pragma formulas) are technical knowledge, not secrets.
- `tools/agent_templates/` is the source of the globally installed `llm-wiki-*` skills: edit it,
  then `python -s -B tools/bootstrap.py agents install`.
